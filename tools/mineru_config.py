"""Read MineruModel from a shared INI file or a legacy YAML file."""
import configparser
import os
from pathlib import Path
import sys


def _load(source):
    if isinstance(source, configparser.ConfigParser):
        return source["MineruModel"]
    path = Path(source)
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".ini":
        cfg = configparser.ConfigParser(interpolation=None)
        cfg.read_string(text)
        return cfg["MineruModel"]

    import yaml
    try:
        return yaml.safe_load(text)["MineruModel"]
    except yaml.YAMLError:
        raise ValueError("Invalid MineruModel YAML configuration") from None


def mineru_env(source):
    try:
        model = _load(source)
        result = {
            "CHECKLIST_OCR_BACKEND": "mineru",
            "CHECKLIST_MINERU_URL": model["openai_api_base"].strip(),
            "CHECKLIST_MINERU_MODEL": model.get("openai_api_name", "model").strip(),
            "CHECKLIST_MINERU_TIMEOUT": str(model.get("http_timeout", 30)),
            "CHECKLIST_MINERU_MAX_CONCURRENCY": str(model.get("max_concurrency", 4)),
        }
        key = os.environ.get("CHECKLIST_MINERU_API_KEY") or model.get("openai_api_key", "")
        if key:
            result["CHECKLIST_MINERU_API_KEY"] = key.strip()
        return result
    except (configparser.Error, AttributeError, KeyError, TypeError):
        raise ValueError("请检查 [MineruModel] 配置和 openai_api_base 地址") from None


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from checklist.cli.__main__ import main
    if len(sys.argv) < 3:
        sys.exit("Usage: python tools/mineru_config.py <config.ini|config.yaml> ocr --pdf <pdf> --output <json>")
    os.environ.update(mineru_env(sys.argv[1]))
    sys.exit(main(sys.argv[2:]))
