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
import re
import sqlite3
import time

from .bandit import _group_salt
from .calibration import SettingError
from .host import state_db_path
from .inputs import SIGNALS


ENFORCE_VALUES = ("allow", "ask", "deny")
_PRIORITY = {"deny": 0, "ask": 1, "allow": 2}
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
    """Parse the small TOML subset boundaries files use, for Python 3.10.

    Supports [[rule]] tables with string, boolean and string-array values.
    Anything else raises ValueError, which the caller treats as unreadable.
    """
    rules = []
    current = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line == "[[rule]]":
            current = {}
            rules.append(current)
            continue
        if current is None or "=" not in line:
            raise ValueError("unsupported boundaries TOML")
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) or key in current:
            raise ValueError("unsupported boundaries TOML")
        if value.startswith("["):
            if not value.endswith("]"):
                raise ValueError("unsupported boundaries TOML")
            inner = value[1:-1].strip()
            items = [] if not inner else [item.strip() for item in inner.split(",")]
            parsed = []
            for item in items:
                if len(item) < 2 or item[0] != '"' or item[-1] != '"':
                    raise ValueError("unsupported boundaries TOML")
                parsed.append(json.loads(item))
            current[key] = parsed
        elif value.startswith('"'):
            current[key] = json.loads(value)
        elif value in ("true", "false"):
            current[key] = value == "true"
        else:
            raise ValueError("unsupported boundaries TOML")
    return {"rule": rules}


def _parse_toml(text: str) -> dict:
    try:
        import tomllib
    except ModuleNotFoundError:  # Python 3.10
        return _parse_toml_subset(text)
    return tomllib.loads(text)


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
                or enforce not in ENFORCE_VALUES or signals is None or exclude is None):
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
        with open(path, encoding="utf-8") as handle:
            text = handle.read(262144)
        rules = parse_rules(_parse_toml(text))
    except (OSError, ValueError, UnicodeDecodeError):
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
