"""One frozen preparation followed by independent, auditable decision rounds."""
import asyncio
import json
import re
from hashlib import sha256
from checklist.jobs.checkpoints import Checkpoints
from dataclasses import asdict

from checklist.catalog.select import select
from checklist.domain import directives, phrase_match
from checklist.domain.equipment import expand_equipment
from checklist.domain.draws import draws
from checklist.domain.facts import business
from checklist.domain.ledger import build
from checklist.domain.normalize import normalize
from checklist.domain.predicates import evaluate
from checklist.domain.reconcile import reconcile
from checklist.domain.scope import stages
from checklist.models.decide import decide
from checklist.models.extract import extract
from checklist.models.validation import ModelError
from checklist.results.merge import merge
from checklist.results.owners import targets
from checklist.results.projection import project
from .run import run


class Round:
    def __init__(self, rules, pages, gateway):
        self.rules, self.pages, self.gateway = rules, pages, gateway

    async def __call__(self,job):
        await run(job,self.prepare,self.generate,log=getattr(self.gateway, "log", None))

    async def prepare(self,job):
        claim = job.claim
        cp = job.queue.artifacts.read(claim.input_ref)["normalized"]
        config = job.queue.artifacts.read(claim.config_ref)
        snapshot = self.rules.load(claim.version)
        profiles = {k:asdict(v) for k,v in getattr(self.gateway,"profiles",{}).items()}
        digest = sha256(json.dumps(profiles,sort_keys=True).encode()).hexdigest()
        if config["parameters"].get("profilesDigest",digest) != digest:
            raise ValueError("Frozen model configuration unavailable")
        checkpoints = Checkpoints(job.queue.db,job.queue.artifacts,job.queue.clock)
        checkpoints.save(claim.generation_id,0,"runtime","binding","config",
                         dict(profilesDigest=digest,version=claim.version,inputRef=claim.input_ref,
                              configRef=claim.config_ref,promptVersion=config["promptVersion"]),
                         processing_round=claim.round_number)
        return cp, config, snapshot.indexes, await self.pages.run(job)

    async def generate(self,job,context,day):
        cp, config, indexes, pages = context
        stage = cp["prcsStage"].replace("放贷","放款").strip()

        journal = getattr(self.gateway, "journal", None)
        if journal:
            journal.number = job.claim.round_number
            if journal.steps["prepare"]["状态"] == "进行中":
                journal.end("prepare", {"规则版本": job.claim.version})
            journal.begin("product_match", {"产品": cp["aspdNm"], "候选": [w["product"] for w in indexes["word"]]})

        async def ask(node, batch, data, validator, purpose="INITIAL"):
            job.check()
            job.queue.update_stage(job.claim,node)
            try:
                result = await self.gateway.call(job,node,batch,data,validator,purpose=purpose)
            except Exception as exc:
                if isinstance(exc, ModelError):
                    exc.node, exc.batch = node, batch
                if journal:
                    journal.failure(exc, node, 批次=batch, 用途=purpose)
                raise
            job.check()
            return result

        selected = await select(cp["aspdNm"],indexes,
                                lambda d,v: ask("product_match","0",d,v),
                                config["parameters"].get("genericProduct","通用"))
        product = selected.product
        selection = dict(product=product, alias=selected.alias, matchMethod=selected.method,
                         template=selected.word["product"], word=selected.word["file"],
                         grc=selected.grc["file"] if selected.grc else selected.grc_status,
                         grcMethod=("none" if not selected.grc else
                                    "product" if selected.grc["product"] == product else "template"))
        Checkpoints(job.queue.db, job.queue.artifacts, job.queue.clock).save(
            job.claim.generation_id, job.claim.round_number, "selection", "product", "rule_index", selection)
        if journal:
            journal.end("product_match", selection)
            if not selected.grc:
                journal.skip("grc_decide", "该产品无 GRC 文件")
            journal.begin("approval_facts", {"产品": product, "批复页数": len(pages)})
        facts, rejected = await extract(pages,product,selected.alias,
                                        lambda b,d,v: ask("approval_facts",b,d,v))
        text = "\n".join(page.text for page in pages)
        if journal:
            journal.end("approval_facts", {"提取事实": facts, "待核对": rejected})
            journal.begin("objects", {"业务报文": cp, "批复事实": facts})
        facts = expand_equipment(facts, pages, product, selected.alias)
        graph = normalize(cp,facts)
        graph["draws"] = draws(cp,facts)
        flags = business(cp,facts)
        registry = targets(graph)
        subjects = [{k:o[k] for k in ("key","scope","role","name","kind","asset","type","methods","contract","contract_type","assets","owner") if k in o}
                    for o in registry.values()]
        heading = re.search(r"(?:审批|批复)\s*(?:决议|意见|要求)", text)
        decision = text[heading.start():] if heading else text
        common = dict(product=product, stage=stage, objects=subjects,
                      checklistProduct=selected.word["product"])
        rules = [*selected.word["rules"], *(selected.grc or {}).get("rules", [])]
        book = build(rules, graph, stage)

        if journal:
            journal.end("objects", {"主体和押品": graph, "适用事实": facts,
                                    "业务标记": flags, "候选数": len(book.expected), "排除规则": book.excluded})
            for source in ("WORD", "GRC"):
                if source == "GRC" and not selected.grc:
                    continue
                journal.begin(source.lower()+"_decide", {"候选": [k for k,(rule,_) in book.expected.items()
                                                                 if rule.get("source") == source]})
            journal.begin("approval_directives", {"产品": product})
            if indexes["phrases"]["rows"]:
                journal.begin("phrase_match", {"话术条数": len(indexes["phrases"]["rows"])})
            else:
                journal.skip("phrase_match", "话术库为空")

        def predicate(rule, obj):
            return evaluate(rule, obj, graph=graph, facts=facts+flags, product=product, stage=stage)

        phrase_rules = indexes["phrases"].get("rules", {})

        async def phrases():
            rows = indexes["phrases"]["rows"]
            if not rows:
                return [], {}, []
            library = [dict(rowKey=r["key"], phrase=r["phrase"]) for r in rows]
            hits = await ask("phrase_match", "0", dict(phraseLibrary=library, approvalDecision=decision), list)
            try:
                result = phrase_match.expand(rows, hits, registry, facts, phrase_rules)
            except Exception as exc:
                if journal:
                    journal.failure(exc, "phrase_match")
                raise
            if journal:
                journal.end("phrase_match", {"展开材料": result[0], "命中": result[1], "未关联": result[2]})
            return result

        async def directives_branch():
            rows = await ask("approval_directives", "0", dict(common, targetProduct=product, text=text), list)
            try:
                active, invalid = directives.resolve(rows, registry, facts, stage)
            except Exception as exc:
                if journal:
                    journal.failure(exc, "approval_directives")
                raise
            if journal:
                journal.end("approval_directives", {"指定材料": list(active.values()),
                                                   "未单独出件": invalid})
            return active, invalid

        async with asyncio.TaskGroup() as group:
            phrase_task = group.create_task(phrases())
            approval = group.create_task(directives_branch())
            settings = getattr(self.gateway, "settings", None)
            sizes = {"WORD": getattr(settings, "word_batch_size", 10), "GRC": getattr(settings, "grc_batch_size", 20)}
            limits = {"output_limit": settings.model_output_limit} if getattr(settings, "model_output_limit", 0) else {}
            models = group.create_task(decide(book, facts+flags, ask, batch_sizes=sizes, **limits,
                                              context=dict(common, approvalDecision=decision),
                                              grc_product=selected.grc["product"] if selected.grc else None,
                                              has_grc=selected.grc is not None, journal=journal))
        active, invalid = approval.result()
        decisions = models.result()
        materials, statuses, bad = phrase_task.result()
        if journal:
            journal.begin("audit", {"判断": decisions.rows, "未关联": decisions.rejected,
                                    "指定材料": list(active.values())})
        audit = await reconcile(book,decisions,active,
                                lambda *args: ask(*args,purpose="FOLLOWUP"),predicate)
        if journal:
            for source in ("WORD", "GRC"):
                if source == "WORD" or selected.grc:
                    journal.end(source.lower()+"_decide", {"规则判断": [
                        a for a in audit if book.expected[tuple(a["key"])][0]["source"] == source]})
            journal.end("audit", {"判断结果": audit})
        for key,(rule,obj) in book.expected.items():
            if book.answers[key] == "KEEP":
                materials.append(dict(rule,object=obj["key"],requirement=rule.get("condition","")))
        for directive in active.values():
            if directive["action"] == "ADD":
                materials.append(dict(source="APPROVAL",name=directive["material"],key=directive["ref"],
                                      object=directive["object"],basis=directive["evidence"]["quote"],
                                      requirement=directive.get("requirement", ""), evidence=directive["evidence"]))
        rows = []
        for item in materials:
            directory = item.get("directory") or [""]
            applicable = stages(directory[0]) & stages(stage)
            item_stage = next(iter(applicable)) if len(applicable) == 1 else stage
            rows.append(dict(item, product=product, stage=item_stage))
        if journal:
            journal.begin("merge", {"待合并材料": rows, "加免交": list(active.values())})
        items,trace = merge(rows, graph, active, phrase_rules)
        projection = project(items,day)
        if journal:
            journal.end("merge", {"材料": items, "合并去向": trace, "清单": projection["rows"]})
        job.check()
        return dict(runDate=day, **selection,
                    facts=facts,flags=flags,graph=graph,invalidFacts=rejected,
                    otherProducts=dict(facts=[], directives=[]),  # Legacy diagnostics field.
                    directives=list(active.values()),invalidDirectives=invalid,phrases=statuses,
                    invalidHits=bad,decisions=asdict(decisions),audit=audit,excluded=book.excluded,
                    items=items,trace=trace,projection=projection)
