"""Configuration shared by standalone service entry points."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Mapping


def service_environment(env=None):
    """Read the optional Docker bind mount literally, without shell expansion."""
    supplied = dict(os.environ if env is None else env)
    path = supplied.get("CHECKLIST_CONFIG_FILE")
    if not path:
        return supplied
    values = {}
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, value = line.partition("=")
        if not sep or not name.strip().startswith("CHECKLIST_"):
            raise ValueError("Invalid checklist.env entry")
        values[name.strip()] = value.strip()
    return {**values, **supplied}


def _boolean(name: str, value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"true", "false"}:
        return normalized == "true"
    raise ValueError(f"{name} must be true or false")


def _positive_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name, str(default))
    if not raw.isascii() or not raw.isdecimal() or int(raw) < 1:
        raise ValueError(f"{name} must be a positive integer")
    return int(raw)


@dataclass(frozen=True, slots=True)
class Settings:
    environment: str
    rules_dir: Path
    data_dir: Path
    logs_dir: Path
    credentials_dir: Path
    detailed_logs: bool
    model_kind: str
    fixed_non_thinking: bool = False
    non_thinking_control: str | None = None
    task_concurrency: int = 5
    total_budget_seconds: int = 1800
    model_concurrency: int = 12
    model_timeout_seconds: int = 180
    image_timeout_seconds: int = 60
    model_temperature: float = 0
    model_output_limit: int = 0
    word_batch_size: int = 10
    grc_batch_size: int = 20
    callback_reserve_seconds: int = 40
    followup_limit: int = 1
    repair_limit: int = 1
    transport_retry_limit: int = 1
    callback_attempts: int = 3
    callback_timeout_seconds: int = 10
    callback_delays_seconds: tuple[int, ...] = (2, 5)
    log_retention_days: int = 30
    ocr_model_dir: Path = Path("ocr_models")
    ocr_language: str = "ch"
    ocr_min_confidence: float = .65
    ocr_concurrency: int = 1
    ocr_backend: str = "local"
    mineru_url: str = ""
    mineru_model: str = "model"
    mineru_timeout: int = 30
    mineru_max_concurrency: int = 4

    def __post_init__(self):
        for name in ("task_concurrency", "total_budget_seconds", "model_concurrency",
                     "model_timeout_seconds", "callback_reserve_seconds", "ocr_concurrency"):
            if type(getattr(self, name)) is not int or getattr(self, name) <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if self.ocr_backend not in {"local", "mineru"}:
            raise ValueError("CHECKLIST_OCR_BACKEND must be local or mineru")
        if self.ocr_backend == "mineru" and not (self.mineru_url and self.mineru_model):
            raise ValueError("MinerU URL and model name are required")
        if self.ocr_language not in {"ch", "en"}:
            raise ValueError("CHECKLIST_OCR_LANGUAGE must be ch or en")
        if not 0 < self.ocr_min_confidence <= 1:
            raise ValueError("CHECKLIST_OCR_MIN_CONFIDENCE must be in (0, 1]")
        if self.callback_reserve_seconds >= self.total_budget_seconds:
            raise ValueError("Callback reserve must be less than the total budget")
        if self.model_kind not in {"deepseek", "intranet"}:
            raise ValueError("Unsupported model kind")
        if self.model_kind == "intranet" and not (self.fixed_non_thinking or self.non_thinking_control):
            raise ValueError("Intranet model requires an explicit non-thinking configuration")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, *, root: Path | None = None) -> "Settings":
        env = os.environ if env is None else env
        environment = env.get("CHECKLIST_ENV", "development").strip().lower()
        if environment not in {"development", "uat", "production"}:
            raise ValueError("CHECKLIST_ENV must be development, uat, or production")
        base = Path(root if root is not None else env.get("CHECKLIST_ROOT", "checklist_runtime"))
        site = base.resolve() / environment
        default_logs = env.get("CHECKLIST_DEFAULT_DETAILED_LOGS", "false" if environment == "production" else "true")
        simple_model = "CHECKLIST_MODEL_API_KEY" in env
        default_backend = "mineru" if simple_model and env.get("CHECKLIST_MINERU_URL") else "local"
        default_kind = "intranet" if simple_model or environment != "development" else "deepseek"
        model_kind = env.get("CHECKLIST_MODEL_KIND", default_kind)
        if "CHECKLIST_MODEL_KIND" not in env and not env.get("CHECKLIST_MODEL_URL"):
            # A credential-free configuration can load for offline operation.
            model_kind = "deepseek"
        raw_control = env.get("CHECKLIST_NON_THINKING_CONTROL")
        control = None
        if raw_control:
            try:
                value = json.loads(raw_control)
                if not isinstance(value, dict) or not value:
                    raise ValueError
                control = json.dumps(value, separators=(",", ":"), allow_nan=False)
            except (ValueError, RecursionError):
                raise ValueError("Non-thinking control must be a nonempty JSON object") from None
        return cls(
            environment=environment,
            rules_dir=site / "rules",
            data_dir=site / "data",
            logs_dir=site / "logs",
            credentials_dir=site / "credentials",
            detailed_logs=_boolean("CHECKLIST_DETAILED_LOGS", env.get("CHECKLIST_DETAILED_LOGS", default_logs)),
            model_kind=model_kind,
            fixed_non_thinking=_boolean(
                "CHECKLIST_FIXED_NON_THINKING", env.get("CHECKLIST_FIXED_NON_THINKING", str(simple_model))),
            non_thinking_control=control,
            task_concurrency=_positive_int(env, "CHECKLIST_TASK_CONCURRENCY", 5),
            total_budget_seconds=_positive_int(env, "CHECKLIST_TOTAL_BUDGET_SECONDS", 1800),
            model_concurrency=_positive_int(env, "CHECKLIST_MODEL_CONCURRENCY", 12),
            model_timeout_seconds=_positive_int(env, "CHECKLIST_MODEL_TIMEOUT_SECONDS", 180),
            callback_reserve_seconds=_positive_int(env, "CHECKLIST_CALLBACK_RESERVE_SECONDS", 40),
            ocr_backend=env.get("CHECKLIST_OCR_BACKEND", default_backend).strip().lower(),
            mineru_url=env.get("CHECKLIST_MINERU_URL", "").strip(),
            mineru_model=env.get("CHECKLIST_MINERU_MODEL", "model").strip(),
            mineru_timeout=_positive_int(env, "CHECKLIST_MINERU_TIMEOUT", 30),
            mineru_max_concurrency=_positive_int(env, "CHECKLIST_MINERU_MAX_CONCURRENCY", 4),
            ocr_model_dir=Path(env.get("CHECKLIST_OCR_MODEL_DIR", str(site / "ocr_models"))).resolve(),
            ocr_language=env.get("CHECKLIST_OCR_LANGUAGE", "ch").strip().lower(),
            ocr_min_confidence=float(env.get("CHECKLIST_OCR_MIN_CONFIDENCE", ".65")),
            ocr_concurrency=_positive_int(env, "CHECKLIST_OCR_CONCURRENCY", 1),
        )
