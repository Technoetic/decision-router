"""Online model selection as a multi-armed bandit (MetaLLM, arXiv:2407.10834).

An opt-in first decision can issue a single-use receipt. Only independently
checked feedback trains the router. The local SQLite ledger stores aggregate
rewards and pending receipt digests without prompts, answers or host IDs.

An optional `discount` below 1 applies geometric forgetting to each arm's
sufficient statistics (the pattern ParetoBandit uses for drifting model
quality), so old feedback fades instead of outweighing recent feedback forever.

Opt-in `reward_model: "relative_usd_latency"` (v0.17.0, pattern from Perplexity
Hydra Eq.(2)/(4)/(5)) shapes a receipt's binary reward by its USD cost and
critical-path latency relative to the mean of its request group, with a
nonzero-group gate. The group is identified only by a keyed digest of the
request boundary and question kind under a local random salt; no prompt text,
answer, host ID or tool name is stored. The default `"legacy"` keeps the v0.6.0
reward bit-for-bit unchanged.
"""

from contextlib import closing
import hashlib
import hmac
import json
import math
import os
import random
import re
import secrets
import sqlite3
import time

from .calibration import SettingError
from .host import state_db_path
from .providers import GEMINI, JEV, PPLX
from .shadow import FAILURE_KINDS

ARMS = (JEV, GEMINI)
ALL_ARMS = (JEV, GEMINI, PPLX)
_BANDIT_KEYS = ("enabled", "cost_weight", "prior_alpha", "prior_beta", "discount", "arms",
                "reward_model", "lambda_cost", "lambda_latency", "group_window_seconds", "min_group")
_ARMS_RANGE = f"a list of 2 to 3 distinct models from {JEV}, {GEMINI}, {PPLX}"
DEFAULT_PRIOR_ALPHA = 1.0
DEFAULT_PRIOR_BETA = 1.0
DEFAULT_COST_WEIGHT = 0.1
DEFAULT_DISCOUNT = 1.0
MIN_DISCOUNT = 0.5
MAX_PENDING = 4096
RECEIPT_TTL = 30 * 24 * 60 * 60
REWARD_MODELS = ("legacy", "relative_usd_latency", "barp_decoupled")
DEFAULT_LAMBDA_COST = 0.1
DEFAULT_LAMBDA_LATENCY = 0.1
DEFAULT_GROUP_WINDOW_SECONDS = 86400.0
MIN_GROUP_WINDOW_SECONDS = 60.0
MAX_GROUP_WINDOW_SECONDS = 86400.0
DEFAULT_MIN_GROUP = 2
MAX_MIN_GROUP = 16
SALT_FILE = "reward_salt"
_GROUP_HISTORY_SECONDS = 2 * 86400
_LEDGER_ERRORS = (sqlite3.Error, OSError, ValueError, TypeError, OverflowError)
_PENDING_EXTRA_COLUMNS = (
    ("penalty", "REAL"),
    ("group_digest", "TEXT"),
    ("reward_model", "TEXT"),
    ("lambda_cost", "REAL"),
    ("lambda_latency", "REAL"),
    ("min_group", "INTEGER"),
    ("group_window_seconds", "REAL"),
    ("completed", "INTEGER DEFAULT 0"),
    ("cost_usd", "REAL"),
    ("tool_cost_usd", "REAL"),
    ("latency_ms", "REAL"),
    ("stage_ms", "TEXT"),
)


def _valid_prob(value) -> bool:
    return type(value) in (int, float) and 0 <= value <= 1


