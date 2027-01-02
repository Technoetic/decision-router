"""Offline pre-flight readiness check separating declared facts from measured local state.

Follows AstroQ's ``GET /ready`` / ``LayerInfo`` facts-vs-measured separation
(astroq.us/docs#get-ready) and BioQ's index-vs-source integrity check
(bioq.bio/llms-full.txt). Reads local environment, config, and SQLite/JSONL
state read-only, sends nothing, never prints ``BIZROUTER_API_KEY``, and is
never imported by the hook runtime path. Only ``--save-tool-pins`` writes: it keeps
a digest of every tool in the catalog, and later runs report a tool that changed.
"""

import argparse
from contextlib import closing
import dataclasses
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import time

from . import cache, calibration, catalog, certify, host, monitor, notices, providers, router
from .calibration import SettingError
from .providers import DECISION_MODELS, EMBED, GEMINI, JEV, PPLX, RERANK, WIZ


SCHEMA = "avdr.doctor/1"
_MAX_CERT_BYTES = 4 * 1024 * 1024
_MAX_UNKNOWN_NAMES = 10
# Settings keys are words. A pasted token nearly always holds a digit or another character, so a
# name with anything outside this set is counted but not shown.
_SHOWN_NAME = re.compile(r"[A-Za-zㄱ-ㅎㅏ-ㅣ가-힣$_.-]{1,40}")
# The blocks under `calibration` that are keyed by model name, with the field that holds each one.
_MODEL_BLOCKS = {"escalation_thresholds": "escalation_thresholds", "models": "profiles",
                 "profile_meta": "profile_meta", "venn_abers": "venn_abers",
                 "failure_dependence": "failure_dependence"}


def _unknown_settings(settings: dict) -> dict:
    """Count the top-level keys the router never reads, and name the ones that are plain words.

    A key is text the user typed, so it can hold anything, even a token pasted in the wrong place.
    Values are never read here.
    """
    unknown = sorted(set(settings) - router.SETTINGS_KEYS)
    names = [key for key in unknown if _SHOWN_NAME.fullmatch(key)]
    return {"count": len(unknown), "names": names[:_MAX_UNKNOWN_NAMES]}


def _unknown_keys_text(unknown: dict) -> str:
    return f"unknown_keys={unknown['count']}" + (":" + ",".join(unknown["names"]) if unknown["names"] else "")


def _unknown_models(cal: calibration.CalibrationConfig) -> dict:
    """Count the entries under `calibration` for a name that is no decision model, and name their blocks.

    The router looks these blocks up by model name, so such an entry never applies. The name itself is
    not shown: real model names hold digits and slashes, so a pasted token cannot be told from one.
    """
    counts = {}
    known = set(DECISION_MODELS)
    for block, field in _MODEL_BLOCKS.items():
        mapping = getattr(cal, field)
        bad = len(set(mapping) - known)
        if block == "failure_dependence":
            for inner in mapping.values():
                if isinstance(inner, dict):
                    bad += len(set(inner) - known)
        counts[block] = bad
    return {"count": sum(counts.values()), "blocks": sorted(block for block, count in counts.items() if count)}


def _known_profiles(cal: calibration.CalibrationConfig) -> calibration.CalibrationConfig:
    """The same settings without the profiles of unknown models, whose names must not reach the report."""
    return dataclasses.replace(cal, **{
        field: {name: value for name, value in getattr(cal, field).items() if name in DECISION_MODELS}
        for field in ("profiles", "profile_meta")})


