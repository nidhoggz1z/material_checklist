# 独立材料清单服务交接手册（MinerU 生产版）

适用对象为接手“重构后的纯高码项目（MinerU 生产版）”的开发者和智能体。本仓库为 `material_checklist`（`https://github.com/nidhoggz1z/material_checklist`），只保留当前生产已验证跑通的 MinerU 远程 OCR 独立服务代码与部署脚本，不含本地 PaddleOCR 权重配置及旧版遗留代码。

## 0　新会话先读这一屏

**仓库目录为 `D:\10月重点项目\material_checklist`。** 先核实分支、状态及 Python 环境：

```powershell
Set-Location -LiteralPath 'D:\10月重点项目\material_checklist'
git rev-parse --show-toplevel
git status --short --branch
git log -5 --oneline
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = (Resolve-Path -LiteralPath 'src').Path + ';' + (Resolve-Path -LiteralPath 'tests').Path
```

- **线上链路**从 [src/main.py](src/main.py) 进入 [app.py](src/checklist/app.py) 的 `create_app`。**材料生成逻辑**优先看 [pipeline/round.py](src/checklist/pipeline/round.py) 的 `Round.generate`。**行内 Docker 离线交付**默认构建单个 `huanban.tar`（见第 6 节）。
- **已验证生产联调基线（2026-12-26）**：已在行内真实 Docker、影像平台、MinerU2.5 VLM 与 Qwen 模型环境下跑通端到端流程，包含以下生产修复：
  1. 步骤 03 详细日志记录相对路径拼接目标与脱敏 `requestUrl`，下载失败保留 `httpStatus` 与 `attempts`，`CHECKLIST_IMAGE_AU` 读取时 `.strip()`；
  2. 移除 PDF 禁复制权限拦截（`PDF_TEXT_RESTRICTED`），无打开密码的批复直接逐页渲染送 OCR；
  3. MinerU 自动补全 `/v1/chat/completions`，请求体附带 `"\nText Recognition:"` 指令且 `temperature=0`；
  4. 大模型返回解析支持剥离外层 ```` ```json ... ``` ```` 代码块；
  5. 保留步骤 01 原始报文记录、相对路径免重复编码、`payoutList/subcontractList` 按需读取，以及已确认移除的 B03/B11/T07 筛选。
- 当前协作偏好是单智能体直接处理。没有明确授权时不开子任务、不并行委派。不要打印敏感配置或调用真实 CP。

### 只读需要的内容

先读前 25 行和章节标题。下面以「漏件」为例，先查速查表，再取第 3 节。换成其他章节时改数字即可。仓库外的测试脚本和 dist 默认不在常规 Git 搜索范围内。

```powershell
Get-Content -LiteralPath HANDOFF.md -Encoding UTF8 -TotalCount 25
rg -n '^## |^\| 少件|^\| 材料重名' HANDOFF.md
$section = 3
((Get-Content -LiteralPath HANDOFF.md -Raw -Encoding UTF8) -split '(?m)(?=^## [0-9]+\s)') | Where-Object { $_ -match "^## $section\s" }
```

### 按问题直达

测试列省略共同前缀 `tests/standalone/test_` 和后缀 `.py`。例如 `operations` 指 [test_operations.py](tests/standalone/test_operations.py)。第 6 节有可直接执行的命令。

