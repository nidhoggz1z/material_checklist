
"""Resolve standalone transport configuration without falling back to other services."""
from dataclasses import asdict, dataclass, field
from hashlib import sha256
import json
from pathlib import Path
import re

import httpx

from checklist.jobs.submit import RunConfig
from checklist.models.profiles import NODES, Profile
from checklist.sources.download import DownloadEndpoint, DownloadError, Downloader

ALGORITHM_VERSION = "10"
DEFAULT_CP_HEADERS = {
    "c-version": "4.0", "g-svc-cd": "152517942", "g-cnsm-side-sys-ind": "HAW",
    "g-chnl-id": "HAW", "g-chnl-trans-cd": "01",
}


def url(value):
    parsed = httpx.URL(value)
    if (parsed.scheme not in {"http", "https"} or not parsed.host or parsed.userinfo
            or parsed.query or parsed.fragment or any(c.isspace() for c in value)):
        raise ValueError("Expected an HTTP(S) service endpoint without credentials")
    return str(parsed)


def credential(root, name):
    if not name or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", name):
        raise ValueError("Invalid credential file reference")
    root = Path(root).resolve()
    path = root / name
    if path.resolve().parent != root or path.is_symlink():
        raise ValueError("Credential file is outside the configured directory")
    value = path.read_text(encoding="utf-8").strip()
    if not value:
        raise ValueError("Credential file is empty")
    return value


def _strings(data):
    value = json.loads(data)
    if not isinstance(value, dict) or any(not isinstance(s, str) for s in value.values()):
        raise ValueError("Expected a JSON object of string values")
    return value


def _header(value):
    return bool(value) and value.isascii() and all(32 <= ord(c) < 127 for c in value)


def _chat_endpoint(value):
    endpoint = url(value)
    path = httpx.URL(endpoint).path.rstrip("/")
    if not path:
        return endpoint.rstrip("/") + "/v1/chat/completions"
    if path.endswith("/v1"):
        return endpoint.rstrip("/") + "/chat/completions"
    return endpoint


def model_configuration(settings, env):
    if (settings.environment != "development" and settings.model_kind == "deepseek"
            and env.get("CHECKLIST_MODEL_KIND") != "deepseek"):
        raise ValueError("No model service explicitly configured")
    simple_model = "CHECKLIST_MODEL_API_KEY" in env
    profiles = {}
    for node in NODES:
        prefix = f"CHECKLIST_MODEL_{node.upper()}_"
        endpoint = env.get(prefix + "URL") or env.get("CHECKLIST_MODEL_URL", "")
        name = env.get(prefix + "NAME") or env.get("CHECKLIST_MODEL_NAME", "")
        if not name.strip():
            raise ValueError("Missing model name")
        options = {}
        for key in ("timeout", "input_limit", "output_limit"):
            raw = env.get(prefix + key.upper())
            if raw is not None:
                options[key] = int(raw)
                if options[key] <= 0:
                    raise ValueError("Model limits must be positive")
        target = _chat_endpoint(endpoint) if simple_model else url(endpoint)
        profiles[node] = Profile.bundled(node, target, name, **options)
    if simple_model:
        key = env["CHECKLIST_MODEL_API_KEY"].strip()
    else:
        key = credential(settings.credentials_dir, env["CHECKLIST_MODEL_KEY_FILE"])
    if not _header(key):
        raise ValueError("Invalid model credential format")
    return profiles, key


def run_configuration(settings, profiles):
    digest = sha256(json.dumps({k: asdict(v) for k, v in profiles.items()}, sort_keys=True).encode()).hexdigest()
    control = dict(kind=settings.model_kind, fixed=settings.fixed_non_thinking,
                   body=json.loads(settings.non_thinking_control or "{}"))
    version = sha256(json.dumps([digest, control], sort_keys=True).encode()).hexdigest()
    return RunConfig(version, digest, {"profilesDigest": digest, "modelControl": control,
                                       "profiles": {key: asdict(profile) for key, profile in profiles.items()},
                                       "algorithmVersion": ALGORITHM_VERSION})


@dataclass(frozen=True)
class Network:
    profiles: dict
    model_key: str = field(repr=False)
    images: Downloader = field(repr=False)
    cp_url: str
    cp_headers: dict = field(repr=False)


def network_configuration(settings, env, clock, image_transport=None):
    profiles, key = model_configuration(settings, env)

    def endpoint(prefix):
        value = env.get(f"CHECKLIST_{prefix}_URL")
        if not value:
            return None
        auth = env.get(f"CHECKLIST_{prefix}_AUTH_FILE")
        if prefix == "IMAGE" and "CHECKLIST_IMAGE_AU" in env:
            au = env["CHECKLIST_IMAGE_AU"].strip()
            params = {"au": au} if au else {}
        else:
            params = _strings(credential(settings.credentials_dir, auth)) if auth else {}
        return DownloadEndpoint(url(value), params)

    try:
        image = endpoint("IMAGE")
        fallback = endpoint("IMAGE_FALLBACK")
        allowed = tuple(url(part.strip()) for part in env.get("CHECKLIST_IMAGE_ALLOWED", "").split(",")
                        if part.strip())
        images = Downloader(clock, allowed=allowed, primary=image, fallback=fallback, transport=image_transport)
    except DownloadError as exc:
        raise ValueError("Invalid image service configuration") from exc
    if not images.scopes:
        raise ValueError("No image source configured")
    headers = DEFAULT_CP_HEADERS
    if "CHECKLIST_CP_HEADERS" in env:
        headers = _strings(env["CHECKLIST_CP_HEADERS"])
    if not all(_header(headers.get(name, "")) for name in DEFAULT_CP_HEADERS):
        raise ValueError("Missing or invalid CP headers")
    return Network(profiles, key, images, url(env["CHECKLIST_CP_URL"]), {k: headers[k] for k in DEFAULT_CP_HEADERS})