def _broken_text(written: dict, policy: router.Policy) -> list[str]:
    """Name the settings keys whose text cannot be written as UTF-8, such as an emoji cut in half.

    The router reads such a half as U+FFFD. The text it sends and shows is then not the text that was
    meant, so this looks at the settings as they are written in the file. Text that takes part in no
    request, answer or key does not count.
    """
    used = {"catalog": [*catalog.entries_with_examples(written)], "labels": router._labels(written)}
    if policy.content_key_order:  # a body stays on this machine, and only the content keys hash it
        used["catalog"].append(catalog.entry_bodies(written))
    if policy.catalog_digest:
        used["catalog"].append([[entry.get(key) for key in catalog.SCHEMA_KEYS]
                                for entry in written.get("catalog", [])])
    broken = []
    for key, value in used.items():
        try:
            json.dumps(value, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError:
            broken.append(key)
    return broken


def _config_file() -> str:
    """Say whether a settings file was read. Without one the hook uses its defaults and says nothing.

    "none" is the normal state of a new installation. "not_read" means that a file was asked for with
    an environment variable, or that something is in its place in the home folder, but no file was read.
    """
    path = catalog._resolve_config_path()
    if path is not None and path.is_file():
        return "read"
    if path is None or catalog._config_env_var() or catalog._path_exists_lstat(path):
        return "not_read"
    return "none"


def _catalog_digests(records: dict, examples: dict) -> list[str]:
    """The vector cache key of every entry."""
    digests = []
    for name, doc in records.items():
        ex = examples.get(name)
        if ex:
            parsed = json.loads(doc)
            digests.append(catalog._tdwa_key(parsed["name"], parsed["description"], ex))
        else:
            digests.append(catalog._key(doc))
    return digests


def _measure_vectors(digests: list) -> dict:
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


def _records_usable() -> bool:
    """Whether the hook can use the record folder. A folder that is not there yet is made by the hook."""
    try:
        if host._lstat_or_none(host._resolve_state_dir()) is None:
            return True
        path = host.state_db_path("submissions.sqlite3")
        if path.is_file():
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.5)) as db:
                db.execute("SELECT name FROM sqlite_master").fetchall()
        return True
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        return False


def _expected_notices(*, has_key, error, rejected, skipped, policy, usage) -> list[dict]:
    """The notices the hook would show for marked text now, as far as they can be known without sending.

    Each text says in one line what to do about it.
    """
    found = []
    if error is not None:
        found.append(router.settings_notice(error, True))
    found += [router.settings_notice(item, False) for item in rejected]
    if skipped:
        found.append(router.skipped_notice(skipped))
    if error is None and not policy.allow_selected_text:
        found.append(("sending_off", {"path": catalog.settings_place()}))
    if not has_key:
        found.append(("missing_key", {}))
    if not _records_usable():
        found.append(("state_folder", {"path": host.state_folder()}))
    if not usage.get("error"):
        for key, reached in (
                ("daily_call_cap", policy.daily_call_cap is not None and usage["calls"] >= policy.daily_call_cap),
                ("daily_cost_cap_usd", policy.daily_cost_cap_usd is not None
                 and usage["cost_usd"] >= policy.daily_cost_cap_usd),
                ("daily_bucket_caps", any(cap is not None and usage["buckets"].get(name, {}).get("calls", 0) >= cap
                                          for name, cap in (policy.daily_bucket_caps or {}).items()))):
            if reached:
                found.append(("daily_cap", {"key": key}))
    return [{"kind": kind, "text": notices.text(kind, "", **values)} for kind, values in found]


def save_tool_pins() -> int | None:
    """Keep a digest of every tool in the catalog as it is now. None when the settings or the folder are not usable."""
    try:
        settings, _ = catalog.without_bad_entries(catalog.config())  # as run_doctor compares them
        catalog.entries_with_examples(settings)
        pins = catalog.catalog_pin_map(catalog.raw_entries(settings))
        return len(pins) if catalog.save_tool_pins(pins) else None
    except (ValueError, OSError, RuntimeError, RecursionError, OverflowError):
        return None