| 要处理的问题 | 先打开的源码和定位点 | 首选回归测试 |
|---|---|---|
| CP 加字段、必填、嵌套、金额或 422 | [api/validation.py](src/checklist/api/validation.py) `validate_input` → [api/contracts.py](src/checklist/api/contracts.py) `CPRequest` → [task_models.py](src/task_models.py) 的基类 → [api/tasks.py](src/checklist/api/tasks.py) | contracts、submit、app |
| 任务被覆盖、没排队、超时或重启 | [jobs/submit.py](src/checklist/jobs/submit.py) `accept/reject`、[queue.py](src/checklist/jobs/queue.py) `claim/fail`、[budget.py](src/checklist/jobs/budget.py)、[recover.py](src/checklist/jobs/recover.py) | submit、queue、recovery、rounds |
| 影像主备、URL、签名、PDF 下载失败 | [sources/download.py](src/checklist/sources/download.py) `Downloader.fetch`、`_encode_relative`、`_stream`、`_body` 和 [runtime_config.py](src/checklist/runtime_config.py) | download、simple_mineru、app |
| OCR 页码、顺序、识别缺字或接口 | [sources/pages.py](src/checklist/sources/pages.py) `PageReader.read`、[ocr.py](src/checklist/sources/ocr.py) `PaddleOcrProvider.recognize`、[mineru.py](src/checklist/sources/mineru.py) | pages、mineru、simple_mineru、run_log |
| 规则文件读错、产品映射、GRC 缺失 | [catalog/publish.py](src/checklist/catalog/publish.py) `_build_indexes`、[docx.py](src/checklist/catalog/docx.py)、[inventory.py](src/checklist/catalog/inventory.py)、[select.py](src/checklist/catalog/select.py) | inventory、versions、selection |
| 话术未命中或命中后材料错误 | [catalog/phrases.py](src/checklist/catalog/phrases.py) `index_phrases`、[话术提示词](src/checklist/prompts/phrase_match.md)、[domain/phrase_match.py](src/checklist/domain/phrase_match.py) `expand` | phrases、material_aliases |
| 批复事实错、跨产品串入、加免交错 | [models/extract.py](src/checklist/models/extract.py)、[round.py](src/checklist/pipeline/round.py)、[evidence.py](src/checklist/domain/evidence.py)、[directives.py](src/checklist/domain/directives.py) | evidence、approval_objects、directives |
| 借款人、担保人、押品、设备归属 | [normalize.py](src/checklist/domain/normalize.py) → [parties.py](src/checklist/domain/parties.py)、[assets.py](src/checklist/domain/assets.py)、[equipment.py](src/checklist/domain/equipment.py)、[property_rules.py](src/checklist/domain/property_rules.py) | parties、combined_collateral、property、generation_stability |
| 支付方式、金额、业务标志、适用阶段 | [draws.py](src/checklist/domain/draws.py)、[facts.py](src/checklist/domain/facts.py)、[scope.py](src/checklist/domain/scope.py) `reason/candidates`、[predicates.py](src/checklist/domain/predicates.py) | draws、ledger、decide |
| 少件、多件、判断冲突、补问 | [ledger.py](src/checklist/domain/ledger.py) `build` → [models/decide.py](src/checklist/models/decide.py) → [reconcile.py](src/checklist/domain/reconcile.py) `reconcile` | ledger、decide、reconcile、generation_stability |
| 材料重名、去重、排序、归属显示 | [results/merge.py](src/checklist/results/merge.py) → [equivalents.py](src/checklist/results/equivalents.py)、[owners.py](src/checklist/results/owners.py)、[order.py](src/checklist/results/order.py) | merge、material_aliases、generation_stability |
| CP 材料字段、发布日期、清单行序 | [projection.py](src/checklist/results/projection.py) `project/verify`、[tree.py](src/checklist/results/tree.py)、[delivery/payload.py](src/checklist/delivery/payload.py) | projection、delivery |
| 模型请求、批次、提示词、输出校验 | [profiles.py](src/checklist/models/profiles.py)、[prompts/](src/checklist/prompts/)、[batches.py](src/checklist/models/batches.py)、[gateway.py](src/checklist/models/gateway.py)、[validation.py](src/checklist/models/validation.py) | model_gateway、production_model、decide |
| CP 报错文案、空清单、回调重试 | [pipeline/run.py](src/checklist/pipeline/run.py)、[jobs/terminal.py](src/checklist/jobs/terminal.py)、[delivery/outbox.py](src/checklist/delivery/outbox.py)、[sender.py](src/checklist/delivery/sender.py) | rounds、delivery、app |
| 运维接口、认证、日志、热更新 | [api/operations.py](src/checklist/api/operations.py)、[diagnostics/report.py](src/checklist/diagnostics/report.py)、[steps.py](src/checklist/diagnostics/steps.py)、[internal.py](src/checklist/api/internal.py)、[auth.py](src/checklist/api/auth.py)、[tuning.py](src/checklist/tuning.py)，日志见第 4 节 | operations、internal、diagnostics、settings |
| 本地测试、离线复算、结果对比 | [cli/run_log.py](src/checklist/cli/run_log.py)、[test_run.py](src/checklist/cli/test_run.py)、[replay.py](src/checklist/cli/replay.py)、[diagnostics/compare.py](src/checklist/diagnostics/compare.py) | run_log、replay、acceptance |
| 离线单包 `huanban.tar`、打包与 K8s | [huanban_tar.sh](huanban_tar.sh)、[release.sh](release.sh)、[start.sh](start.sh)、[build_offline.py](deploy/build_offline.py)、[check_release.py](tools/check_release.py)、[public_manifest.txt](deploy/public_manifest.txt)、[.dockerignore](.dockerignore)、[package.py](package.py)、[部署说明](DEPLOYMENT.md) | simple_mineru、package、deployment、release、test_docker_deployment.py（tests/）、smoke_check.py（根目录） |

## 1　先分清四套入口

