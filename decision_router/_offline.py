"""Shared readers for bounded offline JSON diagnostics. Never follow schema links."""
import json
from pathlib import Path
import stat


def _reject(_value):
    raise ValueError("non-finite JSON value")


def _pairs(items):
    obj = {}
    for key, value in items:
        if key in obj:
            raise ValueError("duplicate JSON key")
        obj[key] = value
    return obj


def read_object(path, limit=8 * 1024 * 1024):
    """Do not include private paths, content or decoder errors in messages."""
    try:
        path = Path(path)
        if not stat.S_ISREG(path.stat().st_mode):
            raise ValueError
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError
        doc = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_pairs, parse_constant=_reject)
        if not isinstance(doc, dict):
            raise ValueError
        # Reject float overflow, invalid UTF-16 pairs and unusable nested values.
        json.dumps(doc, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return doc
    except (OSError, ValueError, RecursionError, OverflowError):
        raise ValueError(f"expected a readable finite UTF-8 JSON object up to {limit} bytes") from None
