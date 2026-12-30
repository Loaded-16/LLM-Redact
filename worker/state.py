"""Placeholder numbers that never start again.

If <PERSON_1> meant Rami in one chat and Sara after "Forget all" or a restart,
restoring the old chat would show the wrong person. So the last number used per
type is kept on disk. Only counts are stored: no names, no values, no files.
A lock keeps several copies of the server from handing out the same number.
"""

import json
import os
import secrets
import sys

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

_fallback = {}


def state_dir():
    custom = os.environ.get("REDACTOR_STATE")
    if custom:
        return custom
    home = os.path.expanduser("~")
    if sys.platform == "darwin":
        return os.path.join(home, "Library", "Application Support", "LLM-Redact")
    return os.path.join(home, ".local", "share", "llm-redact")


def _first_number():
    """Older versions restarted at 1, so a first run here starts well above them."""
    return 0 if os.environ.get("REDACTOR_STATE") else 100


def next_number(kind):
    try:
        folder = state_dir()
        os.makedirs(folder, mode=0o700, exist_ok=True)
        fd = os.open(os.path.join(folder, "counters.json"), os.O_RDWR | os.O_CREAT, 0o600)
        with os.fdopen(fd, "r+", encoding="utf-8") as f:
            if fcntl:
                fcntl.flock(f, fcntl.LOCK_EX)
            raw = f.read()
            counts = json.loads(raw) if raw.strip() else {}
            start = 0 if kind == "DOCUMENT" else _first_number()
            counts[kind] = int(counts.get(kind, start)) + 1
            f.seek(0)
            f.write(json.dumps(counts))
            f.truncate()
            f.flush()
            os.fsync(f.fileno())
            return counts[kind]
    except (OSError, ValueError, TypeError, AttributeError):
        # No usable file: start at a random high number, so a clash with an
        # older placeholder stays very unlikely.
        if kind not in _fallback:
            _fallback[kind] = 10_000 + secrets.randbelow(900_000)
        _fallback[kind] += 1
        return _fallback[kind]