| 运行方式 | 读取什么 | 输出和副作用 |
|---|---|---|
| 生产或本机启动 HTTP 服务 | `src/main.py` → `checklist.app`。读环境变量、站点目录、规则发布标记、凭据和运行覆盖文件 | 任务入队，后台自动处理及回调 CP。无需用户按键。 |
| 本机双击脚本 | `D:\10月重点项目\本地清单测试\开始测试.cmd` 或 `开始测试-MinerU.cmd` → 同目录 `run.py`、`local_config.py`、`配置.ini` | 选择示例或自选报文与批复。输入 2 并确认 YES 会调用真实模型并自动回调。影像下载和远程 OCR 可能在确认前发生。 |
| 仓库 CLI | [cli/__main__.py](src/checklist/cli/__main__.py) 的 `ocr/test/replay/diagnose`。模型默认 recorded | 生成隔离结果或导出诊断。`execute` 生成 simulatedCallback，外部双击脚本另有实际发送逻辑。live 会访问模型，MinerU 会发送页图。 |
| 自动化测试 | [http_fixture.py](tests/standalone/http_fixture.py) 的 `Site`、[cp_samples.py](tests/standalone/cp_samples.py)、[engine_samples.py](tests/standalone/engine_samples.py)、[acceptance_cases.py](tests/standalone/acceptance_cases.py) | 使用合成业务数据、模拟模型和回调。优先用它们复现，通常不需要现场凭据。 |

### 本机实际文件位置

- 双击脚本直接导入相邻仓库的 `src`。它不在本仓库 Git 目录内，修改不会随仓库提交或进入源码包。使用者说“本机点开始测试”时，先查该脚本。配置入口为 `[本地]`、`[模型]`、`[影像]`、`[回调]` 和 `[MineruModel]`，旧 YAML 有兼容路径。解析见 [tools/mineru_config.py](tools/mineru_config.py) 和 [OCR 后端说明](docs/sdd/standalone/ocr-backends.md)。
- 本机规则目录是 `D:\10月重点项目\document_list_generat\dist\s35\rules`。交接时子目录 `rules\` 有 76 份 Word，`GRC材料清单\` 有 26 份 Word，另有 `话术库对应材料.xlsx`。已核对 103 个文件与 `publication.json` 一致。`dist` 被 Git 忽略，换机后必须重新定位规则副本，不能从当前提交还原这些文件。
- 本地 OCR 模型目录为 `%LOCALAPPDATA%\ChecklistTest\ocr_models`，本地结果在 `D:\10月重点项目\本地清单测试\results`。上述值来自交接时的 INI，改动后以实际配置为准。只读取需要的配置键，不输出 API 密钥、AU、签名 URL、客户报文或整份日志。
- 仓库根下的 `src/task_api.py`、`src/task_pipeline.py`、`src/material_generator.py` 等属于旧实现。当前独立服务仍复用 `src/task_models.py`、`src/docx_reader.py`、`src/pdf_reader.py`、`src/phrase_rules.py` 等。判定是否生效看入口导入关系和打包清单，不能只按文件名猜。

## 2　一笔任务从受理到回调

1. **入参**。`POST /api/v1/tasks` → `validate_input`。必填字段为 `bsnEvtId`、`taskId`、`userNo`、`aspdNm`、`prcsStage`、`replyImageUrl`。仅当外层完全没有这六个键时才取对象型 `businessData`，不合并两层。校验通过返回 `AcceptedInput(original, normalized, raw_body=body)`，保留收到的原始字节流供详细日志原样落盘。契约同时兼容新旧列表字段（`payoutInfoList` → `payoutList`，`subcontractInfoList` → `subcontractList` → `subcontracts`），按“上送即读取、未上送不读”处理，显式 `[]` 会阻断向旧字段回退。金额用十进制字符串。加字段要同时检查契约、规范化和下游取值，仅能接收不等于参与判断。
2. **受理**。`autoReply="task created"` 才表示入队。若 taskId 合法且只有其他必填项缺失，也返回 HTTP 200，但 `autoReply` 为“缺少必填字段：…”，进入 `rejections` 和回调队列，普通日志列表查不到。400、422、503 的 `reply` 路径不安排回调。
3. **身份与快照**。`taskId` 供 CP 关联，`bsnEvtId` 决定哪次有效提交是最新任务，`generation_id` 是内部唯一标识，`seq` 用于同名任务选次。新有效提交会替换同一业务的在途旧任务，已发出的回调无法撤回。`SubmissionService.accept` 固定规则版本、输入和运行参数；开启详细日志时同步调用 `Diagnostics.record_request` 将原始请求体直接写入任务日志目录的 `01_请求报文_输入.json`（不写入持久化回放制品）。不要按 taskId 全局去重。
4. **执行**。`WorkerPool` 从 `TaskQueue.claim` 领取，首次领取时开始计时。`Round.prepare` 读快照、校验 profilesDigest、下载和识别：完整 `http(s)://` 签名影像地址原样请求（不重拼查询串、不追加 `au`，但协议/主机/端口/路径前缀须匹配 `CHECKLIST_IMAGE_URL` 或 `CHECKLIST_IMAGE_ALLOWED`）；相对路径保留已有合法 `%HH` 转义、对未编码字符仅编码一次（`_encode_relative`），并自动附加 `au`。`Round.generate` 负责每轮生成，`pipeline/run.py` 管控重试、异常和终态。只有最终清单为空才重跑整轮，最多三轮。模型调用重试、规则补问和 CP 投递重试分别计数。
5. **终态**。`jobs/terminal.py` 把轮次结果和投递任务一并提交。成功 `taskStCd=1`，失败 `taskStCd=2`。五个回调字段是 `taskId`、`taskStCd`、`generatedAt`、`errorMsg`、`paramsJson`。最后一项为序列化的数组字符串，失败为 `"[]"`。材料行结构以 `projection.verify` 为准，`materialOwner` 可缺省。
6. **投递**。`Outbox.claim → Sender.send → Outbox.finish`。HTTP 2xx 视为送达，响应体中的业务码不决定重试。默认尝试共 3 次，间隔 2 秒、5 秒，单次上限 10 秒。`DONE` 仅表示生成成功，投递看 `deliveryState`。`SENT` 后 CP 未落库应先对账。重投沿用原报文，重提才重新生成。

