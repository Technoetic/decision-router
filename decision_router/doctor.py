"""Offline pre-flight readiness check separating declared facts from measured local state.

Follows AstroQ's ``GET /ready`` / ``LayerInfo`` facts-vs-measured separation
(astroq.us/docs#get-ready) and BioQ's index-vs-source integrity check
(bioq.bio/llms-full.txt). Reads local environment, config, and SQLite/JSONL
state read-only, sends nothing, never prints ``BIZROUTER_API_KEY``, and is
never imported by the hook runtime path.
"""

import argparse
from contextlib import closing
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import time

from . import cache, calibration, catalog, certify, host, monitor, providers, router
from .calibration import SettingError
from .providers import DECISION_MODELS, EMBED, GEMINI, JEV, PPLX, RERANK, WIZ


SCHEMA = "avdr.doctor/1"
_MAX_CERT_BYTES = 4 * 1024 * 1024
_MAX_UNKNOWN_NAMES = 10
# Settings keys are words. A pasted token nearly always holds a digit or another character, so a
# name with anything outside this set is counted but not shown.
_SHOWN_NAME = re.compile(r"[A-Za-zㄱ-ㅎㅏ-ㅣ가-힣$_.-]{1,40}")


def _unknown_settings(settings: dict) -> dict:
    """Count the top-level keys the router never reads, and name the ones that are plain words.

    A key is text the user typed, so it can hold anything, even a token pasted in the wrong place.
    Values are never read here.
    """
    unknown = sorted(set(settings) - router.SETTINGS_KEYS)
    names = [key for key in unknown if _SHOWN_NAME.fullmatch(key)]
    return {"count": len(unknown), "names": names[:_MAX_UNKNOWN_NAMES]}


def _catalog_digests(records: dict, examples: dict) -> list[str]:
    digests = []
    for name, doc in records.items():
        ex = examples.get(name)
        if ex:
            parsed = json.loads(doc)
            digests.append(catalog._tdwa_key(parsed["name"], parsed["description"], ex))
        else:
            digests.append(catalog._key(doc))
    return digests


def _measure_vectors(digests: list[str]) -> dict:
    total = len(digests)
    if total == 0:
        return {"catalog_entries": 0, "cached": 0, "missing": 0, "db_present": False}
    state_dir = host._resolve_state_dir()
    db_path = state_dir / "vectors.sqlite3"
    if not state_dir.is_dir() or not db_path.is_file():
        return {"catalog_entries": total, "cached": 0, "missing": total, "db_present": False}
    cached = 0
    try:
        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=0.15)) as db:
            for digest in digests:
                row = db.execute("SELECT value FROM vectors WHERE digest=?", (digest,)).fetchone()
                if row and catalog._decode_vector(row[0], providers.DIMENSIONS) is not None:
                    cached += 1
    except (sqlite3.Error, OSError, ValueError, TypeError):
        return {"catalog_entries": total, "cached": 0, "missing": total, "db_present": True,
                "error": "unreadable_vector_cache"}
    return {"catalog_entries": total, "cached": cached, "missing": total - cached, "db_present": True}


def _reject_non_finite(token: str):
    raise ValueError("non-finite JSON constant")


def _finite_nonneg(value) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0.0:
        raise ValueError("invalid numeric state value")
    return float(value)


def _measure_daily_usage(now: float | None = None) -> dict:
    ts = time.time() if now is None else float(now)
    day = cache._utc_day(ts)
    state_dir = host._resolve_state_dir()
    db_path = state_dir / cache.DAILY_USAGE_DB
    base = {
        "day_utc": day,
        "db_present": False,
        "calls": 0,
        "priced": 0,
        "cost_usd": 0.0,
        "buckets": {},
        "pacing_mu": None,
    }
    if not state_dir.is_dir() or not db_path.is_file():
        return base
    base["db_present"] = True
    try:
        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=0.15)) as db:
            tables = {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "daily_usage" in tables:
                row = db.execute(
                    "SELECT calls, priced, cost_usd FROM daily_usage WHERE day=?", (day,)
                ).fetchone()
                if row:
                    if type(row[0]) is not int or row[0] < 0 or type(row[1]) is not int or row[1] < 0:
                        raise ValueError("invalid daily_usage counts")
                    base["calls"] = row[0]
                    base["priced"] = row[1]
                    base["cost_usd"] = round(_finite_nonneg(row[2]), 9)
            if "daily_usage_buckets" in tables:
                for bucket, b_calls, b_priced, b_cost in db.execute(
                    "SELECT bucket, calls, priced, cost_usd FROM daily_usage_buckets WHERE day=?",
                    (day,),
                ).fetchall():
                    if type(b_calls) is not int or b_calls < 0 or type(b_priced) is not int or b_priced < 0:
                        raise ValueError("invalid daily_usage_buckets counts")
                    base["buckets"][str(bucket)] = {
                        "calls": b_calls,
                        "priced": b_priced,
                        "cost_usd": round(_finite_nonneg(b_cost), 9),
                    }
            if "daily_pacing" in tables:
                p_row = db.execute("SELECT mu FROM daily_pacing WHERE day=?", (day,)).fetchone()
                if p_row is not None:
                    mu = _finite_nonneg(p_row[0])
                    if mu > 1.0:
                        raise ValueError("invalid pacing mu")
                    base["pacing_mu"] = round(mu, 6)
    except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError):
        base.update(calls=0, priced=0, cost_usd=0.0, buckets={}, pacing_mu=None,
                    error="unreadable_daily_usage")
    return base


