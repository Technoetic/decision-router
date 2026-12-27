"""Opt-in action-boundary declarations and a deterministic sentinel (v0.28.0).

Pattern source: AgentSpec-style trigger -> check -> enforce rules declared as
readable data instead of code (arXiv:2503.18666; no code or dependency used).
The user declares per-action-class boundaries in a TOML file; before any
remote decision call, the sentinel evaluates the submission's finite public
intent signals against the rules with priority
deny -> ask (require approval) -> allow -> default deny.

This hook cannot block tool execution in the host. The sentinel governs only
whether this router intervenes: `deny` silences the router with no remote
call, `ask` lets the judgment through with an approval-required notice, and
`allow` proceeds as before. It is an intervention sentinel, not an execution
guard, and the host remains responsible for approving irreversible actions.

Only rule names, the enforce verdict and a keyed digest of the signal set are
recorded in a local ledger; the request text is never stored. A boundaries
file that cannot be read or validated fails closed (deny) rather than
silently disabling the declared boundaries.
"""

from contextlib import closing
from dataclasses import dataclass
import hashlib
import hmac
import json
import os
import stat
import re
import sqlite3
import time

from .bandit import _group_salt
from .calibration import SettingError
from .host import state_db_path
from .inputs import SIGNALS


ENFORCE_VALUES = ("allow", "ask", "deny")
_PRIORITY = {"deny": 0, "ask": 1, "allow": 2}
MAX_POLICY_BYTES = 262144
MAX_RULES = 64
MAX_ENTRIES = 1024
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_RANGE = ("null or an object with only enabled (true or false), path (the boundaries "
          "TOML file, required when enabled) and default (allow, ask or deny)")


@dataclass(frozen=True)
class Rule:
    name: str
    action_class: str
    enforce: str
    signals: tuple = ()
    exclude_signals: tuple = ()

    def matches(self, signals) -> bool:
        if self.action_class != "*" and self.action_class not in signals:
            return False
        return set(self.signals) <= set(signals) and not set(self.exclude_signals) & set(signals)


@dataclass(frozen=True)
class BoundariesConfig:
    rules: tuple = ()
    default_enforce: str = "deny"
    unreadable: bool = False


def _parse_toml_subset(text: str) -> dict:
    """Portable, bounded, single-line TOML subset used on every Python.

    Accept [[rule]] tables, bare keys, unescaped basic/literal strings,
    arrays of those strings (including a trailing comma), full-line and
    trailing comments, and CRLF/LF. Reject unsupported syntax consistently
    rather than interpreting a policy differently on Python 3.10 vs 3.12.
    """
    # TOML 1.0 allows tab, LF, and CRLF, not other raw control characters.
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]|\r(?!\n)", text):
        raise ValueError("unsupported boundaries TOML")
    rules = []
    current = None
    def string_at(line, pos):
        if pos >= len(line) or line[pos] not in ('"', "'"):
            raise ValueError("unsupported boundaries TOML")
        quote = line[pos]
        end = line.find(quote, pos + 1)
        if end < 0:
            raise ValueError("unsupported boundaries TOML")
        content = line[pos + 1:end]
        if quote == '"' and "\\" in content:
            raise ValueError("unsupported boundaries TOML")
        return content, end + 1

    def skip_space(line, pos):
        while pos < len(line) and line[pos] in " \t":
            pos += 1
        return pos

    def read_value(line):
        pos = 0
        if line.startswith("["):
            pos = skip_space(line, 1)
            values = []
            while pos < len(line) and line[pos] != "]":
                item, pos = string_at(line, pos)
                values.append(item)
                if len(values) > len(SIGNALS):
                    raise ValueError("too many boundary signals")
                pos = skip_space(line, pos)
                if pos < len(line) and line[pos] == ",":
                    pos = skip_space(line, pos + 1)
                elif pos < len(line) and line[pos] == "]":
                    break
                else:
                    raise ValueError("unsupported boundaries TOML")
            if pos >= len(line) or line[pos] != "]":
                raise ValueError("unsupported boundaries TOML")
            value, pos = values, pos + 1
        elif line.startswith(('"', "'")):
            value, pos = string_at(line, 0)
        elif line.startswith("true"):
            value, pos = True, 4
        elif line.startswith("false"):
            value, pos = False, 5
        else:
            raise ValueError("unsupported boundaries TOML")
        pos = skip_space(line, pos)
        if pos < len(line) and line[pos] != "#":
            raise ValueError("unsupported boundaries TOML")
        return value

    for raw_line in text.split("\n"):
        line = raw_line.strip(" \t\r")
        if not line or line.startswith("#"):
            continue
        if re.fullmatch(r"\[\[rule\]\][ \t]*(?:#.*)?", line):
            current = {}
            rules.append(current)
            if len(rules) > MAX_RULES:
                raise ValueError("too many boundary rules")
            continue
        if current is None or "=" not in line:
            raise ValueError("unsupported boundaries TOML")
        key, _, value = line.partition("=")
        key, value = key.strip(" \t"), value.strip(" \t")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) or key in current:
            raise ValueError("unsupported boundaries TOML")
        current[key] = read_value(value)
    return {"rule": rules}


def _parse_toml(text: str) -> dict:
    # Use the same grammar on every supported Python rather than selecting a
    # broader grammar depending on tomllib availability.
    return _parse_toml_subset(text)


def _signal_list(value) -> tuple | None:
    if value is None:
        return ()
    if (not isinstance(value, list) or len(value) > len(SIGNALS)
            or any(not isinstance(item, str) or item not in SIGNALS for item in value)
            or len(set(value)) != len(value)):
        return None
    return tuple(value)