**持久化修改点**。先读 [schema.sql](src/checklist/jobs/schema.sql) 和 [db.py](src/checklist/jobs/db.py) 的 `_initialize`。后者另建 `task_folders` 和 `callback_policy`，分别保存目录映射及回调策略，拒绝回调也冻结策略。旧库不会重跑全量建表脚本。大对象通过 [artifacts.py](src/checklist/jobs/artifacts.py) 和 [checkpoints.py](src/checklist/jobs/checkpoints.py) 保存。涉及格式变更时同时验证历史任务、恢复、重放及清理。

## 3　定位材料结果问题

### 一份材料漏出时，先找它最后出现的位置

从用户指出的“材料名 + 所属人或押品 + 阶段”入手。先确认同一笔任务和轮次，再逆向追踪。以“某台设备缺少保险材料”为例，不能只按保险材料名称搜索，可能同一批复有多台设备和不同免交条件。

| 证据 | 先查什么 | 如何缩小范围 |
|---|---|---|
| 15 回调与 14 合并 | CP 收到的 `paramsJson` 解码后对比 `projection.rows`，查 `trace`、`displayIndex`、`sources` | 已在 rows 中就查发送、CP 解析和去重。`MERGED` 继续追主项。`WAIVE/CONFLICT` 回到 12。设备保险另查 `consolidate_equipment_insurance`。 |
| 13 汇总与补问 | 在 `audit` 对同一完整 key 看 `before/asked/followup/predicate/directive/after/needsReview` | `KEEP` 后消失查 14。`UNKNOWN/MISSING` 查是否补问、证据和响应是否有效。`EXCLUDE` 查适用条件。没有审计项再查 `excluded`。 |
| 09–12 各来源 | 话术命中与展开、GRC 和 Word 的具体批次、批复加免交及引文 | 这些分支有并行执行。`stage` 只是最近记录的节点。部分材料由代码直接判断，不一定有对应模型调用。 |
| 08 主体与押品 | `graph`、资产 ID、合同和作用范围、`flags`、`otherProducts`、`excluded` | 先查 CP 新旧数组优先级。新列表显式 `[]` 会阻止旧列表回退。支用依次读 payoutInfoList、payoutList，从合同依次读 subcontractInfoList、subcontractList、subcontracts。设备拆分、担保人归属可能改变候选。 |
| 06 产品与 07 事实 | `word/grc/alias`、`facts/invalidFacts`、原文页码与引用 | 产品优先精确匹配，必要时模型匹配别名或使用通用规则。个别产品无 GRC 可跳过。保留各产品事实和指定材料，otherProducts 仅兼容旧诊断结构。 |
| 01–05 输入 | 先核对目标产品、阶段、规则版本、批复版本、原文及模型配置 | 页上本来就没有文字时查下载与 OCR。原文正确而事实错误再看提取。未完成整份 OCR 时可能没有 04 完整结果。 |

**决策键不能缩短**。`domain/ledger.py` 用 `(规则来源键, 阶段, 对象键, 作用范围)` 关联候选、模型回答和审计。展示编号会随排序变化。合并还考虑产品、目录、材料语义、角色、主体和要求。避免为了消除一条重复材料而按名称全局去重。

**修改时的最小验证**。用合成样例同时覆盖应出、应免和相似但不同的对象。比较新增、缺失、重复次数、所属人和顺序，再看证据链。离线比较工具会输出 `removed/added/orderChanged/ownersChanged/evidenceFields`。只数材料总条数可能漏掉错归属。

### 已明确的历史决定

