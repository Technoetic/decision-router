"""Verified local decision cache (vCache/Surplus), fail-open circuit breaker, and privacy-safe telemetry."""

from contextlib import closing
import hashlib
import json
import math
import sqlite3
import time

from .host import state_db_path
from .providers import (EMBED, ERRORS, GEMINI, JEV, PPLX, RERANK, STAGES, TRANSIENT_CODES, WIZ,
                        ProviderError, _answer as validate_answer, estimate_cost)


MAX_CACHE_ENTRIES = 512
MAX_TELEMETRY_BYTES = 256 * 1024
# Every telemetry line carries this constant. Lines written by earlier releases
# have no "schema" key and no "stages".
TELEMETRY_SCHEMA = "avdr.telemetry/2"
TELEMETRY_ALLOWLIST = frozenset({
    "ts", "route", "model", "latency_ms", "usage", "strength", "margin",
    "escalated", "agreed", "abstained", "cache_hit", "circuit_open", "failed", "error_code",
    "cost_usd", "bandit_arm", "fallback", "meta_verified", "quality_dial",
    "budget_stop", "cost_incomplete", "fallback_error", "requested_model",
    "threshold", "threshold_source", "script", "lint_flagged", "stages",
    "tiebreaker", "tiebreaker_model", "tiebreaker_consensus",
    "score_axes", "tool_adjust", "intervention_suppressed",
})
STAGE_KEYS = ("embed", "rerank", "jev", "gemini", "wiz", "pplx")
SKIP_REASONS = frozenset({"cache_hit", "circuit_open", "cost_budget", "deadline", "retry_after",
                         "intervention_cooldown", "intervention_resolved"})
_STAGE_FAMILIES = ("ok", "failed", "skipped", "unavailable", "not_attempted")


def _strict_float(value):
    num = float(value)
    if not math.isfinite(num):
        raise ValueError("non-finite float")
    return num


