import json
import os
import threading
import time
from pathlib import Path

APP_DIR = Path(os.environ.get("PHOTOSTORY_HOME", Path.home() / ".photostory"))
USER_AGENT = "photostory-evidence/0.1 (personal photo report tool)"


def _retry(fn, tries=40):
    """Windows refuses to open or replace a file while another thread has it open, so try again for
    a couple of seconds before giving up."""
    for n in range(tries):
        try:
            return fn()
        except PermissionError:
            if n == tries - 1:
                raise
            time.sleep(0.05)


def load_json(path, default):
    """The file's contents, or default if there is no such file or it isn't JSON. A file that exists
    but can't be opened is an error: treating it as empty could lead to it being overwritten."""
    def read():
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)

    try:
        return _retry(read)
    except (FileNotFoundError, NotADirectoryError, ValueError):
        return default


def save_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f"{path.suffix}.{threading.get_ident()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    _retry(lambda: os.replace(tmp, path))


def clean_path(text):
    """A path as people paste it: without quotes (Windows' "Copy as path" adds them), with ~ expanded."""
    text = (text or "").strip().strip('"').strip("'").strip()
    return os.path.expanduser(text) if text else ""


def number(value, default):
    """A number from a settings box, or default if the box was left blank."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


class Store:
    """A small key-value store in SQLite, for caches too big to rewrite as JSON on every change."""

    def __init__(self, path):
        import sqlite3

        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        self.db.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)")

    def get(self, key, default=None):
        row = self.db.execute("SELECT v FROM kv WHERE k = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO kv VALUES (?, ?)", (key, json.dumps(value)))

    def keys(self, prefix):
        return [r[0] for r in self.db.execute("SELECT k FROM kv WHERE k >= ? AND k < ?", (prefix, prefix + "￿"))]

    def commit(self):
        self.db.commit()

    def close(self):
        self.db.commit()
        self.db.close()