- **OCR 保留原文**。新 OCR 按引擎顺序保留逐页文字，不在 04 还原业务表格、抽取字段或重排语义。`PageText.record` 仍有方式、质量和摘要等恢复元数据，`tables` 用于兼容旧快照。低置信度复核和可读性检查保留。CLI 输出 `page_no/text`，中文日志展示“页码/正文”。事实抽取在 07。
- **生产模型**为 `qwen4-35b-a3b-nothink`。2026-12-26 取消模型专用校验，见 `test_production_model.py`。不要照更早的 `8fa763f` 重新缩小批次、缩短规则键或强制修改模型上限。模板中的 `example-model` 是占位符。
- **当前默认值**。Word 每批 10、GRC 每批 20，温度 0，任务并发 5、模型并发 12。`model_output_limit=0` 沿用节点值，未单配时 `Profile` 默认为 102400。部署可另行覆盖。总预算默认 1800 秒，预留回调 40 秒，重启不重新计时。
- **已移除的筛选**。2026-12-26 按用户确认整理了 `B01–B26` 业务筛选与 `T01–T12` 校验清单，详见 [业务筛选与校验规则确认清单](docs/standalone/业务筛选与校验规则确认清单.md)。其中已移除三项：B03 取消批复事实和指定材料的跨产品过滤（删除 `domain/approval_scope.py`），提示词同步要求提取所有产品及公共条件；B11 取消核查项直接排除（`domain/scope.py`），旧规则索引的 `CHECK` 标记仅保留元数据、与普通材料一致参与判断；T07 删除 Qwen 专用字段及引文逐字匹配检查（删除 `models/qwen.py`）。各模型保留共同 JSON 解析、四元键关联和缺答补问，未经确认不要新增过滤或拦截规则。
- **提示词与重放**。六个节点文件名见 `models/profiles.py` 的 `NODES`，`Profile.bundled` 从 `src/checklist/prompts/` 读取（`approval_facts` 版本 `"7"`、`approval_directives` 版本 `"6"`、`product_match` 版本 `"1"`、其余 `"3"`）。修改请求、提示词或输出协议时检查 `prompt_version/schema_version`、`profilesDigest` 及 `runtime_config.ALGORITHM_VERSION`（当前为 `"10"`）。离线回放依赖原始请求摘要和模型快照，不能仅更新样例消除差异。

## 4　查日志、改配置和处理部署差异

### 日志与故障

- **主端口**。`GET /internal/v1/logs?taskId=CP-007` 先查列表，核对业务事件和受理时间。再用 `GET /internal/v1/logs/CP-007/steps/04?seq=123` 等单笔接口。把示例编号改成实际值，省略 seq 会取该 taskId 最近一次。`/errors` 查生成异常，投递异常看 `/steps/15` 和 `deliveryState`。
- **文件位置**。生产模板站点根目录是 `/var/lib/checklist/production`。新任务目录如 `logs/20261225/CP-007_202612251430/`，时间为北京时间，同名加 `_02`。本地交互脚本在 results 下直接建任务目录。旧服务记录可能仍在 `data/traces/{generationId}`，用 `EventLog.path` 解析。
- **两套日志来源与原始报文保留**。[cli/run_log.py](src/checklist/cli/run_log.py) 维护 `STEPS` 和本地实时记录。服务通过 [diagnostics/report.py](src/checklist/diagnostics/report.py) 的 `Diagnostics.record_request/snapshot/record` 和 [steps.py](src/checklist/diagnostics/steps.py) 的 `step_files` 从保存的证据还原步骤。开启详细日志时，新受理任务的 `01_请求报文_输入.json` 按收到的请求体原字节保存（不套外层数组、不重排字段、不遮蔽 `replyId` 长数字、不截断 `replyImageUrl` 查询签名），`GET /internal/v1/logs/{taskId}/steps/01` 和诊断导出 ZIP（`01_请求报文_输入.json`、`request/received.json` 及视图中的 `replyImageUrl`）均返回未脱敏的原始输入。下载检查点中的 `safe_location`、持久化回放制品和无原始文件的历史兼容包仍走 [redact.py](src/checklist/diagnostics/redact.py) 与 `safe_log`。改文件名看 [folders.py](src/checklist/diagnostics/folders.py)，改导出看 [export.py](src/checklist/diagnostics/export.py)。不要为了展示而改真实模型输入或回调。
- **保留与权限**。K8s 模板和 MinerU 单包 Docker（`start.sh` 注入 `CHECKLIST_DEFAULT_DETAILED_LOGS=true`）默认开启详细日志，裸 production 未配置时默认关闭。新任务关闭详细日志后，主端口的步骤与 ZIP 返回 404。因步骤 01 与导出 ZIP 含完整客户信息和影像签名凭据，须限制宿主机日志目录与导出文件权限。默认保留 30 天，[retention.py](src/checklist/diagnostics/retention.py) 启动及每小时清理，业务表和全部快照不等同于可下载日志。
- **报错定位**。`reason` 是内部原因，CP 收到的是 `reply/autoReply/errorMsg`。影像文案分别在 `DownloadError` 和 `PageReadError`，模型与生成异常映射在 `pipeline/run.py`，三轮空清单在 `jobs/terminal.py`，超时在 `jobs/queue.py`。完整对照见 [CP 报错手册](docs/standalone/CP报错信息汇总与排查手册.md)。

### 配置与访问边界