def _valid_nonneg(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value


def load_config(settings: dict):
    """Validate optional bandit settings; returns None when disabled (the default)."""
    raw = settings.get("bandit")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise SettingError("bandit", "an object")
    if set(raw) - set(_BANDIT_KEYS):
        raise SettingError("bandit", "an object with only " + ", ".join(_BANDIT_KEYS))
    if type(raw.get("enabled", False)) is not bool:
        raise SettingError("bandit.enabled", "true or false")
    if not raw.get("enabled", False):
        return None
    cost_weight = raw.get("cost_weight", DEFAULT_COST_WEIGHT)
    if not _valid_prob(cost_weight):
        raise SettingError("bandit.cost_weight", "a number from 0 to 1")
    prior_alpha = raw.get("prior_alpha", DEFAULT_PRIOR_ALPHA)
    prior_beta = raw.get("prior_beta", DEFAULT_PRIOR_BETA)
    # Extremely large, finite shape parameters overflow the beta sampler's
    # intermediate products and can leave its rejection loop running forever.
    for name, prior in (("bandit.prior_alpha", prior_alpha), ("bandit.prior_beta", prior_beta)):
        if type(prior) not in (int, float) or not 0 < prior <= 1e100:
            raise SettingError(name, "a number above 0 and at most 1e100")
    discount = raw.get("discount", DEFAULT_DISCOUNT)
    if type(discount) not in (int, float) or not MIN_DISCOUNT <= discount <= 1:
        raise SettingError("bandit.discount", f"a number from {MIN_DISCOUNT} to 1")
    arms_raw = raw.get("arms")
    if arms_raw is None:
        arms = ARMS
    else:
        if (not isinstance(arms_raw, list) or not 2 <= len(arms_raw) <= 3
                or any(not isinstance(arm, str) or arm not in ALL_ARMS for arm in arms_raw)
                or len(set(arms_raw)) != len(arms_raw)):
            raise SettingError("bandit.arms", _ARMS_RANGE)
        arms = tuple(arms_raw)
    reward_model = raw.get("reward_model", "legacy")
    if not isinstance(reward_model, str) or reward_model not in REWARD_MODELS:
        raise SettingError("bandit.reward_model", '"legacy", "relative_usd_latency" or "barp_decoupled"')
    lambda_cost = raw.get("lambda_cost", DEFAULT_LAMBDA_COST)
    if not _valid_prob(lambda_cost):
        raise SettingError("bandit.lambda_cost", "a number from 0 to 1")
    lambda_latency = raw.get("lambda_latency", DEFAULT_LAMBDA_LATENCY)
    if not _valid_prob(lambda_latency):
        raise SettingError("bandit.lambda_latency", "a number from 0 to 1")
    window = raw.get("group_window_seconds", DEFAULT_GROUP_WINDOW_SECONDS)
    if (type(window) not in (int, float) or not math.isfinite(window)
            or not MIN_GROUP_WINDOW_SECONDS <= window <= MAX_GROUP_WINDOW_SECONDS):
        raise SettingError("bandit.group_window_seconds",
                           f"a number from {int(MIN_GROUP_WINDOW_SECONDS)} to {int(MAX_GROUP_WINDOW_SECONDS)}")
    min_group = raw.get("min_group", DEFAULT_MIN_GROUP)
    if type(min_group) is not int or not 2 <= min_group <= MAX_MIN_GROUP:
        raise SettingError("bandit.min_group", f"an integer from 2 to {MAX_MIN_GROUP}")
    return BanditConfig(cost_weight=float(cost_weight), prior_alpha=float(prior_alpha),
                        prior_beta=float(prior_beta), discount=float(discount), arms=arms,
                        reward_model=reward_model, lambda_cost=float(lambda_cost),
                        lambda_latency=float(lambda_latency),
                        group_window_seconds=float(window), min_group=min_group)


def _arm_cost_penalty(arm: str, arms: tuple[str, ...], weight: float) -> float:
    """Cost penalty for one arm relative to the configured bandit arm set.

    Default 2-arm `(JEV, GEMINI)` preserves exact legacy behavior (`GEMINI` pays
    `weight`, `JEV` pays 0). When `PPLX` is in `arms`, `PPLX` is the cheapest
    arm (0), `GEMINI` pays `weight`, and `JEV` pays `0.5 * weight` alongside
    `GEMINI` (or `weight` in a 2-arm `(PPLX, JEV)` set).
    """
    if PPLX not in arms:
        return weight if arm == GEMINI else 0.0
    if arm == PPLX:
        return 0.0
    if arm == GEMINI:
        return weight
    return 0.5 * weight if GEMINI in arms else weight


class BanditConfig:
    """Validated bandit settings; arms default to (JEV, GEMINI) and optionally include PPLX."""

    def __init__(self, *, cost_weight: float = DEFAULT_COST_WEIGHT,
                 prior_alpha: float = DEFAULT_PRIOR_ALPHA, prior_beta: float = DEFAULT_PRIOR_BETA,
                 discount: float = DEFAULT_DISCOUNT, arms: tuple[str, ...] = ARMS,
                 reward_model: str = "legacy", lambda_cost: float = DEFAULT_LAMBDA_COST,
                 lambda_latency: float = DEFAULT_LAMBDA_LATENCY,
                 group_window_seconds: float = DEFAULT_GROUP_WINDOW_SECONDS,
                 min_group: int = DEFAULT_MIN_GROUP):
        self.cost_weight = cost_weight
        self.prior_alpha = prior_alpha
        self.prior_beta = prior_beta
        # 1.0 keeps every applied reward at full weight (the v0.6.0 behaviour).
        self.discount = discount
        self.arms = tuple(arms)
        self.reward_model = reward_model
        self.lambda_cost = lambda_cost
        self.lambda_latency = lambda_latency
        self.group_window_seconds = group_window_seconds
        self.min_group = min_group

    @property
    def relative(self) -> bool:
        return self.reward_model == "relative_usd_latency"

    @property
    def decoupled(self) -> bool:
        """True when BaRP decoupled quality/cost tracking (arXiv:2510.07429) is active."""
        return self.reward_model == "barp_decoupled"


def bandit_reward(*, agreed: bool, escalated: bool, first_model: str, cost_weight: float) -> float:
    """Legacy v0.5 agreement metric for callers replaying earlier experiments."""
    base = 1.0 if (agreed or not escalated) else 0.0
    cost = cost_weight if first_model == GEMINI else 0.0
    return max(0.0, min(1.0, base - cost))


def critical_path_ms(stage_ms, *, lanes=None) -> float:
    """Latency along the critical path from per-stage measured milliseconds.

    `stage_ms` maps a stage name to milliseconds (or a stage entry with an
    `ms` key); entries without a finite non-negative number are ignored. With
    no `lanes`, every stage is serial and the total is their sum, which is how
    the current router calls every stage one after another. `lanes` names
    groups of stages that run in parallel: a group contributes its slowest
    stage and the groups are summed, so parallel work adds only its latest
    peer (Hydra Eq.(4)/(5)). Stages not named in any lane stay serial.
    """
    if not isinstance(stage_ms, dict):
        return 0.0
    values = {}
    for name, raw in stage_ms.items():
        val = raw.get("ms") if isinstance(raw, dict) else raw
        if _valid_nonneg(val):
            values[str(name)] = float(val)
    if not lanes:
        return round(math.fsum(values.values()), 3)
    total = 0.0
    used = set()
    for lane in lanes:
        names = [str(stage) for stage in lane if str(stage) in values]
        if not names:
            continue
        total += max(values[name] for name in names)
        used.update(names)
    total += math.fsum(value for name, value in values.items() if name not in used)
    return round(total, 3)


def relative_reward(*, base_reward: float, cost_usd: float | None, latency_ms: float | None,
                    mean_cost: float | None, mean_latency: float | None,
                    group_has_success: bool,
                    lambda_cost: float = DEFAULT_LAMBDA_COST,
                    lambda_latency: float = DEFAULT_LAMBDA_LATENCY) -> float:
    """Hydra Eq.(2)/(5) relative reward for one receipt.

    r_tilde = clamp01(r - gate * (lambda_cost * C / mean_g(C)
                                  + lambda_latency * L / mean_g(L)))

    `cost_usd` is the single USD scale (token cost plus tool cost, already
    summed in the router's `cost_usd`); `latency_ms` is the critical-path
    latency. `gate` is 1 only when another receipt in the group has reward
    above 0 (`group_has_success`), so an all-failed group is not penalised. A
    penalty term whose denominator is missing or zero contributes 0.
    """
    reward = max(0.0, min(1.0, float(base_reward)))
    if not group_has_success:
        return reward
    penalty = 0.0
    if cost_usd is not None and mean_cost is not None and mean_cost > 0:
        penalty += float(lambda_cost) * float(cost_usd) / float(mean_cost)
    if latency_ms is not None and mean_latency is not None and mean_latency > 0:
        penalty += float(lambda_latency) * float(latency_ms) / float(mean_latency)
    return max(0.0, min(1.0, reward - penalty))


def group_stats(rows, *, window_seconds: float = DEFAULT_GROUP_WINDOW_SECONDS,
                now: float | None = None) -> dict:
    """Summarise reward groups from receipt rows inside the time window.

    Each row is a mapping with `group_digest` and optionally `ts`, `cost_usd`,
    `latency_ms` and `reward`. Returns `{digest: {...}}` with `count`,
    `mean_cost`, `mean_latency`, `cost_complete`, `latency_complete` (every row
    in the group has a numeric value, so an incomplete cost never produces a
    made-up mean) and `nonzero` (at least one row has reward above 0).
    """
    current = time.time() if now is None else float(now)
    collect = {}
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        digest = row.get("group_digest")
        if not isinstance(digest, str) or not digest:
            continue
        ts = row.get("ts")
        if ts is not None and (type(ts) not in (int, float) or not math.isfinite(ts)
                               or ts < current - window_seconds):
            continue
        entry = collect.setdefault(digest, {"count": 0, "costs": [], "latencies": [], "nonzero": False})
        entry["count"] += 1
        cost = row.get("cost_usd")
        latency = row.get("latency_ms")
        entry["costs"].append(float(cost) if _valid_nonneg(cost) else None)
        entry["latencies"].append(float(latency) if _valid_nonneg(latency) else None)
        reward = row.get("reward")
        if type(reward) in (int, float) and math.isfinite(reward) and reward > 0:
            entry["nonzero"] = True
    result = {}
    for digest, entry in collect.items():
        costs, latencies = entry["costs"], entry["latencies"]
        cost_complete = bool(costs) and all(value is not None for value in costs)
        latency_complete = bool(latencies) and all(value is not None for value in latencies)
        result[digest] = {
            "count": entry["count"],
            "mean_cost": round(math.fsum(costs) / len(costs), 12) if cost_complete else None,
            "mean_latency": round(math.fsum(latencies) / len(latencies), 6) if latency_complete else None,
            "cost_complete": cost_complete,
            "latency_complete": latency_complete,
            "nonzero": entry["nonzero"],
        }
    return result


def _group_salt() -> bytes:
    """Read the local random salt, or create a private one under the state dir."""
    path = state_db_path(SALT_FILE)
    try:
        data = path.read_bytes().strip()
        if len(data) >= 32:
            return data
    except OSError:
        pass
    salt = secrets.token_hex(32).encode("ascii")
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(salt)
    except OSError:
        pass
    return salt


def group_digest(boundary: str, qid: str) -> str | None:
    """Keyed digest of a request group: prepared-state boundary and question kind only."""
    if not isinstance(boundary, str) or not isinstance(qid, str) or not boundary or not qid:
        return None
    try:
        salt = _group_salt()
    except (OSError, ValueError):
        return None
    return hmac.new(salt, (boundary + "\x00" + qid).encode("utf-8"), hashlib.sha256).hexdigest()[:32]


class Bandit:
    """Thompson sampling over Beta priors, persisted in a local SQLite ledger."""

    def __init__(self, config: BanditConfig | None = None):
        self.config = config or BanditConfig()
        self.last_feedback: dict | None = None

    @property
    def _forgetting(self) -> bool:
        return self.config.discount < 1.0

    def _open(self, *, timeout=0.15):
        db = sqlite3.connect(state_db_path("bandit.sqlite3"), timeout=timeout)
        try:
            # Preserve the v0.5 'bandit' table for rollback. Its agreement-based
            # rewards cannot be converted into independent correctness labels.
            db.execute(
                "CREATE TABLE IF NOT EXISTS arm_feedback ("
                "arm TEXT PRIMARY KEY, reward REAL NOT NULL, pulls INTEGER NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS pending_feedback ("
                "digest BLOB PRIMARY KEY, arm TEXT NOT NULL, cost_weight REAL NOT NULL,"
                "issued INTEGER NOT NULL, penalty REAL)"
            )
            cols = {row[1] for row in db.execute("PRAGMA table_info(pending_feedback)").fetchall()}
            for name, column_type in _PENDING_EXTRA_COLUMNS:
                if name not in cols:
                    db.execute(f"ALTER TABLE pending_feedback ADD COLUMN {name} {column_type}")
            if self.config.relative:
                # Tables for opt-in relative reward shaping only, so a legacy
                # state database keeps exactly its v0.16.0 table set.
                db.execute(
                    "CREATE TABLE IF NOT EXISTS reward_groups ("
                    "digest BLOB PRIMARY KEY, group_digest TEXT, arm TEXT NOT NULL, ts INTEGER NOT NULL,"
                    "cost_usd REAL, tool_cost_usd REAL, latency_ms REAL, stage_ms TEXT,"
                    "reward REAL, reward_shaping TEXT, shaping_reason TEXT)"
                )
                db.execute(
                    "CREATE TABLE IF NOT EXISTS excluded_feedback ("
                    "kind TEXT PRIMARY KEY, count INTEGER NOT NULL)"
                )
            if self._forgetting:
                # Kept beside arm_feedback, which stays the undiscounted record.
                db.execute(
                    "CREATE TABLE IF NOT EXISTS arm_discounted ("
                    "arm TEXT PRIMARY KEY, reward REAL NOT NULL, weight REAL NOT NULL)"
                )
            if self.config.decoupled:
                # BaRP decoupled sufficient statistics (arXiv:2510.07429): quality
                # posterior and cost/latency means stay separated so test-time
                # cost_preference can vary without discarding learned quality.
                db.execute(
                    "CREATE TABLE IF NOT EXISTS arm_decoupled ("
                    "arm TEXT PRIMARY KEY, q_reward REAL NOT NULL, q_weight REAL NOT NULL,"
                    " cost_sum REAL NOT NULL, cost_weight REAL NOT NULL,"
                    " lat_sum REAL NOT NULL, lat_weight REAL NOT NULL)"
                )
        except sqlite3.Error:
            db.close()
            raise
        return db

    def _load(self) -> dict[str, list[float]]:
        state = {arm: [self.config.prior_alpha, self.config.prior_beta, 0]
                 for arm in self.config.arms}
        try:
            with closing(self._open()) as db:
                for arm, reward, pulls in db.execute("SELECT arm, reward, pulls FROM arm_feedback"):
                    if arm in state and type(pulls) is int and 0 <= reward <= pulls:
                        state[arm] = [self.config.prior_alpha + reward,
                                      self.config.prior_beta + (pulls - reward), pulls]
                if self._forgetting:
                    # An arm without a discounted row yet keeps its full-weight
                    # history; the first applied reward seeds the row from it.
                    for arm, reward, weight in db.execute("SELECT arm, reward, weight FROM arm_discounted"):
                        if (arm in state and type(reward) is float and type(weight) is float
                                and math.isfinite(weight) and 0 <= reward <= weight):
                            state[arm] = [self.config.prior_alpha + reward,
                                          self.config.prior_beta + (weight - reward), state[arm][2]]
        except _LEDGER_ERRORS:
            pass
        return state

    def _load_decoupled(self) -> dict[str, dict[str, float]]:
        state = {
            arm: {
                "alpha": self.config.prior_alpha,
                "beta": self.config.prior_beta,
                "q_weight": 0.0,
                "mean_cost": None,
                "mean_latency": None,
            }
            for arm in self.config.arms
        }
        try:
            with closing(self._open()) as db:
                for arm, q_rew, q_w, c_sum, c_w, l_sum, l_w in db.execute(
                    "SELECT arm, q_reward, q_weight, cost_sum, cost_weight, lat_sum, lat_weight "
                    "FROM arm_decoupled"
                ):
                    if (arm in state and _valid_nonneg(q_rew) and _valid_nonneg(q_w)
                            and 0.0 <= q_rew <= q_w + 1e-12):
                        q_rew_clamped = min(float(q_rew), float(q_w))
                        state[arm]["alpha"] = self.config.prior_alpha + q_rew_clamped
                        state[arm]["beta"] = self.config.prior_beta + (float(q_w) - q_rew_clamped)
                        state[arm]["q_weight"] = float(q_w)
                        if _valid_nonneg(c_sum) and _valid_nonneg(c_w) and float(c_w) > 0.0:
                            state[arm]["mean_cost"] = float(c_sum) / float(c_w)
                        if _valid_nonneg(l_sum) and _valid_nonneg(l_w) and float(l_w) > 0.0:
                            state[arm]["mean_latency"] = float(l_sum) / float(l_w)
        except _LEDGER_ERRORS:
            pass
        return state

    def select(self, rng: random.Random | None = None, *,
               cost_preference: float | None = None,
               latency_preference: float | None = None) -> str:
        """Thompson-sample one arm; ties break toward the cheaper (first) arm.

        In `barp_decoupled` mode (arXiv:2510.07429), draws quality from the
        decoupled Beta posterior and subtracts live cost/latency preference
        weights over normalized arm means, allowing one policy to adapt to
        changing test-time budget preferences without retraining.
        """
        source = rng or random
        if self.config.decoupled:
            dec = self._load_decoupled()
            lam_c = (float(cost_preference) if cost_preference is not None and _valid_prob(cost_preference)
                     else self.config.lambda_cost)
            lam_l = (float(latency_preference) if latency_preference is not None and _valid_prob(latency_preference)
                     else self.config.lambda_latency)
            known_costs = [dec[a]["mean_cost"] for a in self.config.arms if dec[a]["mean_cost"] is not None]
            known_lats = [dec[a]["mean_latency"] for a in self.config.arms if dec[a]["mean_latency"] is not None]
            max_cost = max(known_costs) if known_costs and max(known_costs) > 0.0 else None
            max_lat = max(known_lats) if known_lats and max(known_lats) > 0.0 else None
            best_arm = self.config.arms[0]
            best_utility = -math.inf
            for arm in self.config.arms:
                entry = dec[arm]
                q_sample = source.betavariate(entry["alpha"], entry["beta"])
                if entry["mean_cost"] is not None:
                    c_pen = lam_c * (entry["mean_cost"] / max_cost) if max_cost is not None else 0.0
                else:
                    c_pen = lam_c * _arm_cost_penalty(arm, self.config.arms, 1.0)
                l_pen = (lam_l * (entry["mean_latency"] / max_lat)
                         if (max_lat is not None and entry["mean_latency"] is not None)
                         else 0.0)
                utility = q_sample - c_pen - l_pen
                if utility > best_utility:
                    best_utility = utility
                    best_arm = arm
            return best_arm
        state = self._load()
        best_arm = self.config.arms[0]
        best_sample = -1.0
        for arm in self.config.arms:
            alpha, beta, _ = state[arm]
            sample = source.betavariate(alpha, beta)
            if sample > best_sample:
                best_sample = sample
                best_arm = arm
        return best_arm

    @staticmethod
    def _increment(db, arm, reward):
        # Increment inside SQLite so stale snapshots cannot overwrite other turns.
        db.execute(
            "INSERT INTO arm_feedback(arm, reward, pulls) VALUES (?, ?, 1) "
            "ON CONFLICT(arm) DO UPDATE SET reward=reward+excluded.reward, pulls=pulls+1",
            (arm, reward),
        )

    def _apply(self, db, arm, reward):
        if self._forgetting:
            marks = ",".join("?" for _ in ALL_ARMS)
            db.execute(
                "INSERT OR IGNORE INTO arm_discounted(arm, reward, weight) "
                "SELECT arm, CAST(reward AS REAL), CAST(pulls AS REAL) FROM arm_feedback "
                f"WHERE arm IN ({marks}) AND typeof(pulls)='integer' AND reward>=0 AND reward<=pulls",
                ALL_ARMS,
            )
            # One applied reward is one time step: every arm's evidence fades.
            db.execute("UPDATE arm_discounted SET reward=reward*?, weight=weight*?",
                       (self.config.discount, self.config.discount))
            db.execute(
                "INSERT INTO arm_discounted(arm, reward, weight) VALUES (?, ?, 1.0) "
                "ON CONFLICT(arm) DO UPDATE SET reward=reward+excluded.reward, weight=weight+1.0",
                (arm, float(reward)),
            )
        elif db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='arm_discounted'").fetchone():
            # A reward applied with forgetting off is missing from the discounted
            # rows. Drop them so that turning forgetting on again reseeds from
            # arm_feedback instead of resuming from stale evidence.
            db.execute("DELETE FROM arm_discounted")
        self._increment(db, arm, reward)

    def record(self, arm: str, reward: float) -> bool:
        """Compatibility API for direct, caller-supplied numeric rewards."""
        if arm not in self.config.arms or not _valid_prob(reward):
            return False
        try:
            with closing(self._open(timeout=3)) as db, db:
                self._apply(db, arm, float(reward))
        except _LEDGER_ERRORS:
            return False
        return True

    def issue_receipt(self, arm: str, *, group_digest: str | None = None) -> str | None:
        """Issue after a fresh first-arm success. This does not count a pull."""
        if arm not in self.config.arms or not _valid_prob(self.config.cost_weight):
            return None
        if group_digest is not None and (not isinstance(group_digest, str)
                                         or not re.fullmatch(r"[0-9a-f]{32}", group_digest)):
            return None
        penalty = _arm_cost_penalty(arm, self.config.arms, self.config.cost_weight)
        try:
            receipt = secrets.token_hex(16)
            digest = hashlib.sha256(receipt.encode("ascii")).digest()
            with closing(self._open()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                now = int(time.time())
                db.execute("DELETE FROM pending_feedback WHERE issued <= ?", (now - RECEIPT_TTL,))
                if self.config.relative or self.config.decoupled:
                    db.execute(
                        "INSERT INTO pending_feedback(digest, arm, cost_weight, issued, penalty,"
                        " group_digest, reward_model, lambda_cost, lambda_latency, min_group,"
                        " group_window_seconds) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (digest, arm, self.config.cost_weight, now, penalty, group_digest,
                         self.config.reward_model, self.config.lambda_cost, self.config.lambda_latency,
                         self.config.min_group, self.config.group_window_seconds),
                    )
                else:
                    db.execute(
                        "INSERT INTO pending_feedback(digest, arm, cost_weight, issued, penalty)"
                        " VALUES (?, ?, ?, ?, ?)",
                        (digest, arm, self.config.cost_weight, now, penalty),
                    )
                db.execute(
                    "DELETE FROM pending_feedback WHERE rowid IN "
                    "(SELECT rowid FROM pending_feedback ORDER BY rowid DESC LIMIT -1 OFFSET ?)",
                    (MAX_PENDING,),
                )
        except _LEDGER_ERRORS:
            return None
        return receipt

    def complete_receipt(self, receipt: str, *, cost_usd: float | None = None,
                         tool_cost_usd: float | None = None, latency_ms: float | None = None,
                         stage_ms: dict | None = None) -> bool:
        """Record measured cost, latency and stage times on an issued receipt.

        Only a receipt issued with `reward_model: "relative_usd_latency"` stores
        numbers. Each numeric field is optional; a missing value stays NULL so
        reward shaping is skipped with a named reason instead of an estimate.
        """
        if not isinstance(receipt, str) or not re.fullmatch(r"[0-9a-f]{32}", receipt):
            return False
        for value in (cost_usd, tool_cost_usd, latency_ms):
            if value is not None and not _valid_nonneg(value):
                return False
        stage_json = None
        if isinstance(stage_ms, dict):
            cleaned = {}
            for name, value in stage_ms.items():
                if isinstance(value, dict):
                    value = value.get("ms")
                if _valid_nonneg(value):
                    cleaned[str(name)[:32]] = round(float(value), 2)
            stage_json = json.dumps(cleaned, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        digest = hashlib.sha256(receipt.encode("ascii")).digest()
        try:
            with closing(self._open(timeout=3)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT arm, group_digest, reward_model FROM pending_feedback"
                    " WHERE digest=? AND issued>?",
                    (digest, int(time.time()) - RECEIPT_TTL),
                ).fetchone()
                if row is None:
                    return False
                arm, group_key, reward_model = row
                if (reward_model or "legacy") not in ("relative_usd_latency", "barp_decoupled"):
                    return True
                db.execute(
                    "UPDATE pending_feedback SET cost_usd=?, tool_cost_usd=?, latency_ms=?,"
                    " stage_ms=?, completed=1 WHERE digest=?",
                    (None if cost_usd is None else float(cost_usd),
                     None if tool_cost_usd is None else float(tool_cost_usd),
                     None if latency_ms is None else float(latency_ms), stage_json, digest),
                )
                if (reward_model or "legacy") == "relative_usd_latency":
                    now = int(time.time())
                    db.execute("DELETE FROM reward_groups WHERE ts < ?", (now - _GROUP_HISTORY_SECONDS,))
                    db.execute(
                        "INSERT OR REPLACE INTO reward_groups(digest, group_digest, arm, ts, cost_usd,"
                        " tool_cost_usd, latency_ms, stage_ms, reward, reward_shaping, shaping_reason)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL)",
                        (digest, group_key, arm, now,
                         None if cost_usd is None else float(cost_usd),
                         None if tool_cost_usd is None else float(tool_cost_usd),
                         None if latency_ms is None else float(latency_ms), stage_json),
                    )
        except _LEDGER_ERRORS:
            return False
        return True

    def submit_feedback(self, receipt: str, *, correct: bool | None = None,
                        failure_kind: str = "none") -> bool:
        """Consume an unexpired receipt and apply its independent label atomically.

        `failure_kind="none"` is the original path and needs a boolean
        `correct`. `"infra"` and `"not_an_outcome"` consume the receipt without
        changing any arm's posterior (counted in `excluded_feedback`);
        `"policy"` applies reward 0 exactly like `correct=False`.
        """
        if failure_kind not in FAILURE_KINDS:
            return False
        if not isinstance(receipt, str) or not re.fullmatch(r"[0-9a-f]{32}", receipt):
            return False
        if failure_kind == "none":
            if type(correct) is not bool:
                return False
        elif failure_kind == "policy":
            if correct not in (None, False):
                return False
        elif correct is not None:
            return False
        digest = hashlib.sha256(receipt.encode("ascii")).digest()
        try:
            with closing(self._open(timeout=3)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT arm, cost_weight, penalty, group_digest, reward_model, lambda_cost,"
                    " lambda_latency, min_group, group_window_seconds, completed, cost_usd,"
                    " tool_cost_usd, latency_ms FROM pending_feedback WHERE digest=? AND issued>?",
                    (digest, int(time.time()) - RECEIPT_TTL),
                ).fetchone()
                if row is None:
                    return False
                (arm, weight, penalty, group_key, reward_model, lambda_cost, lambda_latency,
                 min_group, group_window, completed, cost_usd, tool_cost_usd, latency_ms) = row
                if arm not in ALL_ARMS or not _valid_prob(weight):
                    return False
                if penalty is not None:
                    if not _valid_prob(penalty):
                        return False
                    effective_penalty = float(penalty)
                else:
                    # Legacy pre-v0.16 receipt rows lack a locked penalty column.
                    effective_penalty = float(weight) if arm == GEMINI else 0.0
                db.execute("DELETE FROM pending_feedback WHERE digest=?", (digest,))
                if failure_kind in ("infra", "not_an_outcome"):
                    db.execute(
                        "CREATE TABLE IF NOT EXISTS excluded_feedback ("
                        "kind TEXT PRIMARY KEY, count INTEGER NOT NULL)"
                    )
                    db.execute(
                        "INSERT INTO excluded_feedback(kind, count) VALUES (?, 1) "
                        "ON CONFLICT(kind) DO UPDATE SET count=count+1",
                        (failure_kind,),
                    )
                    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table'"
                                  " AND name='reward_groups'").fetchone():
                        # Excluded failures leave the learning group entirely so
                        # they neither train an arm nor shift the group mean.
                        db.execute("DELETE FROM reward_groups WHERE digest=?", (digest,))
                    self.last_feedback = {"reward_shaping": "excluded", "shaping_reason": failure_kind}
                    return True
                if failure_kind == "policy" or not correct:
                    base_reward = 0.0
                else:
                    base_reward = max(0.0, min(1.0, 1.0 - effective_penalty))
                reward = base_reward
                shaping = "not_applied"
                reason = None
                if (reward_model or "legacy") == "relative_usd_latency":
                    lam_c = float(lambda_cost) if _valid_prob(lambda_cost) else DEFAULT_LAMBDA_COST
                    lam_l = float(lambda_latency) if _valid_prob(lambda_latency) else DEFAULT_LAMBDA_LATENCY
                    min_g = min_group if type(min_group) is int and 2 <= min_group <= MAX_MIN_GROUP else DEFAULT_MIN_GROUP
                    window = (float(group_window) if _valid_nonneg(group_window)
                              and MIN_GROUP_WINDOW_SECONDS <= group_window <= MAX_GROUP_WINDOW_SECONDS
                              else DEFAULT_GROUP_WINDOW_SECONDS)
                    if not isinstance(group_key, str) or not group_key:
                        reason = "singleton"
                    elif not completed:
                        reason = "cost_incomplete"
                    elif cost_usd is None or tool_cost_usd is None:
                        reason = "cost_incomplete"
                    elif latency_ms is None:
                        reason = "latency_missing"
                    else:
                        now = int(time.time())
                        # The current row's base outcome is part of the group gate.
                        db.execute("UPDATE reward_groups SET reward=? WHERE digest=?",
                                   (base_reward, digest))
                        rows = db.execute(
                            "SELECT group_digest, ts, cost_usd, latency_ms, reward FROM reward_groups"
                            " WHERE group_digest=? AND ts>?",
                            (group_key, now - int(window)),
                        ).fetchall()
                        stats = group_stats(
                            [{"group_digest": r[0], "ts": r[1], "cost_usd": r[2],
                              "latency_ms": r[3], "reward": r[4]} for r in rows],
                            window_seconds=window, now=now,
                        ).get(group_key)
                        if stats is None or stats["count"] < min_g:
                            reason = "singleton"
                        elif not stats["cost_complete"]:
                            reason = "cost_incomplete"
                        elif not stats["latency_complete"]:
                            reason = "latency_missing"
                        else:
                            reward = relative_reward(
                                base_reward=base_reward, cost_usd=cost_usd,
                                latency_ms=latency_ms, mean_cost=stats["mean_cost"],
                                mean_latency=stats["mean_latency"],
                                group_has_success=stats["nonzero"],
                                lambda_cost=lam_c, lambda_latency=lam_l)
                            shaping = "applied"
                    if shaping != "applied":
                        reward = base_reward
                    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table'"
                                  " AND name='reward_groups'").fetchone():
                        db.execute(
                            "UPDATE reward_groups SET reward=?, reward_shaping=?, shaping_reason=?"
                            " WHERE digest=?",
                            (reward, shaping, reason, digest),
                        )
                if (reward_model or "legacy") == "barp_decoupled":
                    # BaRP (arXiv:2510.07429): quality feedback stays unmixed (0/1)
                    # while observed cost/latency update their own discounted means.
                    q_obs = 0.0 if (failure_kind == "policy" or not correct) else 1.0
                    c_obs = float(cost_usd) if _valid_nonneg(cost_usd) else None
                    l_obs = float(latency_ms) if _valid_nonneg(latency_ms) else None
                    db.execute(
                        "CREATE TABLE IF NOT EXISTS arm_decoupled ("
                        "arm TEXT PRIMARY KEY, q_reward REAL NOT NULL, q_weight REAL NOT NULL,"
                        " cost_sum REAL NOT NULL, cost_weight REAL NOT NULL,"
                        " lat_sum REAL NOT NULL, lat_weight REAL NOT NULL)"
                    )
                    if self._forgetting:
                        d = self.config.discount
                        db.execute(
                            "UPDATE arm_decoupled SET q_reward=q_reward*?, q_weight=q_weight*?,"
                            " cost_sum=cost_sum*?, cost_weight=cost_weight*?,"
                            " lat_sum=lat_sum*?, lat_weight=lat_weight*?",
                            (d, d, d, d, d, d),
                        )
                    db.execute(
                        "INSERT INTO arm_decoupled(arm, q_reward, q_weight, cost_sum, cost_weight, lat_sum, lat_weight)"
                        " VALUES (?, ?, 1.0, ?, ?, ?, ?) "
                        "ON CONFLICT(arm) DO UPDATE SET "
                        "q_reward=q_reward+excluded.q_reward, q_weight=q_weight+1.0,"
                        "cost_sum=cost_sum+excluded.cost_sum, cost_weight=cost_weight+excluded.cost_weight,"
                        "lat_sum=lat_sum+excluded.lat_sum, lat_weight=lat_weight+excluded.lat_weight",
                        (arm, q_obs,
                         c_obs if c_obs is not None else 0.0, 1.0 if c_obs is not None else 0.0,
                         l_obs if l_obs is not None else 0.0, 1.0 if l_obs is not None else 0.0),
                    )
                    shaping = "decoupled"
                    reason = None
                    reward = q_obs
                self.last_feedback = {"reward": reward, "base_reward": base_reward,
                                      "reward_shaping": shaping, "shaping_reason": reason}
                self._apply(db, arm, reward)
        except _LEDGER_ERRORS:
            return False
        return True

    def excluded_counts(self) -> dict:
        """Counts of receipts consumed without training, by failure kind."""
        try:
            with closing(self._open()) as db:
                return {kind: count for kind, count in
                        db.execute("SELECT kind, count FROM excluded_feedback")}
        except _LEDGER_ERRORS:
            return {}

    def stats(self) -> dict:
        """Per-arm posterior means and counts of applied rewards.

        With forgetting on, `mean` reflects the discounted evidence and
        `effective_pulls` is its remaining weight; `pulls` stays the plain count.
        In `barp_decoupled` mode, also exposes decoupled quality mean, mean_cost
        and mean_latency per arm.
        """
        state = self._load()
        dec = self._load_decoupled() if self.config.decoupled else None
        result = {}
        for arm, (alpha, beta, pulls) in state.items():
            result[arm] = {"mean": round(alpha / (alpha + beta), 4), "pulls": pulls}
            if self._forgetting:
                weight = (alpha - self.config.prior_alpha) + (beta - self.config.prior_beta)
                result[arm]["effective_pulls"] = round(max(0.0, weight), 4)
            if dec is not None and arm in dec:
                d_entry = dec[arm]
                q_mean = d_entry["alpha"] / (d_entry["alpha"] + d_entry["beta"])
                result[arm]["quality_mean"] = round(q_mean, 4)
                result[arm]["mean_cost_usd"] = (
                    round(d_entry["mean_cost"], 8) if d_entry["mean_cost"] is not None else None
                )
                result[arm]["mean_latency_ms"] = (
                    round(d_entry["mean_latency"], 3) if d_entry["mean_latency"] is not None else None
                )
        return result


