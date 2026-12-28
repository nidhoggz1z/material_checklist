"""Versioned runtime parameters for the single-owner service."""
import asyncio
from copy import copy
from dataclasses import dataclass, replace
from functools import lru_cache
import json
import re

from checklist.diagnostics.report import _atomic_text, local_path
from checklist.diagnostics.steps import safe_log
from checklist.models.profiles import NODES
from checklist.runtime_config import network_configuration, run_configuration
from checklist.sources.mineru import create_ocr


# Bounds apply to API overrides. Existing site defaults retain their own validation.
BOUNDS = {
    "image_timeout_seconds": (1, 600),
    "task_concurrency": (1, 32), "model_concurrency": (1, 64),
    "total_budget_seconds": (60, 86400), "callback_reserve_seconds": (1, 3600),
    "callback_timeout_seconds": (1, 300), "callback_attempts": (1, 3),
    "model_timeout_seconds": (1, 3600), "model_temperature": (0., 2.),
    "model_output_limit": (0, 131072), "word_batch_size": (1, 100), "grc_batch_size": (1, 100),
    "mineru_timeout": (1, 1800), "mineru_max_concurrency": (1, 32),
    "ocr_min_confidence": (0.01, 1.), "log_retention_days": (1, 365),
}
PRESET_KEYS = {"CHECKLIST_" + key for key in (
    "MODEL_NAME", "MODEL_URL", "IMAGE_URL", "IMAGE_FALLBACK_URL", "CP_URL", "MINERU_URL", "MINERU_MODEL"
)} | {f"CHECKLIST_MODEL_{node.upper()}_{option}" for node in NODES
      for option in ("NAME", "URL", "INPUT_LIMIT", "OUTPUT_LIMIT", "TIMEOUT")}


class Conflict(Exception):
    pass


@dataclass(frozen=True)
class RuntimePlan:
    site: object
    network: object
    provider: object
    config: object

    @property
    def parameters(self):
        return self.config.parameters["runtime"]