1. [settings.py](src/checklist/settings.py) 读取 `CHECKLIST_ROOT`、`CHECKLIST_ENV` 和可选的 `CHECKLIST_CONFIG_FILE`（按字面逐行解析 `CHECKLIST_*`，不做 Shell 变量展开，避免密钥或 `AU` 中的 `#`、`$`、`%` 被截断），站点分 `development/uat/production`。`runtime_config.py` 组装模型节点、影像主备、CP 地址、请求头和凭据。示例见 [MinerU 精简配置](deploy/config.mineru.env.example)。
2. **精简版单文件配置（OpenAI 兼容 + MinerU）**。当环境中存在 `CHECKLIST_MODEL_API_KEY` 键时启用，只需在一个 `checklist.env` 中填写 8 类共 12 项参数，无需单独创建 `credentials/*.key`：模型地址 `CHECKLIST_MODEL_URL`（支持根地址、`/v1` 或完整 `/v1/chat/completions`）、模型名 `CHECKLIST_MODEL_NAME`、模型密钥 `CHECKLIST_MODEL_API_KEY`（原值不加 `Bearer`）、影像地址头 `CHECKLIST_IMAGE_URL`（同时作为完整签名 URL 的允许同源前缀）、影像 `CHECKLIST_IMAGE_AU`（可空，仅拼接到相对路径）、MinerU 五项（`CHECKLIST_MINERU_API_KEY` 为空时不发鉴权头，`CHECKLIST_MINERU_URL` 无协议时默认按 `http://`）、回调地址 `CHECKLIST_CP_URL`（未配置 `CHECKLIST_CP_HEADERS` 时默认采用 `DEFAULT_CP_HEADERS` 五个固定请求头）和任务并发 `CHECKLIST_TASK_CONCURRENCY`（默认 5）。该模式默认 `model_kind=intranet`、`fixed_non_thinking=true`、`ocr_backend=mineru`。K8s 与旧版文件凭据模式（`CHECKLIST_MODEL_KEY_FILE` 等）继续兼容。
3. `GET/PATCH /internal/v1/config`、`/history`、`/rollback`、`/test` 见 [运维接口说明](deploy/运维接口.md)。只允许白名单运行参数和预设名称。`Tuning` 校验版本与范围，原子写入站点 `data/runtime.json`。回滚产生新版本，版本 0 代表恢复部署默认值。预设来自 `CHECKLIST_RUNTIME_PRESETS`。不能在线任意改 URL、规则、提示词或密钥。
4. 查“改了参数但没生效”时沿 `Settings → Tuning.build → runtime.configuration → SubmissionService.accept → Tuning.resolve → Gateway / PageReader / Sender` 核对。新任务读取新处理参数，已受理任务保留快照。Docker 修改 `checklist.env` 后须重新执行 `bash start.sh` 重建容器（`docker restart` 虽重读挂载文件，但 `start.sh` 会先做离线配置预检）。双击脚本走自己的 INI，不读取服务器的热更新文件。
5. **主端口运维接口免鉴权**。按用户确认，主端口 `/internal/v1/logs*` 与 `/internal/v1/config*` 已移除密钥与 JWT 校验，可直接调用并同步返回给调用方（不走 CP 回调），无需配置 `CHECKLIST_INTERNAL_*` 或 `internal.key`；请通过内网网络策略控制访问范围。现有 K8s Ingress 只转发提交与健康探针。
6. 原有 `/internal/v1/tasks`、规则版本和人工重投等接口依赖可选的 `CHECKLIST_INTERNAL_PORT`，默认回环绑定。主端口只挂载新的日志和配置接口。`/health` 看存活，`/ready` 看受理条件，均不代表上游推理或 CP 真实可用。

## 5　规则、回放与运行目录

**规则发布**。本地双击从规则目录直接建索引。HTTP 服务的 `Runtime.refresh_rules` 监测 `rules/publication.json`，`Publisher.detect` 校验文件清单、大小和摘要，索引成功后由 [versions.py](src/checklist/catalog/versions.py) 发布。仅替换 Word 或 Excel 不一定改变已生效版本。整套发布需有 Word、GRC 和话术库，单个产品可以无 GRC。规则目录不要混入备份或临时文档。

以下命令接第 0 节，第一条只打印清单，不写入运行库。实际发布前先在隔离副本验证。服务运行时不要用另一个写进程打开同一状态库。

```powershell
& $py -B -m checklist.cli.import_rules 'dist/s35/rules' --manifest
& $py -B -m checklist.cli --help
& $py -B -m checklist.cli replay --help
```

**运行数据**。站点下 `data/state/checklist.sqlite3` 保存队列、投递和审计，兼容旧名 `standalone.sqlite3`。`data/artifacts` 保存输入、配置和中间结果，`data/rules` 保存规则版本。服务依赖单进程持有存储所有权。恢复需同一时点的数据库与文件，不能仅复制一个 SQLite 主文件或用其他任务的快照拼接。

**选择复现方式**。以下为命令模板，尖括号内容须替换。先核实站点环境变量和数据来源。默认 recorded 不会在录制缺失时自动改调真实模型。