def _measure_jsonl_count(filename: str) -> dict:
    state_dir = host._resolve_state_dir()
    path = state_dir / filename
    if not state_dir.is_dir() or not path.is_file():
        return {"present": False, "rows": 0}
    try:
        lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, ValueError):
        return {"present": True, "rows": 0, "error": "unreadable"}
    return {"present": True, "rows": len(lines)}


def _check_certificate(cert_path: Path, model: str | None) -> tuple[dict, dict]:
    try:
        with cert_path.open("rb") as fp:
            data = fp.read(_MAX_CERT_BYTES + 1)
        if len(data) > _MAX_CERT_BYTES:
            raise ValueError("certificate file is too large")
        doc = json.loads(data.decode("utf-8-sig"), parse_constant=_reject_non_finite)
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        return ({"name": "certificate", "status": "failed", "detail": "unreadable_certificate"},
                {"loaded": False})
    if isinstance(doc, dict) and isinstance(doc.get("certificate"), dict):
        doc = doc["certificate"]
    if not isinstance(doc, dict):
        return ({"name": "certificate", "status": "failed", "detail": "malformed_certificate"},
                {"loaded": False})
    raw_threshold = doc.get("threshold")
    if raw_threshold is not None:
        if (type(raw_threshold) not in (int, float) or not math.isfinite(raw_threshold)
                or not 0.0 < float(raw_threshold) <= 1.0):
            return ({"name": "certificate", "status": "failed", "detail": "malformed_certificate"},
                    {"loaded": False})
        threshold = float(raw_threshold)
    else:
        threshold = None
    spec_ok = doc.get("spec_sha256") == certify.spec_sha256()
    current_protocol = certify.protocol_for(model)
    differs = certify.protocol_differences(doc.get("protocol"), current_protocol)
    if not spec_ok:
        status, detail = "degraded", "spec_sha256_differs"
    elif differs:
        status, detail = "degraded", "protocol_differs:" + ",".join(differs)
    else:
        status, detail = "ok", "spec_and_protocol_match"
    info = {
        "loaded": True,
        "spec_matches": spec_ok,
        "protocol_matches": not differs,
        "protocol_differs": differs,
        "threshold": threshold,
    }
    return {"name": "certificate", "status": status, "detail": detail}, info


