from __future__ import annotations
import os, subprocess, datetime
from config import settings


def create_mongodump() -> str:
    os.makedirs(settings.backup_dir, exist_ok=True)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
    output = os.path.abspath(os.path.join(settings.backup_dir, f"mongo_backup_{stamp}.archive.gz"))
    # Requires mongodump binary and a URI with backup permissions.
    subprocess.run(["mongodump", f"--uri={settings.mongo_uri}", f"--archive={output}", "--gzip"], check=True, timeout=900)
    return output


def restore_mongodump(path: str, confirmation: str) -> None:
    if confirmation != "RESTORE_DATABASE":
        raise ValueError("Explicit RESTORE_DATABASE confirmation required")
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    subprocess.run(["mongorestore", f"--uri={settings.mongo_uri}", f"--archive={path}", "--gzip", "--drop"], check=True, timeout=1800)