```powershell
& $py -B -m checklist.cli test --request '<请求.json>' --text '<批复.txt>' --rules '<规则目录>' --responses '<responses.json>' --model recorded --output '<新结果父目录>'
& $py -B -m checklist.cli replay --generation '<generationId>' --model recorded --output '<新结果父目录>'
& $py -B -m checklist.cli diagnose --generation '<generationId>' --output '<诊断.zip>'
& $py -B -m checklist.cli ocr --pdf '<批复.pdf>' --output '<不存在的正文.json>'
```

- `test` 可用 `--pdf` 代替 `--text`。TXT 绕过 OCR，适合隔离生成逻辑。单跑 `ocr` 仍需要对应的权重或远程服务配置。指定 MinerU 时 PDF 页图会离机。
- `replay` 和 `diagnose` 使用内部 generationId，不接受 CP 的 taskId 代替。`--from approval` 要求提供与原摘要匹配的 PDF。记录缺失、算法版本不兼容、输入摘要变化时先查差异。`--model live` 会向配置的模型发送数据，复算前确认授权和目标。
- 本地录制看 `responses.json`，结果看 `result.json` 的 `rounds/result`，历史回放比较看 `comparison.json`，运行摘要看 `manifest.json`。服务诊断 ZIP 不保证能直接当作 recorded 输入。

## 6　验证、打包与交付

### 从小范围回归开始

命令沿用第 0 节 PowerShell 会话。按速查表换成所改模块的测试。`PYTHONPATH` 使用绝对路径，子进程切换工作目录后仍能导入服务代码。真实项目的测试基线是 `tests/standalone`，仓库外层另有历史测试。

```powershell
# 快速覆盖 CP 契约、生产模型保障、运维接口和材料稳定性
& $py -B -m unittest standalone.test_contracts standalone.test_production_model standalone.test_operations standalone.test_generation_stability

# 精确到一条用例
& $py -B -m unittest standalone.test_production_model.ProductionModelTests.test_shared_model_path_preserves_other_products_quotes_and_rule_keys

# 业务代码交付前的全量回归和真实本机 HTTP 冒烟
$log = Join-Path $env:TEMP ("checklist-" + [guid]::NewGuid().ToString() + ".log")
& $py -B -m unittest discover -s tests/standalone -t tests -p 'test_*.py' *> $log
$rc = $LASTEXITCODE
Get-Content -LiteralPath $log -Tail 8
if ($rc -ne 0) { throw "回归失败，详情见 $log" }
& $py -B smoke_check.py
if ($LASTEXITCODE -ne 0) { throw 'HTTP 冒烟失败' }
git diff --check
```

- 当前工作区有 **215 项**独立服务测试通过（含 `test_simple_mineru.py` 等新增用例），约 2 分钟。`smoke_check.py` 运行 [test_task_packaged_http.py](tests/test_task_packaged_http.py)，覆盖源码及解压归档的本机 HTTP 提交、回调、重启和运维路径。上游均为模拟。测试中会刻意触发失败，按退出码和最终汇总判断。
- 改过仓库外的交互脚本时，用 `& $py -B '..\本地清单测试\test_config.py'` 检查本地配置和模拟回调。该测试依赖本机目录、示例输入和规则，不等同于仓库内的独立测试。
- 测试失败先定向复跑。快速检索示例为 `rg -n '目标函数|内部错误码' src/checklist tests/standalone`。大日志仅截取失败段，截图或摘录须脱敏。

### 行内 Docker 离线单包交付（`huanban.tar`，生产默认）

生产 Docker 环境统一遵循桌面《行内 Docker 离线打包与部署复用说明》，**只交付单个 `huanban.tar`**（内含完整 Linux `amd64` 镜像、103 份规则归档、离线 Python wheelhouse、精简 `checklist.env.example` 及 `release.sh`、`start.sh`、`show.sh`、`stop.sh` 等脚本）。目标机解包后执行 `bash release.sh` 初始化 `/data/deploy_material-checklist`，填好 `checklist.env` 后执行 `bash start.sh` 即可生效，升级发布自动保留已有 `checklist.env`、现场规则和 `runtime` 数据。

```powershell
# 1. 在 Windows 工作区准备 MinerU 离线构建上下文与规则归档
& $py -B deploy/build_offline.py stage --mineru --output dist/build-mineru/context --wheelhouse dist/dual-ocr-1225/mineru-wheels
& $py -B deploy/build_offline.py rules --source dist/s35/rules --output dist/build-mineru/rules.tar

# 2. 在 WSL (Ubuntu) 中检查脚本、基于兼容旧版 Docker 的 Bullseye 基础镜像构建并合成 huanban.tar
# 注意：仓库源码不提交 10.x 等内网私网 IP（tools/check_release.py 会拦截），现场 MinerU 地址通过 MINERU_URL 在打包时写入包内模板
wsl.exe -d Ubuntu -- bash -lc '
  set -euo pipefail
  cd "/mnt/d/10月重点项目/document_list_generat"
  for f in *.sh; do bash -n "$f"; done
  python3 -B -m unittest discover -s tests -p test_docker_deployment.py
  VERSION=mineru-1226 \
  BUILD_CONTEXT="$PWD/dist/build-mineru/context" \
  RULES_ARCHIVE="$PWD/dist/build-mineru/rules.tar" \
  MINERU_URL="<现场OCR地址端口>/Others/mineru-vlm-inference/" \
  bash huanban_tar.sh --build-arg BASE_IMAGE=material-checklist-cpu-base:g-bullseye
'
```