class OnlineConformalAbstainer:
    """Online conformal abstention under partial/bandit feedback (ExAUL, arXiv:2506.14067).

    Maintains a dynamic acceptance threshold tau in [0, 1] updated from
    accepted-item feedback. Policy-accepted items update empirical selective
    risk and move tau toward target `alpha`; optional below-threshold
    exploration probes (`explore_prob > 0`) are tracked separately so clean
    probes relax an overly conservative threshold without polluting policy
    selective risk or pushing tau upward on already-rejected items.
    """

    def __init__(self, *, alpha: float = 0.1, initial_threshold: float = 0.8,
                 step_size: float = 0.05, min_threshold: float = 0.0,
                 max_threshold: float = 1.0, ipw_clip: float = 10.0):
        if not _valid_prob(alpha) or not 0.0 < float(alpha) < 1.0:
            raise ValueError("alpha must be in (0, 1)")
        if not _valid_prob(initial_threshold):
            raise ValueError("initial_threshold must be in [0, 1]")
        if not _valid_prob(step_size) or float(step_size) <= 0.0:
            raise ValueError("step_size must be in (0, 1]")
        if not _valid_prob(min_threshold) or not _valid_prob(max_threshold) or min_threshold > max_threshold:
            raise ValueError("threshold bounds must satisfy 0 <= min_threshold <= max_threshold <= 1")
        if type(ipw_clip) not in (int, float) or not math.isfinite(ipw_clip) or float(ipw_clip) < 1.0:
            raise ValueError("ipw_clip must be >= 1")
        self.alpha = float(alpha)
        self.threshold = max(float(min_threshold), min(float(max_threshold), float(initial_threshold)))
        self.step_size = float(step_size)
        self.min_threshold = float(min_threshold)
        self.max_threshold = float(max_threshold)
        self.ipw_clip = float(ipw_clip)
        self.total = 0
        self.accepted = 0
        self.abstained = 0
        self.explored_probes = 0
        self.cumulative_error = 0.0

    def decide(self, score: float, *, explore_prob: float = 0.0,
               rng: random.Random | None = None) -> dict:
        """Decide whether to abstain or accept at the current threshold."""
        if not _valid_prob(score):
            raise ValueError("score must be in [0, 1]")
        if not _valid_prob(explore_prob) or float(explore_prob) >= 1.0:
            raise ValueError("explore_prob must be in [0, 1)")
        s = float(score)
        if s >= self.threshold:
            return {"abstain": False, "threshold": round(self.threshold, 6),
                    "propensity": 1.0, "explored": False}
        eps = float(explore_prob)
        if eps > 0.0 and (rng or random).random() < eps:
            return {"abstain": False, "threshold": round(self.threshold, 6),
                    "propensity": eps, "explored": True}
        return {"abstain": True, "threshold": round(self.threshold, 6),
                "propensity": 1.0 - eps, "explored": False}

    def update(self, *, accepted: bool, error: float | None = None,
               propensity: float = 1.0, explored: bool = False) -> dict:
        """Update the online threshold from partial/bandit feedback.

        - Policy-accepted items (`accepted=True, explored=False`) update
          selective risk directly and step `tau <- clip(tau + step * (e - alpha))`.
        - Explored below-threshold probes (`accepted=True, explored=True`) are
          tracked separately from policy `selective_risk`: when an explored probe
          reveals low error (`e < alpha`), `tau` relaxes downward so over-abstention
          can recover; when `e >= alpha`, abstaining at `tau` was already right so
          `tau` is not pushed upward above clean high-score items.
        """
        if type(accepted) is not bool:
            raise ValueError("accepted must be boolean")
        if type(explored) is not bool:
            raise ValueError("explored must be boolean")
        if type(propensity) not in (int, float) or not math.isfinite(propensity) or not 0.0 < float(propensity) <= 1.0:
            raise ValueError("propensity must be in (0, 1]")
        self.total += 1
        if not accepted:
            self.abstained += 1
            return self.summary()
        if error is None or not _valid_prob(error):
            raise ValueError("accepted items require finite error in [0, 1]")
        e = float(error)
        if explored:
            self.explored_probes += 1
            if e < self.alpha:
                # Below-threshold probe succeeded: gently relax over-conservative threshold.
                self.threshold = max(
                    self.min_threshold,
                    min(self.max_threshold, self.threshold + self.step_size * (e - self.alpha)),
                )
            return self.summary()
        self.accepted += 1
        self.cumulative_error += e
        w = min(self.ipw_clip, 1.0 / float(propensity))
        grad = w * (e - self.alpha)
        self.threshold = max(self.min_threshold, min(self.max_threshold, self.threshold + self.step_size * grad))
        return self.summary()

    def summary(self) -> dict:
        sel_risk = (self.cumulative_error / self.accepted) if self.accepted else None
        abst_rate = (self.abstained / self.total) if self.total else 0.0
        return {
            "threshold": round(self.threshold, 6),
            "alpha": self.alpha,
            "total": self.total,
            "accepted": self.accepted,
            "abstained": self.abstained,
            "explored_probes": self.explored_probes,
            "abstention_rate": round(abst_rate, 6),
            "selective_risk": round(sel_risk, 6) if sel_risk is not None else None,
        }