def run_doctor(*, certificate_path: Path | None = None, model: str | None = None,
               now: float | None = None) -> dict:
    """Run all offline readiness checks and return structured facts + measured state."""
    checks = []
    api_key_present = bool(os.environ.get("BIZROUTER_API_KEY"))
    checks.append({
        "name": "api_key",
        "status": "ok" if api_key_present else "failed",
        "detail": "present" if api_key_present else "missing_BIZROUTER_API_KEY",
    })

    config_valid = True
    config_error = None
    settings = {}
    unknown_keys = None
    records = {}
    examples = {}
    policy = router.Policy()
    try:
        settings = catalog.config()
        unknown_keys = _unknown_settings(settings)
        records, examples = catalog.entries_with_examples(settings)
        router._labels(settings)
        policy = router._policy(settings)
        catalog.entry_bodies(settings)
    except SettingError as err:
        config_valid = False
        config_error = f"invalid:{err.key}"
    except (ValueError, OSError, RecursionError, OverflowError):
        config_valid = False
        config_error = "invalid:configuration"

    if not config_valid:
        settings_status, settings_detail = "failed", config_error
    elif unknown_keys["count"]:
        settings_status = "degraded"
        settings_detail = f"unknown_keys={unknown_keys['count']}"
        if unknown_keys["names"]:
            settings_detail += ":" + ",".join(unknown_keys["names"])
    else:
        settings_status, settings_detail = "ok", "valid"
    checks.append({"name": "settings", "status": settings_status, "detail": settings_detail})

    digests = _catalog_digests(records, examples) if config_valid else []
    vec_info = _measure_vectors(digests)
    if not config_valid or vec_info["catalog_entries"] == 0:
        vec_status, vec_detail = "skipped", "no_catalog"
    elif vec_info.get("error"):
        vec_status, vec_detail = "degraded", vec_info["error"]
    elif vec_info["missing"] == 0:
        vec_status, vec_detail = "ok", "all_catalog_vectors_cached"
    else:
        vec_status = "degraded"
        vec_detail = f"missing_{vec_info['missing']}_of_{vec_info['catalog_entries']}_vectors"
    checks.append({"name": "vector_index", "status": vec_status, "detail": vec_detail})

    usage_info = _measure_daily_usage(now=now)
    cap_active = bool(
        policy.daily_call_cap is not None
        or policy.daily_cost_cap_usd is not None
        or policy.daily_bucket_caps
        or policy.budget_pacing is not None
    )
    if usage_info.get("error"):
        usage_status = "failed" if cap_active else "degraded"
        usage_detail = usage_info["error"]
    elif not cap_active:
        usage_status, usage_detail = "skipped", "caps_disabled"
    else:
        usage_status, usage_detail = "ok", f"calls={usage_info['calls']}"
    checks.append({"name": "daily_usage", "status": usage_status, "detail": usage_detail})

    telemetry_events = cache.read_telemetry_events() if host._resolve_state_dir().is_dir() else []
    drift = monitor.feature_drift_summary(telemetry_events)
    if not telemetry_events:
        tel_status, tel_detail = "skipped", "no_telemetry"
    elif drift.get("drift_warning"):
        tel_status, tel_detail = "degraded", f"feature_drift_max_tvd={drift['max_tvd']}"
    else:
        tel_status, tel_detail = "ok", f"rows={len(telemetry_events)}"
    checks.append({"name": "telemetry", "status": tel_status, "detail": tel_detail})

    profile_info = calibration.profile_staleness(
        policy.calibration, now=time.time() if now is None else now)
    if not profile_info["models"]:
        profile_status, profile_detail = "skipped", "no_calibration_profile"
    elif profile_info["any_stale"]:
        stale_models = sorted(name for name, row in profile_info["models"].items() if row["stale"])
        profile_status = "degraded"
        profile_detail = "stale_profile:" + ",".join(stale_models)
    elif any(row["age_days"] is None for row in profile_info["models"].values()):
        profile_status, profile_detail = "degraded", "profile_age_unknown"
    else:
        profile_status, profile_detail = "ok", "profiles_fresh"
    checks.append({"name": "calibration_profile", "status": profile_status,
                   "detail": profile_detail})

    shadow_info = _measure_jsonl_count("shadow.jsonl")
    cert_measured = None
    if certificate_path is not None:
        cert_check, cert_measured = _check_certificate(certificate_path, model)
        checks.append(cert_check)

    statuses = {c["status"] for c in checks}
    if "failed" in statuses:
        state = "failed"
    elif "degraded" in statuses:
        state = "degraded"
    else:
        state = "passed"

    facts = {
        "api_key_present": api_key_present,
        "config_valid": config_valid,
        "unknown_settings_keys": unknown_keys,
        "models": [JEV, WIZ, GEMINI, PPLX, EMBED, RERANK],
        "decision_model": policy.decision_model,
        "specialty_routing": policy.specialty_routing,
        "conflict_tiebreaker": policy.conflict_tiebreaker,
        "quality_dial": policy.calibration.quality_dial,
        "threshold": policy.calibration.threshold,
        "fusion": policy.fusion,
        "hubness_norm": policy.hubness_norm,
        "daily_call_cap": policy.daily_call_cap,
        "daily_cost_cap_usd": policy.daily_cost_cap_usd,
        "daily_bucket_caps": policy.daily_bucket_caps,
        "budget_pacing_enabled": policy.budget_pacing is not None,
        "shadow_enabled": policy.shadow is not None,
        "intervention_guard_enabled": policy.intervention_guard is not None,
        "profile_max_age_days": policy.calibration.profile_max_age_days,
        "telemetry_enabled": policy.telemetry,
        "protocol": certify.protocol_for(model) if config_valid else None,
    }
    measured = {
        "vector_index": vec_info,
        "daily_usage": usage_info,
        "telemetry_rows": len(telemetry_events),
        "feature_drift_warning": bool(drift.get("drift_warning")),
        "shadow": shadow_info,
        "calibration_profile": profile_info,
    }
    if cert_measured is not None:
        measured["certificate"] = cert_measured

    return {
        "schema": SCHEMA,
        "ready": state != "failed",
        "state": state,
        "checks": checks,
        "facts": facts,
        "measured": measured,
        "note": ("Offline readiness check only; nothing was sent. 'facts' reflects declared "
                 "configuration and protocol digests; 'measured' reflects local state files."),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--certificate", metavar="CERT.json",
                        help="Optional certificate file to verify against current spec and protocol.")
    parser.add_argument("--model", choices=DECISION_MODELS,
                        help="Optional model name for protocol digest comparison.")
    args = parser.parse_args(argv)
    cert_path = Path(args.certificate) if args.certificate else None
    report = run_doctor(certificate_path=cert_path, model=args.model)
    print(json.dumps(report, ensure_ascii=True, allow_nan=False, indent=2))
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
