"""Translate native prompt hook events and reserve each submission before routing."""

from contextlib import closing
import hashlib
import hmac
import json
import os
from pathlib import Path
import sqlite3
import stat
import time

from . import notices


RETENTION_SECONDS = 30 * 24 * 60 * 60
RECORDS = "submissions.sqlite3"


def _lstat_or_none(path):
    try:
        return path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None


def _is_link_or_reparse(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _is_real_dir(info):
    return stat.S_ISDIR(info.st_mode) and not _is_link_or_reparse(info)


def _resolve_state_dir():
    env_dir = (
        os.environ.get("DR_STATE_DIR")
        or os.environ.get("AVDR_STATE_DIR")
        or os.environ.get("AVPR_STATE_DIR")
    )
    if env_dir:
        return Path(env_dir)
    primary = Path.home() / ".decision-router" / "state"
    parent_info = _lstat_or_none(primary.parent)
    if parent_info is not None and not _is_real_dir(parent_info):
        return primary
    if _lstat_or_none(primary) is not None:
        return primary
    legacy_names = (".agentic-vault-decision-router", ".agentic-vault-prompt-router")
    for idx, legacy_name in enumerate(legacy_names):
        legacy = Path.home() / legacy_name / "state"
        legacy_parent = _lstat_or_none(legacy.parent)
        if legacy_parent is not None and not _is_real_dir(legacy_parent):
            if _is_link_or_reparse(legacy_parent) or idx < len(legacy_names) - 1:
                return legacy
            continue
        if _lstat_or_none(legacy) is not None:
            return legacy
    return primary


def state_db_path(name):
    """Return a database path under the user's private state directory."""
    root = _resolve_state_dir()
    if not root.is_absolute() or ".." in root.parts or Path(name).name != name:
        raise ValueError("invalid state path")
    for part in (*reversed(root.parents), root):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        # macOS exposes /var and /tmp through root-owned system symlinks.
        if (os.name == "posix" and part in (Path("/tmp"), Path("/var"))
                and info.st_uid == 0 and stat.S_ISLNK(info.st_mode)):
            continue
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise OSError("unsafe state directory")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = root.lstat()
    if os.name == "posix" and (directory.st_uid != os.getuid() or directory.st_mode & 0o077):
        raise OSError("state directory must be private")
    path = root / name
    # SQLite may also open sibling journal files. A pre-existing link at any
    # of those names must never turn a cache/state write into an unrelated write.
    for suffix in ("", "-journal", "-wal", "-shm"):
        try:
            info = Path(str(path) + suffix).lstat()
        except FileNotFoundError:
            continue
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or getattr(info, "st_file_attributes", 0) & 0x400):
            raise OSError("unsafe state file")
    return path


def _digest(*values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=True).encode("ascii")).digest()


class _NoIdentity(ValueError):
    """The host did not say which submission this is. The record folder is not to blame."""


def _identity(value):
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise _NoIdentity("missing host identity")
    return value


def _session_key(host, payload):
    """Opaque key of the host session, or "" when the host did not name one."""
    try:
        return _digest(host, _identity(payload.get("conversationId" if host == "agy" else "session_id"))).hex()
    except ValueError:
        return ""


def _claim(db, key, now, table="submissions"):
    db.execute(f"CREATE TABLE IF NOT EXISTS {table} (id BLOB PRIMARY KEY, touched INTEGER)")
    db.execute(f"CREATE INDEX IF NOT EXISTS {table[:-1]}_age ON {table}(touched)")
    db.execute(f"DELETE FROM {table} WHERE touched < ?", (now - RETENTION_SECONDS,))
    return db.execute(f"INSERT OR IGNORE INTO {table} VALUES (?, ?)", (key, now)).rowcount == 1


def _agy_receipt(db, conversation, steps, payload):
    # Compaction can reuse a step count. Keep a local keyed fingerprint of the
    # exact event, never its text. The writer transaction serializes key creation.
    db.execute("CREATE TABLE IF NOT EXISTS agy_key (id INTEGER PRIMARY KEY, value BLOB NOT NULL)")
    db.execute("INSERT OR IGNORE INTO agy_key VALUES (1, randomblob(32))")
    key, = db.execute("SELECT value FROM agy_key WHERE id=1").fetchone()
    return hmac.digest(key, _digest("agy", conversation, steps, payload["lastUserInput"]), "sha256")


