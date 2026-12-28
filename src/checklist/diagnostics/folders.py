"""Readable CP task folders. Internal IDs are still used for database joins."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re

BEIJING = timezone(timedelta(hours=8))


def stem(task, moment):
    safe = re.sub(r"[^\w.-]", "_", str(task)).strip(". ")[:60] or "未受理"
    if safe.split(".")[0].upper() in {"CON","PRN","AUX","NUL",*(f"COM{i}" for i in range(10)),
                                     *(f"LPT{i}" for i in range(10))}:
        safe = "_" + safe
    return f"{safe}_{moment.astimezone(BEIJING):%Y%m%d%H%M}"


def candidates(base):
    yield base
    number = 2
    while True:
        yield f"{base}_{number:02d}"
        number += 1


def local_folder(root, task, previous=None):
    root = Path(root).resolve()
    for name in candidates(stem(task, datetime.now(BEIJING))):
        path = root / name
        try:
            if previous is None:
                path.mkdir(parents=True)
            elif previous != path:
                if path.exists():
                    continue
                previous.rename(path)
            return path
        except FileExistsError:
            continue


def register(conn, generation, task, created, detailed):
    moment = datetime.fromtimestamp(created/1000, BEIJING)
    for name in candidates(stem(task, moment)):
        folder = f"{moment:%Y%m%d}/{name}"
        if conn.execute("""INSERT INTO task_folders
                (generation_id,folder,detailed) VALUES (?,?,?) ON CONFLICT(folder) DO NOTHING""",
                (generation, folder, detailed)).rowcount:
            return