def _cache_key(model: str, state: str, questions: dict, cal_tag: str) -> str:
    # Older rows may contain fallback replies filed under the requested model.
    payload = json.dumps(["origin-v2", model, state, questions, cal_tag],
                         ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _open_decision_db():
    db = sqlite3.connect(state_db_path("decision_cache.sqlite3"), timeout=0.15)
    try:
        db.execute(
            "CREATE TABLE IF NOT EXISTS decisions ("
            "key TEXT PRIMARY KEY, answer TEXT NOT NULL, hits INTEGER NOT NULL,"
            " verified INTEGER NOT NULL DEFAULT 0,"
            " errors INTEGER NOT NULL, expires_at REAL NOT NULL, touched REAL NOT NULL)"
        )
        cols = {row[1] for row in db.execute("PRAGMA table_info(decisions)").fetchall()}
        if "verified" not in cols:
            db.execute("ALTER TABLE decisions ADD COLUMN verified INTEGER NOT NULL DEFAULT 0")
    except sqlite3.Error:
        db.close()
        raise
    return db


def _validate_cached_answer(raw_answer: str, questions: dict) -> dict | None:
    if not isinstance(raw_answer, str) or len(raw_answer) > 65536 or len(questions) != 1:
        return None
    try:
        answer = json.loads(raw_answer, parse_float=_strict_float, parse_constant=_strict_float)
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(answer, dict):
        return None
    question = next(iter(questions.values()))
    try:
        validate_answer(answer, question)
    except ProviderError:
        return None
    return answer


def cache_get(model: str, state: str, questions: dict, *, cal_tag: str = "",
              delta: float = 0.05, now: float | None = None) -> dict | None:
    """Return validated cached decision answer if unexpired and within error-rate budget delta."""
    ts = time.time() if now is None else now
    key = _cache_key(model, state, questions, cal_tag)
    try:
        with closing(_open_decision_db()) as db:
            row = db.execute(
                "SELECT answer, verified, errors, expires_at FROM decisions WHERE key=?", (key,)
            ).fetchone()
            if not row:
                return None
            raw_answer, verified, errors, expires_at = row
            if expires_at <= ts:
                return None
            # vCache / Surplus error-budget guard: only verified feedback counts in denominator.
            if verified > 0 and (errors / verified) > delta:
                return None
            if errors > 0 and verified == 0:
                return None
            answer = _validate_cached_answer(raw_answer, questions)
            if answer is None:
                return None
            with db:
                db.execute("UPDATE decisions SET hits=hits+1, touched=? WHERE key=?", (ts, key))
            return answer
    except (sqlite3.Error, OSError, ValueError, TypeError):
        return None


def cache_put(model: str, state: str, questions: dict, answer: dict, *, ttl: float,
              cal_tag: str = "", now: float | None = None) -> None:
    """Store a non-private local descriptor decision with bounded TTL and size."""
    if ttl <= 0:
        return
    ts = time.time() if now is None else now
    key = _cache_key(model, state, questions, cal_tag)
    try:
        encoded = json.dumps(answer, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        with closing(_open_decision_db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM decisions WHERE expires_at <= ?", (ts,))
            db.execute(
                "INSERT OR REPLACE INTO decisions(key, answer, hits, verified, errors, expires_at, touched)"
                " VALUES (?, ?, 0, 0, 0, ?, ?)",
                (key, encoded, ts + ttl, ts),
            )
            count = db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0]
            if count > MAX_CACHE_ENTRIES:
                db.execute(
                    "DELETE FROM decisions WHERE key IN ("
                    "SELECT key FROM decisions ORDER BY touched ASC LIMIT ?)",
                    (count - MAX_CACHE_ENTRIES,),
                )
    except (sqlite3.Error, OSError, ValueError, TypeError):
        pass


def cache_record_feedback(model: str, state: str, questions: dict, *, matched: bool,
                          cal_tag: str = "", delta: float = 0.05, now: float | None = None) -> bool:
    """Update per-entry error-budget ledger atomically (Surplus/vCache); returns False if invalidated."""
    ts = time.time() if now is None else now
    key = _cache_key(model, state, questions, cal_tag)
    try:
        with closing(_open_decision_db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT verified, errors FROM decisions WHERE key=?", (key,)).fetchone()
            if not row:
                return False
            verified = row[0] + 1
            errors = row[1] + (0 if matched else 1)
            if (errors / verified) > delta:
                db.execute("DELETE FROM decisions WHERE key=?", (key,))
                return False
            db.execute(
                "UPDATE decisions SET verified=?, errors=?, touched=? WHERE key=?",
                (verified, errors, ts, key),
            )
            return True
    except (sqlite3.Error, OSError, ValueError, TypeError):
        return False


def _open_circuit_db():
    db = sqlite3.connect(state_db_path("circuit.sqlite3"), timeout=0.15)
    try:
        db.execute(
            "CREATE TABLE IF NOT EXISTS circuit ("
            "name TEXT PRIMARY KEY, failures INTEGER NOT NULL, open_until REAL NOT NULL)"
        )
    except sqlite3.Error:
        db.close()
        raise
    return db


def circuit_is_open(name: str = "bizrouter", *, now: float | None = None) -> bool:
    """Return True if the fail-open cooldown window is active."""
    ts = time.time() if now is None else now
    try:
        with closing(_open_circuit_db()) as db:
            row = db.execute("SELECT open_until FROM circuit WHERE name=?", (name,)).fetchone()
            return bool(row and row[0] > ts)
    except (sqlite3.Error, OSError, ValueError):
        return False


def circuit_record_success(name: str = "bizrouter") -> None:
    """Reset consecutive transient failure counter after a healthy exchange."""
    try:
        with closing(_open_circuit_db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR REPLACE INTO circuit(name, failures, open_until) VALUES (?, 0, 0.0)", (name,))
    except (sqlite3.Error, OSError, ValueError):
        pass


def circuit_record_failure(code: str, *, threshold: int, cooldown: float,
                           name: str = "bizrouter", allowed_fails: int | None = None,
                           now: float | None = None) -> bool:
    """Record a transient provider failure; returns True if circuit transitioned to open.

    LiteLLM's `allowed_fails` maps onto the threshold: the circuit opens after
    `allowed_fails + 1` consecutive transient failures when given, otherwise
    after `threshold` failures.
    """
    effective_threshold = (allowed_fails + 1) if allowed_fails is not None else threshold
    if effective_threshold <= 0 or cooldown <= 0 or code not in TRANSIENT_CODES:
        return False
    ts = time.time() if now is None else now
    try:
        with closing(_open_circuit_db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT failures FROM circuit WHERE name=?", (name,)).fetchone()
            failures = (row[0] if row else 0) + 1
            open_until = (ts + cooldown) if failures >= effective_threshold else 0.0
            db.execute(
                "INSERT OR REPLACE INTO circuit(name, failures, open_until) VALUES (?, ?, ?)",
                (name, failures, open_until),
            )
            return open_until > ts
    except (sqlite3.Error, OSError, ValueError):
        return False


def _stage_status_ok(status) -> bool:
    if not isinstance(status, str):
        return False
    if status in ("ok", "unavailable:budget", "not_attempted:local_cap"):
        return True
    kind, _, detail = status.partition(":")
    return (kind == "failed" and detail in ERRORS) or (kind == "skipped" and detail in SKIP_REASONS)


def _clean_stages(value) -> dict:
    """Rebuild per-stage entries from fixed names, a fixed status vocabulary and numbers only."""
    if not isinstance(value, dict):
        return {}
    clean = {}
    for name in STAGE_KEYS:
        entry = value.get(name)
        if not isinstance(entry, dict):
            continue
        status, ms, calls = entry.get("status"), entry.get("ms"), entry.get("calls")
        if (not _stage_status_ok(status) or type(ms) not in (int, float) or not math.isfinite(ms)
                or ms < 0 or type(calls) is not int or not 0 <= calls < 2**31):
            continue
        row = {"status": status, "ms": round(float(ms), 2), "calls": calls}
        if status.startswith("failed:") and entry.get("send_stage") in STAGES:
            row["send_stage"] = entry["send_stage"]
        clean[name] = row
    return clean


def record_telemetry(event: dict) -> None:
    """Append strictly allowlisted non-sensitive routing metrics to size-bounded local telemetry.jsonl."""
    clean = {"schema": TELEMETRY_SCHEMA}
    for key, value in event.items():
        if key not in TELEMETRY_ALLOWLIST:
            continue
        if isinstance(value, float) and not math.isfinite(value):
            continue
        clean[key] = _clean_stages(value) if key == "stages" else value
    if "ts" not in clean:
        clean["ts"] = round(time.time(), 3)
    try:
        path = state_db_path("telemetry.jsonl")
        line = json.dumps(clean, ensure_ascii=True, allow_nan=False, separators=(",", ":")) + "\n"
        if path.is_file() and path.stat().st_size >= MAX_TELEMETRY_BYTES:
            existing = path.read_bytes()
            tail = existing[-(MAX_TELEMETRY_BYTES // 2):]
            nl = tail.find(b"\n")
            kept = tail[nl + 1:] if nl >= 0 else b""
            path.write_bytes(kept + line.encode("utf-8"))
        else:
            with path.open("a", encoding="utf-8") as fp:
                fp.write(line)
    except (OSError, ValueError, TypeError):
        pass


def read_telemetry_events() -> list[dict]:
    """Local telemetry rows in file order; unreadable or malformed lines are skipped."""
    try:
        path = state_db_path("telemetry.jsonl")
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
    except (OSError, ValueError):
        return []
    events = []
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def telemetry_summary(group_by: str = "script") -> dict:
    """Group local telemetry rows and report how often each group escalated, fell back or failed.

    Reads only the local telemetry.jsonl this plugin wrote. Meant for checking
    whether one confidence threshold escalates some groups (for example Hangul
    versus Latin prompts) much more often than others.
    """
    if group_by not in ("script", "route", "model", "quality_dial", "threshold_source"):
        raise ValueError("invalid group_by")
    groups: dict[str, dict[str, int]] = {}
    events = read_telemetry_events()
    rows = len(events)
    for event in events:
        key = event.get(group_by)
        key = key if isinstance(key, str) and key else "unknown"
        bucket = groups.setdefault(key, {"total": 0, "decisions": 0, "escalated": 0,
                                         "fallback": 0, "abstained": 0, "failed": 0})
        bucket["total"] += 1
        bucket["decisions"] += event.get("route") in ("decision", "decision_to_tool")
        for field in ("escalated", "fallback", "abstained", "failed"):
            bucket[field] += event.get(field) is True
    for bucket in groups.values():
        bucket["escalation_rate"] = (round(bucket["escalated"] / bucket["decisions"], 4)
                                     if bucket["decisions"] else None)
    return {"group_by": group_by, "rows": rows, "groups": dict(sorted(groups.items())),
            **stage_summary(events)}


def _nearest_rank(ordered: list, percent: int):
    # The smallest observed value with at least `percent` % of the values at or below it
    # (integer ceiling, so no float rounding moves the rank).
    return ordered[max(0, -(-percent * len(ordered) // 100) - 1)]


def _ms_summary(values: list) -> dict:
    values = sorted(values)
    if not values:
        return {"n": 0}
    return {"n": len(values), "median": _nearest_rank(values, 50), "p90": _nearest_rank(values, 90),
            "p95": _nearest_rank(values, 95), "max": values[-1]}


def stage_summary(events: list) -> dict:
    """Count stage outcomes and summarize successful stage wall times over telemetry rows.

    Returns {"schemas": {schema or "none": rows}, "stages": {name: {...}},
    "total_ms": {...}}. For each stage: how many rows carry it, the send attempts,
    the count per status family, the count per non-ok status, and nearest-rank
    percentiles of `ms` over rows whose status is "ok". A stage's `ms` is the
    summed wall time of that stage's operations in one submission (several embed
    batches count as one entry). `total_ms` summarizes every row's `latency_ms`,
    the wall time of the whole routing step that the six-second budget limits.
    Rows from earlier releases have no stages and count only under "none".
    """
    schemas: dict[str, int] = {}
    stages: dict[str, dict] = {}
    ok_ms: dict[str, list] = {}
    totals = []
    for event in events:
        schema = event.get("schema")
        schema = schema if isinstance(schema, str) and schema else "none"
        schemas[schema] = schemas.get(schema, 0) + 1
        latency = event.get("latency_ms")
        if type(latency) in (int, float) and math.isfinite(latency) and latency >= 0:
            totals.append(float(latency))
        for name, entry in _clean_stages(event.get("stages")).items():
            bucket = stages.setdefault(name, {"entries": 0, "calls": 0,
                                              **{family: 0 for family in _STAGE_FAMILIES},
                                              "statuses": {}})
            bucket["entries"] += 1
            bucket["calls"] += entry["calls"]
            status = entry["status"]
            bucket[status.partition(":")[0]] += 1
            if status == "ok":
                ok_ms.setdefault(name, []).append(entry["ms"])
            else:
                bucket["statuses"][status] = bucket["statuses"].get(status, 0) + 1
    for name, bucket in stages.items():
        bucket["statuses"] = dict(sorted(bucket["statuses"].items()))
        bucket["ok_ms"] = _ms_summary(ok_ms.get(name, []))
    ordered = {name: stages[name] for name in STAGE_KEYS if name in stages}
    return {"schemas": dict(sorted(schemas.items())), "stages": ordered, "total_ms": _ms_summary(totals)}


def tool_usage_counts() -> dict:
    """Local per-tool usage counts from the daily_usage database (empty when never recorded)."""
    try:
        path = state_db_path(DAILY_USAGE_DB)
        if not path.is_file():
            return {}
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.15)
        try:
            table = db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='tool_usage'").fetchone()
            if not table:
                return {}
            return {name: int(count) for name, count in db.execute("SELECT name, count FROM tool_usage")
                    if isinstance(name, str) and isinstance(count, int) and count > 0}
        finally:
            db.close()
    except (sqlite3.Error, OSError, ValueError, TypeError):
        return {}


def record_tool_usage(names) -> None:
    """Increment the local tool usage ledger inside the existing daily_usage database.

    Called only when the opt-in usage_boost_cap is above zero. The table is
    created lazily so the default routing path writes nothing new.
    """
    clean = [name for name in dict.fromkeys(names) if isinstance(name, str) and name]
    if not clean:
        return
    try:
        db = sqlite3.connect(state_db_path(DAILY_USAGE_DB), timeout=0.15)
        try:
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS tool_usage (name TEXT PRIMARY KEY, count INTEGER NOT NULL)")
                for name in clean:
                    db.execute("INSERT INTO tool_usage(name, count) VALUES (?, 1) "
                               "ON CONFLICT(name) DO UPDATE SET count = count + 1", (name,))
        finally:
            db.close()
    except (sqlite3.Error, OSError, ValueError, TypeError):
        pass


DAILY_USAGE_DB = "daily_usage.sqlite3"
DAILY_USAGE_RETENTION_DAYS = 40
DAILY_COST_SAMPLE_LIMIT = 200
BUCKETS = ("cheap", "escalation", "retrieval")
MODEL_BUCKETS = {
    JEV: "cheap",
    WIZ: "cheap",
    PPLX: "cheap",
    GEMINI: "escalation",
    EMBED: "retrieval",
    RERANK: "retrieval",
}


def _utc_day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


def _usd(value: float) -> str:
    text = f"{value:.6f}".rstrip("0")
    whole, _, frac = text.partition(".")
    return whole + "." + frac.ljust(2, "0")


def _open_usage_db():
    db = sqlite3.connect(state_db_path(DAILY_USAGE_DB), timeout=0.15)
    try:
        db.execute(
            "CREATE TABLE IF NOT EXISTS daily_usage (day TEXT PRIMARY KEY, calls INTEGER NOT NULL,"
            " priced INTEGER NOT NULL, cost_usd REAL NOT NULL)"
        )
    except sqlite3.Error:
        db.close()
        raise
    return db


def _ensure_bucket_table(db) -> None:
    db.execute(
        "CREATE TABLE IF NOT EXISTS daily_usage_buckets ("
        "day TEXT NOT NULL, bucket TEXT NOT NULL, calls INTEGER NOT NULL,"
        " priced INTEGER NOT NULL, cost_usd REAL NOT NULL, PRIMARY KEY (day, bucket))"
    )


def _ensure_pacing_tables(db) -> None:
    db.execute(
        "CREATE TABLE IF NOT EXISTS daily_cost_samples ("
        "id INTEGER PRIMARY KEY, day TEXT NOT NULL,"
        " bucket TEXT NOT NULL, cost_usd REAL NOT NULL)"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS daily_pacing ("
        "day TEXT PRIMARY KEY, mu REAL NOT NULL, updates INTEGER NOT NULL)"
    )


class DailyCap:
    """Opt-in local limit on external calls, estimated USD, per-bucket caps, and budget pacing per UTC day.

    `reserve` runs before every send. It counts the attempt first, so a call
    that later fails, times out or is cancelled is still counted. When a limit
    is reached it raises `local_cap` and nothing more is sent until 00:00 UTC.
    The USD figure is an estimate from the user's `cost_prices` and the token
    usage of validated replies; failed attempts carry no usage and add no cost.
    The call that crosses the cost limit is sent; the next one is not. If the
    local state cannot be read or written before a send, nothing is sent (fail
    closed). If a validated reply's cost cannot be written, nothing more is sent
    in this submission, but that cost is missing from the day's total, so later
    submissions can go over the cost limit by that much.

    Optional ``bucket_caps`` applies separate daily call caps to the ``cheap``,
    ``escalation`` and ``retrieval`` buckets (BioQ 3-bucket quota pattern).
    Optional ``pacing`` applies online Dual Mirror Descent budget pacing
    (arXiv:2011.10124) and a quantile tail-cost guard (arXiv:2611.05835) to
    lower the escalation threshold smoothly when daily spend runs ahead of the
    UTC-day pace.
    """

    def __init__(self, call_cap: int | None, cost_cap: float | None, prices: dict | None, *,
                 clock=time.time, bucket_caps: dict | None = None, pacing: dict | None = None):
        self.call_cap = call_cap
        self.cost_cap = cost_cap
        self.prices = dict(prices or {})
        self.clock = clock
        self.bucket_caps = {k: v for k, v in (bucket_caps or {}).items() if k in BUCKETS and v is not None}
        self.pacing = dict(pacing) if pacing else None
        self.sent = 0
        self.blocked: dict | None = None
        self._day: str | None = None

    def _refuse(self, info: dict):
        self.blocked = info
        raise ProviderError("local_cap", "before_send")

    def reserve(self, model: str) -> None:
        if self.blocked is not None:
            raise ProviderError("local_cap", "before_send")
        now = self.clock()
        day = _utc_day(now)
        cutoff = _utc_day(now - DAILY_USAGE_RETENTION_DAYS * 86400)
        bucket = MODEL_BUCKETS.get(model, "cheap")
        info = None
        try:
            with closing(_open_usage_db()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("DELETE FROM daily_usage WHERE day < ?", (cutoff,))
                if self.bucket_caps:
                    _ensure_bucket_table(db)
                    db.execute("DELETE FROM daily_usage_buckets WHERE day < ?", (cutoff,))
                if self.pacing is not None:
                    _ensure_pacing_tables(db)
                    db.execute("DELETE FROM daily_cost_samples WHERE day < ?", (cutoff,))
                    db.execute("DELETE FROM daily_pacing WHERE day < ?", (cutoff,))
                row = db.execute("SELECT calls, priced, cost_usd FROM daily_usage WHERE day=?", (day,)).fetchone()
                calls, priced, cost = row if row else (0, 0, 0.0)
                if (type(calls) is not int or type(priced) is not int or type(cost) not in (int, float)
                        or not math.isfinite(cost) or calls < 0 or priced < 0 or cost < 0):
                    raise ValueError("invalid daily usage row")
                b_cap = self.bucket_caps.get(bucket)
                b_calls = 0
                if self.bucket_caps:
                    b_row = db.execute(
                        "SELECT calls FROM daily_usage_buckets WHERE day=? AND bucket=?", (day, bucket)
                    ).fetchone()
                    b_calls = b_row[0] if b_row else 0
                    if type(b_calls) is not int or b_calls < 0:
                        raise ValueError("invalid daily bucket row")
                if ((self.call_cap is not None and calls >= self.call_cap)
                        or (self.cost_cap is not None and cost >= self.cost_cap)):
                    info = {"reason": "reached", "calls": calls, "priced": priced, "cost_usd": float(cost)}
                elif b_cap is not None and b_calls >= b_cap:
                    info = {"reason": "bucket_reached", "bucket": bucket, "bucket_calls": b_calls,
                            "bucket_cap": b_cap, "calls": calls, "priced": priced, "cost_usd": float(cost)}
                else:
                    db.execute("INSERT OR IGNORE INTO daily_usage(day, calls, priced, cost_usd)"
                               " VALUES (?, 0, 0, 0.0)", (day,))
                    db.execute("UPDATE daily_usage SET calls = calls + 1 WHERE day = ?", (day,))
                    if self.bucket_caps:
                        db.execute("INSERT OR IGNORE INTO daily_usage_buckets(day, bucket, calls, priced, cost_usd)"
                                   " VALUES (?, ?, 0, 0, 0.0)", (day, bucket))
                        db.execute("UPDATE daily_usage_buckets SET calls = calls + 1 WHERE day = ? AND bucket = ?",
                                   (day, bucket))
        except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError):
            info = {"reason": "state_unavailable"}
        if info is not None:
            self._refuse(info)
        self.sent += 1
        self._day = day

    @property
    def cost_used(self) -> float | None:
        """Read today's UTC estimated USD spend read-only (0.0 if none yet, None on DB error)."""
        db_path = state_db_path("daily_usage.sqlite3")
        if not db_path.is_file():
            return 0.0
        day = _utc_day(self.clock())
        try:
            with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=0.15)) as db:
                row = db.execute("SELECT cost_usd FROM daily_usage WHERE day=?", (day,)).fetchone()
            if not row:
                return 0.0
            val = row[0]
            if type(val) in (int, float) and math.isfinite(val) and float(val) >= 0.0:
                return float(val)
            return None
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return None

    def record_usage(self, model: str, usage: dict) -> None:
        """Add the estimated USD of one validated reply to the day its attempt was counted on."""
        cost = estimate_cost(model, usage, self.prices)
        if cost is None or self._day is None:
            return
        bucket = MODEL_BUCKETS.get(model, "cheap")
        try:
            with closing(_open_usage_db()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("INSERT OR IGNORE INTO daily_usage(day, calls, priced, cost_usd)"
                           " VALUES (?, 0, 0, 0.0)", (self._day,))
                db.execute("UPDATE daily_usage SET priced = priced + 1, cost_usd = cost_usd + ? WHERE day = ?",
                           (cost, self._day))
                if self.bucket_caps:
                    _ensure_bucket_table(db)
                    db.execute("INSERT OR IGNORE INTO daily_usage_buckets(day, bucket, calls, priced, cost_usd)"
                               " VALUES (?, ?, 0, 0, 0.0)", (self._day, bucket))
                    db.execute("UPDATE daily_usage_buckets SET priced = priced + 1, cost_usd = cost_usd + ?"
                               " WHERE day = ? AND bucket = ?", (cost, self._day, bucket))
                if self.pacing is not None:
                    _ensure_pacing_tables(db)
                    db.execute("INSERT INTO daily_cost_samples(day, bucket, cost_usd) VALUES (?, ?, ?)",
                               (self._day, bucket, float(cost)))
                    db.execute(
                        "DELETE FROM daily_cost_samples WHERE day = ? AND bucket = ? AND id NOT IN ("
                        "SELECT id FROM daily_cost_samples WHERE day = ? AND bucket = ?"
                        " ORDER BY id DESC LIMIT ?)",
                        (self._day, bucket, self._day, bucket, DAILY_COST_SAMPLE_LIMIT),
                    )
        except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError):
            # The reply stays valid, but the day's total now lacks its cost: stop
            # sending for the rest of this submission instead of spending on an
            # under-count. The next reserve refuses with the state_unavailable notice.
            if self.blocked is None:
                self.blocked = {"reason": "state_unavailable"}

    def pacing_adjustment(self, base_threshold: float) -> dict:
        """Compute Dual Mirror Descent threshold drop and tail-cost guard for today's UTC budget.

        When overspending relative to the elapsed UTC day fraction, the dual
        multiplier ``mu`` increases toward 1.0 and lowers the effective
        escalation threshold (reducing strong-model calls). When under-pacing,
        ``mu`` relaxes toward 0.0 and leaves ``base_threshold`` unchanged.
        """
        if self.pacing is None or (self.cost_cap is None and self.call_cap is None):
            return {"active": False, "effective_threshold": float(base_threshold), "drop": 0.0,
                    "mu": 0.0, "tail_cost_guard": False, "tail_cost_q": None, "remaining_usd": None}
        now = self.clock()
        day = _utc_day(now)
        day_fraction = max(1.0 / 1440.0, (now % 86400.0) / 86400.0)
        step_size = float(self.pacing.get("step_size", 0.25))
        max_drop = float(self.pacing.get("max_threshold_drop", 0.15))
        tail_quantile = float(self.pacing.get("tail_quantile", 0.9))
        use_tail_guard = bool(self.pacing.get("tail_cost_guard", True))
        try:
            with closing(_open_usage_db()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                _ensure_pacing_tables(db)
                row = db.execute("SELECT calls, cost_usd FROM daily_usage WHERE day=?", (day,)).fetchone()
                calls, cost_usd = (row[0], float(row[1])) if row else (0, 0.0)
                if type(calls) is not int or calls < 0 or not math.isfinite(cost_usd) or cost_usd < 0.0:
                    raise ValueError("invalid daily usage row")
                p_row = db.execute("SELECT mu, updates FROM daily_pacing WHERE day=?", (day,)).fetchone()
                prev_mu, updates = (float(p_row[0]), int(p_row[1])) if p_row else (0.0, 0)
                if not math.isfinite(prev_mu) or not 0.0 <= prev_mu <= 1.0:
                    prev_mu = 0.0
                spend_fraction = (cost_usd / self.cost_cap) if self.cost_cap is not None else (calls / self.call_cap)
                # Projected Dual Mirror Descent update onto [0, 1] (arXiv:2011.10124).
                mu_next = max(0.0, min(1.0, prev_mu + step_size * (spend_fraction - day_fraction)))
                db.execute("INSERT OR REPLACE INTO daily_pacing(day, mu, updates) VALUES (?, ?, ?)",
                           (day, mu_next, updates + 1))
                esc_costs = [float(r[0]) for r in db.execute(
                    "SELECT cost_usd FROM daily_cost_samples WHERE day=? AND bucket='escalation'",
                    (day,),
                ).fetchall() if type(r[0]) in (int, float) and math.isfinite(r[0]) and r[0] >= 0.0]
        except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError):
            return {"active": False, "effective_threshold": float(base_threshold), "drop": 0.0,
                    "mu": 0.0, "tail_cost_guard": False, "tail_cost_q": None, "remaining_usd": None}

        floor = min(float(base_threshold), 0.5 if base_threshold > 0.5 else 0.01)
        eff = round(max(floor, float(base_threshold) - mu_next * max_drop), 6)
        drop = round(max(0.0, float(base_threshold) - eff), 6)
        tail_guard = False
        tail_q = None
        remaining_usd = None
        if self.cost_cap is not None:
            remaining_usd = max(0.0, self.cost_cap - cost_usd)
            if use_tail_guard and len(esc_costs) >= 3:
                q_pct = max(50, min(99, round(tail_quantile * 100)))
                tail_q = _nearest_rank(sorted(esc_costs), q_pct)
                tail_guard = remaining_usd < tail_q
        return {
            "active": True,
            "effective_threshold": eff,
            "drop": drop,
            "mu": round(mu_next, 6),
            "spend_fraction": round(spend_fraction, 6),
            "day_fraction": round(day_fraction, 6),
            "tail_cost_guard": tail_guard,
            "tail_cost_q": round(tail_q, 9) if tail_q is not None else None,
            "remaining_usd": round(remaining_usd, 9) if remaining_usd is not None else None,
        }

    def tail_guard_triggered(self) -> bool:
        """Read-only tail-cost guard check without mutating daily pacing state."""
        if (self.pacing is None or self.cost_cap is None
                or not bool(self.pacing.get("tail_cost_guard", True))):
            return False
        day = _utc_day(self.clock())
        tail_quantile = float(self.pacing.get("tail_quantile", 0.9))
        try:
            path = state_db_path(DAILY_USAGE_DB)
            if not path.is_file():
                return False
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.15)) as db:
                tables = {row[0] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                if "daily_usage" not in tables or "daily_cost_samples" not in tables:
                    return False
                row = db.execute("SELECT cost_usd FROM daily_usage WHERE day=?", (day,)).fetchone()
                cost_usd = float(row[0]) if row else 0.0
                if not math.isfinite(cost_usd) or cost_usd < 0.0:
                    return False
                esc_costs = [float(r[0]) for r in db.execute(
                    "SELECT cost_usd FROM daily_cost_samples WHERE day=? AND bucket='escalation'",
                    (day,),
                ).fetchall() if type(r[0]) in (int, float) and math.isfinite(r[0]) and r[0] >= 0.0]
        except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError):
            return False
        if len(esc_costs) < 3:
            return False
        q_pct = max(50, min(99, round(tail_quantile * 100)))
        tail_q = _nearest_rank(sorted(esc_costs), q_pct)
        return max(0.0, self.cost_cap - cost_usd) < tail_q

    def notice(self, require_model_attempt: bool) -> str:
        """Fixed wording with counts only: what the cap stopped and what this submission already sent."""
        info = self.blocked or {"reason": "state_unavailable"}
        if info["reason"] == "reached":
            parts = [f"{info['calls']} call{'' if info['calls'] == 1 else 's'}"]
            if self.prices:
                parts.append("est. $" + _usd(info["cost_usd"]))
                unknown = info["calls"] - info["priced"]
                if unknown > 0:
                    parts.append(f"{unknown} without a cost estimate")
            head = "Local daily cap reached (" + ", ".join(parts) + ") until 00:00 UTC"
        elif info["reason"] == "bucket_reached":
            b_calls = info["bucket_calls"]
            head = (f"Local daily cap reached ({info['bucket']} bucket: "
                    f"{b_calls} call{'' if b_calls == 1 else 's'}) until 00:00 UTC")
        else:
            head = "Local daily cap could not be checked (state unavailable)"
        if self.sent == 0:
            text = head + "; nothing was sent or billed for this submission."
            if require_model_attempt:
                text += " The cap overrides require_model_attempt."
            return text
        return (head + f"; {self.sent} call{' was' if self.sent == 1 else 's were'} attempted"
                " in this submission before the cap and nothing after it.")