def _agy_reserve(db, payload, now):
    conversation = _identity(payload.get("conversationId"))
    session = _digest("agy", conversation)
    db.execute("CREATE TABLE IF NOT EXISTS agy (session BLOB PRIMARY KEY, active INTEGER,"
               " last_steps INTEGER, touched INTEGER)")
    db.execute("DELETE FROM agy WHERE touched < ?", (now - RETENTION_SECONDS,))
    if payload["hookEventName"] == "Stop":
        if payload.get("fullyIdle") is True:
            db.execute("UPDATE agy SET active=0, touched=? WHERE session=?", (now, session))
        return False
    steps = payload.get("initialNumSteps")
    invocation = payload.get("invocationNum")
    if any(type(n) is not int or not 0 <= n < 2**63 for n in (steps, invocation)):
        raise _NoIdentity("missing invocation counters")
    if invocation > 0:
        db.execute("UPDATE agy SET last_steps=max(last_steps, ?), touched=? WHERE session=? AND active=1",
                   (steps, now, session))
        return False
    # A stable bridge ID survives both a missed Stop and step compaction.
    identity = payload.get("submissionId")
    if isinstance(identity, str) and 0 < len(identity) <= 1024:
        key = _digest("agy-submission", conversation, identity)
    else:
        row = db.execute("SELECT active, last_steps FROM agy WHERE session=?", (session,)).fetchone()
        if row and row[0] and steps <= row[1]:
            return False
        key = _agy_receipt(db, conversation, steps, payload)
    if not _claim(db, key, now):
        return False
    db.execute("INSERT OR REPLACE INTO agy(session,active,last_steps,touched) VALUES (?,1,?,?)",
               (session, steps, now))
    return True


def _open_records():
    return closing(sqlite3.connect(state_db_path(RECORDS), timeout=1.5))


def _first_time(session, kind, values):
    """Whether this session has not seen this notice. Without a session or usable records it is shown again."""
    if not session:
        return True
    try:
        with _open_records() as db, db:
            db.execute("BEGIN IMMEDIATE")
            return _claim(db, _digest("notice", session, kind, values.get("key", "")), int(time.time()), "notices")
    except (OSError, ValueError, sqlite3.Error, RuntimeError):
        return True


def _reserve(host, payload):
    now = int(time.time())
    with _open_records() as db, db:
        db.execute("BEGIN IMMEDIATE")
        if host == "agy":
            return _agy_reserve(db, payload, now)
        submit_field = "prompt_id" if host == "claude" else "turn_id"
        key = _digest(host, _identity(payload.get("session_id")), _identity(payload.get(submit_field)))
        return _claim(db, key, now)


def output(host, advice="", notice=""):
    """The host's answer: `advice` is for the model, `notice` for the person. Nothing at all gives {}."""
    if host == "agy":
        if notice:
            # errorMessage marks the CLI turn failed even without terminating
            # execution. Relay via the host to preserve successful headless exits.
            advice = ("Briefly tell the user about this decision router notice in their language "
                      "and continue their original request. " + " ".join(filter(None, (notice, advice))))
        return {"injectSteps": [{"systemMessage": {"systemMessage": advice}}]} if advice else {}
    result = {}
    if advice:
        result["hookSpecificOutput"] = {"hookEventName": "UserPromptSubmit", "additionalContext": advice}
    if notice:
        result["systemMessage"] = notice
    return result


def _notice_text(host, session, prompt, found):
    """The notices to show now. `found` holds (kind, values); each kind is shown once per session."""
    shown = []
    for kind, values in found:
        if kind == "asked":
            if host != "agy":
                shown.append(notices.text(kind, prompt, **values))
        elif _first_time(session, kind, values):
            shown.append(notices.text(kind, prompt, **values))
    # Without records _first_time() cannot tell, and one submission can find the same thing twice.
    return "\n".join(dict.fromkeys(shown))


def state_folder() -> str:
    """Where the records are, to name it to the person."""
    try:
        return str(_resolve_state_dir())
    except (OSError, RuntimeError):
        return "DR_STATE_DIR"


def handle(host, payload, route):
    if not isinstance(payload, dict):
        return output(host, notice="Decision Router: the hook received an event that it cannot read.")
    event = payload.get("hookEventName" if host == "agy" else "hook_event_name")
    if host == "agy":
        if event not in ("PreInvocation", "Stop"):
            return {}
    elif event != "UserPromptSubmit":
        return {}
    found = []
    try:
        if event == "Stop":
            # A Stop ends a recorded submission. It makes no record of its own.
            if _lstat_or_none(_resolve_state_dir() / RECORDS) is not None:
                _reserve(host, payload)
            return {}
        prompt = payload.get("lastUserInput" if host == "agy" else "prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            return {}
        if not _reserve(host, payload):
            return {}
    except (OSError, ValueError, sqlite3.Error, RuntimeError) as error:
        if event == "Stop":
            return {}
        # Without a counter of 0 a later model call of the same submission would be taken for a new one.
        if host == "agy" and (type(payload.get("invocationNum")) is not int or payload["invocationNum"] != 0):
            return {}
        if not isinstance(error, _NoIdentity):
            found.append(("state_folder", {"path": state_folder()}))
    session = _session_key(host, payload)
    try:
        outcome = route(prompt, session=session)
        if getattr(outcome, "silent", False):
            return {}  # The same empty result as for a redelivered submission.
        found += getattr(outcome, "notices", ())
        # A failure has nothing for the model. A route without notices of its own explains itself in the message.
        plain = [getattr(outcome, "notice", "")]
        if outcome.failed and not getattr(outcome, "notices", ()):
            plain.append(outcome.message)
        text = "\n".join(filter(None, (_notice_text(host, session, prompt, found), *plain)))
        return output(host, "" if outcome.failed else outcome.message, text)
    except Exception:
        # Exception text can contain the user's prompt or a provider credential.
        found.append(("no_answer", {"code": "internal_error"}))
        return output(host, notice=_notice_text(host, session, prompt, found))