def parse_rules(data) -> tuple | None:
    """Validate parsed TOML into rules; None when anything is malformed."""
    if not isinstance(data, dict) or set(data) - {"rule"}:
        return None
    raw_rules = data.get("rule", [])
    if not isinstance(raw_rules, list) or len(raw_rules) > MAX_RULES:
        return None
    rules, names = [], set()
    for raw in raw_rules:
        if not isinstance(raw, dict) or set(raw) - {"name", "action_class", "enforce",
                                                     "signals", "exclude_signals"}:
            return None
        name, action_class, enforce = raw.get("name"), raw.get("action_class"), raw.get("enforce")
        signals = _signal_list(raw.get("signals"))
        exclude = _signal_list(raw.get("exclude_signals"))
        if (not isinstance(name, str) or not _NAME.fullmatch(name) or name in names
                or not isinstance(action_class, str)
                or (action_class != "*" and action_class not in SIGNALS)
                or not isinstance(enforce, str) or enforce not in ENFORCE_VALUES
                or signals is None or exclude is None):
            return None
        names.add(name)
        rules.append(Rule(name, action_class, enforce, signals, exclude))
    return tuple(rules)


def load_config(settings: dict) -> BoundariesConfig | None:
    """Parse the opt-in `boundaries` setting; None keeps earlier behaviour.

    An enabled setting whose file is missing or invalid returns a fail-closed
    config (every verdict deny) instead of raising, so declared boundaries
    are never silently dropped.
    """
    raw = settings.get("boundaries")
    if raw is None or raw is False:
        return None
    if not isinstance(raw, dict) or set(raw) - {"enabled", "path", "default"}:
        raise SettingError("boundaries", _RANGE)
    if type(raw.get("enabled", False)) is not bool:
        raise SettingError("boundaries.enabled", "true or false")
    if not raw.get("enabled", False):
        return None
    default = raw.get("default", "deny")
    if default not in ENFORCE_VALUES:
        raise SettingError("boundaries.default", _RANGE)
    path = raw.get("path")
    if not isinstance(path, str) or not 0 < len(path) <= 1024:
        raise SettingError("boundaries.path", _RANGE)
    try:
        # Non-regular files (especially FIFOs) must not block the hook.
        # The descriptor is also checked after open; O_NONBLOCK protects
        # against a pathname switched to a FIFO between stat and open.
        if not stat.S_ISREG(os.stat(path).st_mode):
            raise ValueError("boundaries file not regular")
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_POLICY_BYTES:
                raise ValueError("boundaries file size or type")
            data = handle.read(MAX_POLICY_BYTES + 1)
        if len(data) > MAX_POLICY_BYTES:
            raise ValueError("boundaries file too large")
        rules = parse_rules(_parse_toml(data.decode("utf-8")))
    except (OSError, ValueError, UnicodeDecodeError, RecursionError, OverflowError):
        rules = None
    if rules is None:
        return BoundariesConfig((), "deny", unreadable=True)
    return BoundariesConfig(rules, default)


def evaluate(config: BoundariesConfig, signals) -> dict:
    """Sentinel verdict for one submission's signal set, without any model call."""
    if config.unreadable:
        return {"enforce": "deny", "rule": "boundaries_unreadable", "matched": []}
    matched = [rule for rule in config.rules if rule.matches(signals)]
    if not matched:
        return {"enforce": config.default_enforce, "rule": "default", "matched": []}
    matched.sort(key=lambda rule: _PRIORITY[rule.enforce])
    winner = matched[0]
    return {"enforce": winner.enforce, "rule": winner.name,
            "matched": [rule.name for rule in matched]}


def verdict_digest(signals, verdict: dict) -> str | None:
    """Keyed digest of the signal set and verdict; no request text involved."""
    try:
        salt = _group_salt()
    except (OSError, ValueError):
        return None
    payload = json.dumps(("boundaries/1", sorted(signals), verdict["enforce"], verdict["rule"]),
                         ensure_ascii=True).encode("ascii")
    return hmac.new(salt, payload, hashlib.sha256).hexdigest()[:32]


def record_verdict(signals, verdict: dict, *, now: float | None = None) -> None:
    """Append the verdict to the local ledger (digest, rule, verdict, count)."""
    digest = verdict_digest(signals, verdict)
    if not digest:
        return
    ts = time.time() if now is None else now
    try:
        with closing(sqlite3.connect(state_db_path("boundaries.sqlite3"), timeout=0.15)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS boundary_verdicts ("
                "digest TEXT PRIMARY KEY, enforce TEXT NOT NULL, rule TEXT NOT NULL,"
                " last_seen REAL NOT NULL, verdicts INTEGER NOT NULL DEFAULT 0)")
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO boundary_verdicts(digest, enforce, rule, last_seen, verdicts) "
                "VALUES (?, ?, ?, ?, 1) ON CONFLICT(digest) DO UPDATE SET "
                "last_seen=excluded.last_seen, verdicts=verdicts+1",
                (digest, verdict["enforce"], verdict["rule"], ts))
            count = db.execute("SELECT COUNT(*) FROM boundary_verdicts").fetchone()[0]
            if count > MAX_ENTRIES:
                db.execute(
                    "DELETE FROM boundary_verdicts WHERE digest IN ("
                    "SELECT digest FROM boundary_verdicts ORDER BY last_seen ASC LIMIT ?)",
                    (count - MAX_ENTRIES,))
    except (sqlite3.Error, OSError, ValueError, TypeError):
        pass