class Tuning:
    def __init__(self, site, env, clock, transports, network, provider):
        self.base, self.clock = site, clock
        self.path = local_path(site.data_dir, "runtime.json")
        self.defaults = {key: getattr(site, key) for key in (*BOUNDS, "detailed_logs")}
        self.defaults["preset"] = "default"
        self.networks = {"default": network}
        self.sites = {"default": site}
        self.node_timeouts = {"default": {node for node in NODES if f"CHECKLIST_MODEL_{node.upper()}_TIMEOUT" in env}}
        presets = json.loads(env.get("CHECKLIST_RUNTIME_PRESETS", "{}"))
        if not isinstance(presets, dict):
            raise ValueError("Invalid runtime presets")
        for name, values in presets.items():
            if (not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", name) or name == "default"
                    or not isinstance(values, dict) or not values or values.keys() - PRESET_KEYS
                    or any(not isinstance(v, str) or not v.strip() for v in values.values())):
                raise ValueError("Invalid runtime preset")
            target = replace(site, mineru_url=values.get("CHECKLIST_MINERU_URL", site.mineru_url),
                             mineru_model=values.get("CHECKLIST_MINERU_MODEL", site.mineru_model))
            self.sites[name] = target
            self.node_timeouts[name] = self.node_timeouts["default"] | {
                node for node in NODES if f"CHECKLIST_MODEL_{node.upper()}_TIMEOUT" in values}
            self.networks[name] = network_configuration(target, {**env, **values}, clock, transports.get("image"))

        @lru_cache(maxsize=16)
        def mineru(endpoint, model, timeout, size):
            target = replace(site, mineru_url=endpoint, mineru_model=model,
                             mineru_timeout=timeout, mineru_max_concurrency=size)
            return create_ocr(target, env, transport=transports.get("mineru"))

        self.mineru = mineru
        self.provider = provider
        self.history = json.loads(self.path.read_text("utf8")) if self.path.exists() else []
        if not isinstance(self.history, list) or any(
                not isinstance(item, dict) or item.get("version") != i or not isinstance(item.get("overrides"), dict)
                for i, item in enumerate(self.history, 1)):
            raise ValueError("Invalid runtime history")
        self.current = self.build(len(self.history), self.overrides(len(self.history)))
        self.lock = asyncio.Lock()

    def overrides(self, version):
        if not 0 <= version <= len(self.history):
            raise ValueError("Unknown version")
        return self.history[version-1]["overrides"] if version else {}

    def build(self, version, overrides):
        if overrides.keys() - self.defaults.keys():
            raise ValueError("Unknown runtime parameter")
        for key, value in overrides.items():
            if key in BOUNDS:
                low, high = BOUNDS[key]
                types = (int, float) if isinstance(low, float) else (int,)
                if type(value) not in types or not low <= value <= high:
                    raise ValueError(key)
            elif key == "detailed_logs" and type(value) is not bool:
                raise ValueError(key)
            elif key == "preset" and (not isinstance(value, str) or value not in self.networks):
                raise ValueError(key)
        if 0 < overrides.get("model_output_limit", 0) < 512:
            raise ValueError("Model output limit too small")
        values = {**self.defaults, **overrides}
        preset = values["preset"]
        site = replace(self.sites[preset], **{k: v for k, v in values.items() if k != "preset"})
        network = self.networks[preset]
        images = copy(network.images)
        images.timeout_seconds = site.image_timeout_seconds
        profiles = {}
        for node, profile in network.profiles.items():
            timeout = profile.timeout
            if node not in self.node_timeouts[preset] and site.model_timeout_seconds != self.base.model_timeout_seconds:
                timeout = site.model_timeout_seconds
            profiles[node] = replace(profile, output_limit=site.model_output_limit or profile.output_limit, timeout=timeout)
        network = replace(network, profiles=profiles, images=images)
        provider = self.provider
        if site.ocr_backend == "mineru":
            provider = self.mineru(site.mineru_url, site.mineru_model, site.mineru_timeout, site.mineru_max_concurrency)
        elif site.ocr_min_confidence != self.base.ocr_min_confidence and hasattr(provider, "settings"):
            provider = copy(provider)
            provider.settings = site
        config = run_configuration(site, network.profiles)
        parameters = dict(config.parameters, runtime={"version": version, "values": values})
        return RuntimePlan(site, network, provider, replace(config, parameters=parameters))

    def resolve(self, snapshot):
        params = snapshot["parameters"].get("runtime")
        if params == self.current.parameters:
            return self.current
        if not params:
            return self.build(0, {})
        overrides = {k: v for k, v in params["values"].items() if v != self.defaults.get(k)}
        return self.build(params["version"], overrides)

    def view(self):
        profiles = self.current.network.profiles
        models = {node: dict(name=p.model, outputLimit=p.output_limit, inputLimit=p.input_limit,
                             timeout=min(p.timeout, self.current.site.model_timeout_seconds))
                  for node, p in profiles.items()}
        return dict(self.current.parameters, presets=list(self.networks), bounds=BOUNDS,
                    ocrBackend=self.current.site.ocr_backend, models=models)

    def prepare_change(self, version, reason, actor, *, changes=None, target=None):
        if version != len(self.history):
            raise Conflict()
        if target is not None:
            overrides = self.overrides(target)
        elif changes:
            overrides = {**self.overrides(version), **changes}
        else:
            raise ValueError("Empty patch")
        plan = self.build(version+1, overrides)
        reason = safe_log(reason)
        item = dict(version=version+1, actor=actor, reason=reason if isinstance(reason, str) else "[redacted]",
                    createdAt=self.clock.utc_ms(),
                    target=target, overrides=overrides)
        return plan, [*self.history, item]

    async def update(self, apply, **request):
        async with self.lock:
            plan, history = self.prepare_change(**request)
            _atomic_text(self.path, json.dumps(history, ensure_ascii=False, indent=2, allow_nan=False), private=True)
            self.current, self.history = plan, history
            apply(plan)
            return self.view()


class ModelSlots:
    """Shared across generations. Reducing capacity never cancels an active call."""
    def __init__(self, limit):
        self.active = 0
        self.changed = asyncio.Event()
        self.resize(limit)

    def resize(self, limit):
        self.limit = limit
        self.changed.set()

    async def __aenter__(self):
        while self.active >= self.limit:
            self.changed.clear()
            await self.changed.wait()
        self.active += 1

    async def __aexit__(self, *args):
        self.active -= 1
        self.changed.set()