def run_doctor(*, certificate_path: Path | None = None, model: str | None = None,
               now: float | None = None) -> dict:
    """Run all offline readiness checks and return structured facts + measured state."""
    checks = []
    api_key_present = bool((os.environ.get("BIZROUTER_API_KEY") or "").strip())
    checks.append({
        "name": "api_key",
        "status": "ok" if api_key_present else "failed",
        "detail": "present" if api_key_present else "missing_BIZROUTER_API_KEY",
    })

    config_error = None
    raised = None
    rejected = []
    stopped = False
    settings = None
    config_file = None
    unknown_keys = None
    unknown_models = None
    broken_text = None
    skipped = ()
    records = {}
    examples = {}
    policy = router.Policy()
    hook_policy = None  # with wrong settings left out, as the hook does it
    try:
        settings = catalog.config()
        config_file = _config_file()
        unknown_keys = _unknown_settings(settings)
        settings, skipped = catalog.without_bad_entries(settings)
        records, examples = catalog.entries_with_examples(settings)
        router._labels(settings)
        policy = router._policy(settings)
        catalog.entry_bodies(settings)
        unknown_models = _unknown_models(policy.calibration)
        broken_text = _broken_text(catalog.without_bad_entries(catalog.config(as_written=True))[0], policy)
        if policy.catalog_digest:
            catalog.catalog_digest(settings)  # the hook does this while it loads the settings, so an error counts
    except (ValueError, OSError, RecursionError, OverflowError) as err:
        policy, err, stopped = router.after_settings_error(settings, err)
        raised = err
        try:  # the hook leaves out a wrong setting when it can go on without it
            usable, rejected = router._usable_settings(settings or {})
            if settings is not None and not stopped:
                raised, hook_policy = None, router._policy(usable)
        except (ValueError, OSError, RecursionError, OverflowError) as error:
            raised = error if settings is not None else raised
        config_error = f"invalid:{err.key}" if isinstance(err, SettingError) else "invalid:configuration"
        if isinstance(err, SettingError) and err.allowed == router.LIMIT_NAME_RANGE:
            config_error += ";" + _unknown_keys_text(unknown_keys)  # the misspelled name is one of these
    except RuntimeError:
        # The path starts with "~" and leads to no home folder. Every request fails in the hook then.
        config_error = "invalid:" + (catalog._config_env_var() or "configuration")
        raised = SettingError(catalog._config_env_var() or "configuration", "an absolute path")
        policy, stopped = router.Policy(), True
    config_valid = config_error is None  # when it is not, policy holds the limits that the hook still applies

    problems = []
    if config_valid:
        if config_file == "not_read":
            problems.append("file_not_read:" + (catalog._config_env_var() or "home"))
        if unknown_keys["count"]:
            problems.append(_unknown_keys_text(unknown_keys))
        if unknown_models["count"]:
            problems.append(f"unknown_models={unknown_models['count']}:"
                            + ",".join("calibration." + block for block in unknown_models["blocks"]))
        if skipped:
            problems.append(f"skipped_catalog_entries={len(skipped)}:{catalog.skipped_text(skipped)}")
        if policy.tool_need_check and not policy.allow_selected_text:
            problems.append("no_effect=tool_need_check:needs_allow_selected_text")
        if broken_text:
            problems.append("broken_text=" + ",".join(broken_text))
    if not config_valid:
        settings_status, settings_detail = "failed", config_error
    elif problems:
        settings_status, settings_detail = "degraded", ";".join(problems)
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
    if stopped:
        usage_status, usage_detail = "failed", "nothing_is_sent:daily_limit_not_applied"
    elif usage_info.get("error"):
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
        _known_profiles(policy.calibration), now=time.time() if now is None else now)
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

    expected = _expected_notices(
        has_key=api_key_present, error=raised, rejected=rejected, skipped=skipped,
        policy=hook_policy or policy, usage=usage_info)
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
        "config_file": config_file,
        "unknown_settings_keys": unknown_keys,
        "unknown_calibration_models": unknown_models,
        "broken_text": broken_text,
        "skipped_catalog_entries": [{"position": position, "part": part} for position, part in skipped],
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
        "boundaries_enabled": policy.boundaries is not None,
        "boundaries_unreadable": bool(policy.boundaries and policy.boundaries.unreadable),
        "remindability_enabled": policy.remindability is not None,
        "profile_max_age_days": policy.calibration.profile_max_age_days,
        "telemetry_enabled": policy.telemetry,
        "tool_need_check": policy.tool_need_check,
        "protocol": certify.protocol_for(model) if config_valid else None,
    }
    # Structured checked[] audit (AstroQ /object/anomalies + /freshness pattern):
    # explicitly separates "checked_ok" from "not_checked_insufficient_data",
    # "circuit_tripped", "unreadable", "drift_detected", and "pin_drift".
    # Strictly read-only: never creates circuit.sqlite3 if absent.
    state_dir = host._resolve_state_dir()
    state_dir_exists = state_dir.is_dir()
    tripped_circuits = []
    circuit_status = "not_checked_no_state_dir"
    if state_dir_exists:
        circuit_db = state_dir / "circuit.sqlite3"
        if not circuit_db.is_file():
            circuit_status = "checked_ok"
        else:
            check_now = time.time() if now is None else float(now)
            try:
                with closing(sqlite3.connect(circuit_db.as_uri() + "?mode=ro", uri=True, timeout=0.15)) as db:
                    for cname in ("bizrouter", JEV, WIZ, GEMINI, PPLX):
                        row = db.execute("SELECT open_until FROM circuit WHERE name=?", (cname,)).fetchone()
                        if row and type(row[0]) in (int, float) and math.isfinite(row[0]) and float(row[0]) > check_now:
                            tripped_circuits.append(cname)
                circuit_status = "circuit_tripped" if tripped_circuits else "checked_ok"
            except (sqlite3.Error, OSError, ValueError, TypeError):
                circuit_status = "unreadable"
    stored_pins = catalog.load_tool_pins() if state_dir_exists else None
    raw_catalog = None
    if config_valid and isinstance(settings, dict):
        raw_catalog = catalog.raw_entries(settings)
    pin_diff = None
    if stored_pins is not None and isinstance(raw_catalog, list):
        pin_diff = catalog.diff_catalog_pins(catalog.catalog_pin_map(raw_catalog), stored_pins)
    diagnostics_checked = [
        {
            "check": "feature_drift",
            "status": (
                "not_checked_insufficient_data" if len(telemetry_events) < monitor.MIN_DRIFT_ROWS
                else "drift_detected" if drift.get("drift_warning")
                else "checked_ok"
            ),
            "detail": (
                f"rows={len(telemetry_events)}<{monitor.MIN_DRIFT_ROWS}"
                if len(telemetry_events) < monitor.MIN_DRIFT_ROWS
                else f"max_tvd={drift.get('max_tvd')}"
            ),
        },
        {
            "check": "circuits_tripped",
            "status": circuit_status,
            "tripped": tripped_circuits,
        },
        {
            "check": "tool_pins",
            "status": (
                "not_checked_no_pin_snapshot" if pin_diff is None
                else "pin_drift" if pin_diff["rug_pull_detected"]
                else "checked_ok"
            ),
            "mutated_count": len(pin_diff["mutated"]) if pin_diff is not None else 0,
        },
    ]

    measured = {
        "vector_index": vec_info,
        "daily_usage": usage_info,
        "telemetry_rows": len(telemetry_events),
        "feature_drift_warning": bool(drift.get("drift_warning")),
        "shadow": shadow_info,
        "calibration_profile": profile_info,
        "diagnostics_checked": diagnostics_checked,
    }
    if cert_measured is not None:
        measured["certificate"] = cert_measured

    return {
        "schema": SCHEMA,
        "ready": state != "failed",
        "state": state,
        "checks": checks,
        "notices": expected,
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
    parser.add_argument("--save-tool-pins", action="store_true",
                        help="Keep a digest of every tool in the catalog as it is now, then stop. Later runs report "
                             "a tool whose text or schema changed.")
    args = parser.parse_args(argv)
    if args.save_tool_pins:
        saved = save_tool_pins()
        print(json.dumps({"schema": "avdr.tool-pins/1", "saved": saved}))
        return 1 if saved is None else 0
    cert_path = Path(args.certificate) if args.certificate else None
    report = run_doctor(certificate_path=cert_path, model=args.model)
    print(json.dumps(report, ensure_ascii=True, allow_nan=False, indent=2))
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