- **旧版 Docker 兼容要求**：目标环境可能为 Docker 19.03.15（默认 seccomp 拦截高版本 glibc 的 `clone3` 导致无法创建线程）。基础镜像须采用 `material-checklist-cpu-base:g-bullseye`（Debian Bullseye、`glibc 2.31`、Python 3.12.11、内置编译 SQLite 3.55.0），不得使用 `--privileged` 或 `seccomp=unconfined` 绕过。
- **交付前必做校验**：用 `tools/check_release.py` 的 `verify_bundle(..., mineru_url=...)` 核对包内文件清单、SHA-256 与规则索引；在容器 `--network none` 下核对 `glibc`、SQLite 版本、线程创建、`pip check`、无 `paddleocr` 及镜像内 `/home/app` 全部文件与 `src/` 逐字节一致；并在临时 `DEPLOY_DIR` 实测 `release.sh` → 修改 `checklist.env` → `start.sh`（`/health` 与 `/ready` 返回 200）→ 二次 `release.sh` 验证配置与数据保留。

### 纯源码归档检查（`src.tar`，仅明确要求源码包时使用）

```powershell
$target = Join-Path 'dist' ('handover-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '/src.tar')
& $py -B package.py --output $target
if ($LASTEXITCODE -ne 0) { throw '打包失败' }
& $py -B -m tarfile -l $target | Select-String 'main.py|operations.py|tuning.py|schema.sql|prompts/'
Get-FileHash -Algorithm SHA256 -LiteralPath $target
```

- 新增运行时模块或资源，要同时核对 `deploy/public_manifest.txt` 和 `.dockerignore`，新增目录还要放行父目录。`src.tar` 解开直接是 `main.py`、`checklist/` 等，归档内无外层 `src/`。源码包不含现场规则、OCR 权重、依赖安装包、凭据或运行数据。
- 生产交付参考 [DEPLOYMENT.md](DEPLOYMENT.md)、[MinerU 部署](deploy/k8s/deployment-mineru.yaml)、[Service](deploy/k8s/service.yaml)、[Ingress](deploy/k8s/ingress.yaml)。SQLite 状态卷单副本、Recreate、一个 Uvicorn worker。不能单靠复制源码归档启动一个全新集群。
- 代码、文档、运行产物分开核对。修改仓库后旧 tar、ZIP 和 Word 不会自动刷新。交付时报告修改点、验证命令和结果、尚未验证的环境、仓库外变更以及新产物路径。

## 7　历史基线与资料索引

| 版本 | 关键变化 |
|---|---|
| `9d8764e`、`6055458` | 保留 PaddleOCR，增加 MinerU，兼容本地 INI 与旧 YAML。 |
| `8fa763f`、`74ea018` | 逐页原文 OCR，随后撤回模型专项参数调整，保留输出和引文核验。查看最终选择用 `git show 74ea018`。 |
| `2857b0a` | 按 CP 任务查日志，运行参数持久化与回滚，Kubernetes 模板和打包清单。 |
| `23cbe57` | 补充 CP 接口与报错手册，仅涉及文档。 |
| `70b1585` | 新增纯高码服务交接手册、关键代码速查及复现验证命令。 |
| `2026-12-26 工作区（待提交）` | MinerU 离线单包 `huanban.tar` 与 8 类精简 `checklist.env`；步骤 01 与导出 ZIP 保留未脱敏原始请求体；影像相对路径保留已有 `%HH` 免重复编码；兼容 `payoutList/subcontractList` 按需读取；按确认移除 B03（跨产品过滤）、B11（核查项直接排除）、T07（Qwen 引文校验）。 |

优先阅读 [完整接口文档](docs/standalone/材料清单服务接口文档.md)、[业务筛选与校验规则确认清单](docs/standalone/业务筛选与校验规则确认清单.md)、[CP 报错手册](docs/standalone/CP报错信息汇总与排查手册.md)、[运维调用示例](deploy/运维接口.md)。

### 可复制到下一次对话的开场说明

> 继续纯高码材料清单项目（MinerU 生产版）。仓库在 D:\10月重点项目\material_checklist。先读 HANDOFF.md 前 25 行，查章节标题和速查表中匹配的行，用 git status 和 git log 核对现状，按问题只读相关章节、源码与测试。保留逐页原文 OCR、MinerU Text Recognition 指令、JSON 代码块剥离、PDF 禁复制放行、步骤 01 原始报文与步骤 03 拼接日志及已确认移除的 B03/B11/T07 筛选决策；行内 Docker 部署按单个 huanban.tar 流程打包交付。不要打印敏感配置或调用真实 CP。我的本次需求是……
