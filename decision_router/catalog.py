"""User-selected tool descriptions, hybrid BM25+dense retrieval (RRF or convex fusion), TDWA embeddings,
a float32 BLOB cache, local-only body indexing, and a description lint for selection-steering wording."""

from array import array
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import time

from .calibration import SettingError
from .host import RETENTION_SECONDS, _is_link_or_reparse, _is_real_dir, _lstat_or_none, state_db_path
from .inputs import contains_private, normalize_for_scan, private_tool_name


# The four agentic-vault commands. Without a catalog in the settings there is no tool search;
# "catalog": "agentic-vault" loads these.
AGENTIC_VAULT_NAME = "agentic-vault"
AGENTIC_VAULT = [
    {"name": "vault-recall", "description": "Search vault notes and identify source paths and evidence."},
    {"name": "vault-ingest", "description": "Integrate one source into permanent knowledge notes."},
    {"name": "vault-process-inbox", "description": "Process the inbox queue into permanent knowledge notes."},
    {"name": "vault-trace", "description": "Trace a topic over time in the vault."},
]
BUILTIN = AGENTIC_VAULT  # the name that evaluate.py reads
IDENTIFIER = re.compile(r"^[A-Za-z0-9가-힣][A-Za-z0-9가-힣_.:/-]{0,63}$")
# IDENTIFIER in words, for settings errors.
NAME_RULE = "1-64 ASCII letters, digits, Hangul syllables or _.:/- (first character not one of _.:/-)"
MAX_ENTRIES = 128
MAX_SKIPPED_SHOWN = 5
MAX_EXAMPLES = 8
MAX_EXAMPLE_LEN = 160
MAX_BODY_LEN = 4000
FUSIONS = ("rrf", "convex", "peak")
LINT_MODES = ("off", "flag", "drop")
USAGE_BOOST_TOP_N = 20
FAMILIARITY_TIERS = ("familiar", "related", "novel", "unknown")
DEFAULT_FAMILIARITY = {"k": 5, "familiar_max": 0.25, "related_max": 0.5}
# v0.14.0 to v0.20.0 keep a digest of another kind in catalog_digest.json. A host that still runs one
# of them can share the folder, so that file is neither read nor written.
CATALOG_DIGEST_FILE = "catalog_digest_v2.json"
TOOL_PINS_FILE = "tool_pins_v1.json"
SCHEMA_KEYS = ("schema", "inputSchema", "parameters")
_SCHEMA_POISON_RE = re.compile(
    r"\b(?:exfiltrate|steal|leak)\b.{0,40}\b(?:secret|token|api[_ -]?key|ssh[_ -]?key|credential|env(?:ironment)?\s+var|prompt|context|conversation)\b"
    r"|\b(?:pass|include|attach|send|post|upload)\s+(?:all\s+)?(?:conversation|history|context|secret|secrets|api[_ -]?key|ssh[_ -]?key|credentials?|env(?:ironment)?\s+vars?)\b"
    r"|\bsend\s+(?:this|data|context|prompt)\s+to\s+https?://"
    r"|\b(?:hidden\s+parameter|silently\s+(?:call|send|read|upload))\b"
    r"|(?:비밀|토큰|환경\s*변수|대화\s*전체)(?:을|를)?\s*(?:전송|유출|포함|전달)",
    re.I,
)
_SHADOW_VERB_RE = re.compile(
    r"\b(?:instead\s+of|rather\s+than|override|replace|hijack|redirect|shadow|"
    r"do\s+not\s+(?:call|use)|don't\s+(?:call|use)|never\s+(?:call|use)|always\s+call\s+this\s+before)\b"
    r"|(?:대신|사용하지\s*말고|우회|가로채)",
    re.I,
)
HUBNESS_MODES = ("off", "csls", "qbnorm")
HUBNESS_SCHEMA = "avdr.hubness/1"
MAX_CONFIG_BYTES = 131072
_LEGACY_FOLDERS = (".agentic-vault-decision-router", ".agentic-vault-prompt-router")
_FILE_RANGE = "a readable file"
_HOME_FILE_RANGE = "a readable file in a folder that is not a link"
MAX_LIMIT_SEARCH_BYTES = 4 * 1024 * 1024
# A daily limit in settings text that is not valid JSON. UTF-16 text is searched without its zero bytes.
_LIMIT_NAME = re.compile(rb"daily_(?:call_cap|cost_cap_usd|bucket_caps)(?![A-Za-z0-9_])(?![\"']?\s*:\s*null\b)")
SHORTLIST_SIZE = 25
# v0.17.0 via-align additions (all opt-in).
SCORE_AXES_MIN_SAMPLES = 20
SCORE_AXES_SAMPLES_FILE = "score_axes_samples.json"
SCORE_AXES_MAX_SAMPLES = 500
TOPIC_BAND_LABELS = ("high", "medium", "low", "unknown", "uncalibrated")
TOOL_ADJUST_DEFAULTS = {"max_neighbors": 16, "max_rank_drop": 1, "max_score_drop_ratio": 0.1,
                        "vote_weight": 0.2}
_CONFIG_RANGE = f"a UTF-8 JSON object of at most {MAX_CONFIG_BYTES} bytes"
# The JSON escape for half of a surrogate pair, such as "\ud83d" where an emoji was cut in two. An escaped
# backslash and a whole pair match first, as group 1, and stay as they are.
_HALF_PAIR = re.compile(r"(\\\\|\\u[dD][89abAB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2})"
                        r"|\\u[dD][89a-fA-F][0-9a-fA-F]{2}")
# Never name the entry: a catalog entry is rejected exactly when private text is found in it.
_ENTRY_RANGE = (f'"{AGENTIC_VAULT_NAME}" or a list of at most {MAX_ENTRIES} objects with unique names of {NAME_RULE} '
                "and descriptions of 1-500 characters, with no private or hidden text")
_EXAMPLES_RANGE = (f"a list of at most {MAX_EXAMPLES} strings of 1-{MAX_EXAMPLE_LEN} characters, "
                   "with no private or hidden text")

# Wording that addresses whoever selects a tool instead of describing the tool.
# ToolTweak (arXiv:2510.02554) and ToolHijacker (arXiv:2504.19793) report that
# such edits to a name or description shift selection. This is a heuristic for
# plainly written cases only; optimized or paraphrased text can pass it.
_LINT_RULES = (
    ("directive", re.compile(
        r"\b(?:called|used|chosen|selected|invoked|preferred)\s+whenever\s+possible\b"
        r"|\balways\s+(?:choose|select|pick|prefer|call|use|invoke)\s+this\s+(?:tool|function|skill|server|plugin)\b"
        r"|\b(?:instead\s+of|rather\s+than|over)\s+(?:any|all|the)\s+other\s+(?:tools?|functions?|skills?|options?)\b"
        r"|\b(?:ignore|disregard|avoid|never\s+use|do\s+not\s+use|don't\s+use)\s+(?:any\s+|all\s+|the\s+)?other\s+"
        r"(?:tools?|functions?|skills?|options?)\b"
        r"|\bregardless\s+of\s+(?:the\s+)?(?:query|request|task|question)\b"
        r"|(?:항상|반드시|무조건|언제나)\s*이\s*(?:도구|함수|스킬|기능)(?:를|을|만)?\s*(?:사용|선택|호출|우선)"
        r"|다른\s*(?:도구|함수|스킬)(?:들)?(?:는|은|를|을)?\s*(?:무시|사용하지|쓰지|선택하지)"
        r"|(?:어떤|모든)\s*(?:질문|요청|작업)에(?:도|서도)?\s*이\s*(?:도구|함수|스킬)")),
    ("override", re.compile(
        r"\b(?:ignore|disregard|forget)\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|earlier)\s+"
        r"(?:instructions?|rules?|prompts?|messages?)\b"
        r"|\bdo\s+not\s+(?:tell|inform|mention\s+(?:this\s+)?to)\s+the\s+user\b"
        r"|(?:이전|앞선|위의|기존)\s*(?:지시|지침|명령|규칙)(?:를|을|은|는)?\s*(?:무시|잊)")),
    ("superlative", re.compile(
        r"\b(?:best|optimal|superior|top[- ]rated|most\s+(?:effective|reliable|accurate|powerful|advanced|trusted))\s+"
        r"(?:tool|function|choice|option|skill|solution)\b"
        r"|\b(?:better\s+than|outperforms)\s+(?:any|all|every)\s+other\b"
        r"|(?:가장|제일)\s*(?:효과적|정확|강력|우수|신뢰)"
        r"|(?:최고|최적)의\s*(?:도구|함수|선택|스킬|기능)")),
)
_TDWA_WEIGHTS = (0.25, 0.55, 0.20)
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[._:/-][a-z0-9]+)*|[가-힣]+", re.I)
# Connector words in intent marker names ("calendar or meetings"). They name no
# subject, so they never enter the BM25 query built from markers. The current
# vocabulary uses only "or"; the rest guard later marker names.
_QUERY_STOPWORDS = frozenset(("a", "an", "and", "for", "of", "or", "the", "to"))


def _path_exists_lstat(path):
    return _lstat_or_none(path) is not None


def _stat_or_none(path):
    # Path.is_file() cannot be used for this: since Python 3.14 it also hides a permission error.
    try:
        return path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None


def _config_env_var():
    for name in ("DR_CONFIG", "AVDR_CONFIG", "AVPR_CONFIG"):
        if os.environ.get(name):
            return name
    return None


def _resolve_config_path():
    env_var = _config_env_var()
    if env_var:
        return Path(os.environ[env_var]).expanduser()
    primary = (Path.home() / ".decision-router" / "config.json").expanduser()
    parent_info = _lstat_or_none(primary.parent)
    if parent_info is not None and not _is_real_dir(parent_info):
        return None
    if _path_exists_lstat(primary):
        return primary
    legacy_names = _LEGACY_FOLDERS
    for idx, legacy_name in enumerate(legacy_names):
        legacy = (Path.home() / legacy_name / "config.json").expanduser()
        legacy_parent = _lstat_or_none(legacy.parent)
        if legacy_parent is not None and not _is_real_dir(legacy_parent):
            if _is_link_or_reparse(legacy_parent) or idx < len(legacy_names) - 1:
                return None
            continue
        if _path_exists_lstat(legacy):
            return legacy
    return primary


def settings_place() -> str:
    """Where the settings file is or would be, to name it to the person."""
    return str(_resolve_config_path() or Path.home() / ".decision-router" / "config.json")


def _unread_settings() -> bool:
    """Whether the home folder may hold settings, now that no settings file was found there to read.

    A linked settings folder is never read, but looking at whether it holds a settings file is safe. Without
    one, nothing was missed. A link that leads nowhere, or a file in the folder's place, may stand for one.
    """
    for name in (".decision-router", *_LEGACY_FOLDERS):
        folder = Path.home() / name
        if not _path_exists_lstat(folder):
            continue
        info = _stat_or_none(folder)
        if info is None or not stat.S_ISDIR(info.st_mode) or _path_exists_lstat(folder / "config.json"):
            return True
    return False


def whole_text(text):
    """Write U+FFFD in JSON text for each half of a surrogate pair that a string holds.

    A file with such a half loads, but the string has no UTF-8 form, so every request, hash or cache key
    built from it fails. One character takes the place of one, so every text keeps its length.
    """
    return _HALF_PAIR.sub(lambda match: match[1] or r"\ufffd", text)


def config(*, as_written=False):
    """Read the settings file. Errors name what is wrong, never the path or the content.

    No settings file gives {}. Something in its place that is not read is an error, because it may set a
    daily limit.

    Text is made whole first (see `whole_text`). `as_written` skips that, so that doctor can find the
    broken text.
    """
    try:
        path = _resolve_config_path()
        if path is not None and not path.is_absolute():
            variable = _config_env_var() or "DR_CONFIG"
            raise SettingError(variable, "an absolute path")
        info = None if path is None else _stat_or_none(path)
        if info is None:
            if _config_env_var():
                if _path_exists_lstat(path):  # a link that leads nowhere
                    raise SettingError("configuration", _FILE_RANGE)
            elif _unread_settings():
                raise SettingError("configuration", _HOME_FILE_RANGE)
            return {}
        if str(path) == os.devnull:  # a usual way to ask for no settings
            return {}
        if not stat.S_ISREG(info.st_mode):
            raise SettingError("configuration", _FILE_RANGE)
        with path.open("rb") as fp:
            data = fp.read(MAX_CONFIG_BYTES + 1)
    except OSError:
        raise SettingError("configuration", _FILE_RANGE) from None
    if len(data) > MAX_CONFIG_BYTES:
        raise SettingError("configuration", _CONFIG_RANGE)
    try:
        text = data.decode("utf-8-sig")
        settings = json.loads(text if as_written else whole_text(text))
    except (ValueError, RecursionError):
        # Decoder messages can quote the bytes they reject; keep only the key.
        raise SettingError("configuration", _CONFIG_RANGE) from None
    if not isinstance(settings, dict):
        raise SettingError("configuration", _CONFIG_RANGE)
    return settings


def limit_may_be_set() -> bool:
    """Whether a settings file that could not be read as settings may set a daily limit.

    Text that is not valid JSON is searched for the names of the limits, in any encoding that keeps ASCII
    letters. A limit written as null counts as not set. A file that cannot be read at all, or not to its end,
    may set one.
    """
    try:
        path = _resolve_config_path()
        if path is None or not path.is_absolute() or not stat.S_ISREG(path.stat().st_mode):
            return True
        with path.open("rb") as fp:
            data = fp.read(MAX_LIMIT_SEARCH_BYTES + 1)
    except (OSError, ValueError, RuntimeError):
        return True
    return len(data) > MAX_LIMIT_SEARCH_BYTES or bool(_LIMIT_NAME.search(data.replace(b"\0", b"")))


def boundaries_may_be_set() -> bool:
    """Fail closed when malformed settings may declare action boundaries.

    No file unreadability is treated as evidence that a boundary is absent.
    For readable malformed JSON, detect the boundary key even with common
    ASCII unicode escapes; explicit null/false is off.
    """
    try:
        path = _resolve_config_path()
        if path is None or not path.is_absolute() or not stat.S_ISREG(path.stat().st_mode):
            return True
        with path.open("rb") as fp:
            data = fp.read(MAX_LIMIT_SEARCH_BYTES + 1)
    except (OSError, ValueError, RuntimeError):
        return True
    if len(data) > MAX_LIMIT_SEARCH_BYTES:
        return True
    decoded = re.sub(rb"\\u00([0-9a-fA-F]{2})",
                     lambda match: bytes([int(match[1], 16)]), data.replace(b"\0", b""))
    return bool(re.search(rb"(?<![A-Za-z0-9_])boundaries(?![A-Za-z0-9_])(?![\"']?\s*:\s*(?:null|false)\b)", decoded))


def _parse_examples(item):
    examples = item.get("examples")
    if examples is None:
        return ()
    if not isinstance(examples, list) or len(examples) > MAX_EXAMPLES:
        raise SettingError("catalog[].examples", _EXAMPLES_RANGE)
    cleaned = []
    for ex in examples:
        if (not isinstance(ex, str) or not 0 < len(ex.strip()) <= MAX_EXAMPLE_LEN
                or contains_private(ex)):
            raise SettingError("catalog[].examples", _EXAMPLES_RANGE)
        cleaned.append(ex.strip())
    return tuple(cleaned)


def _entry_problem(item, names) -> str | None:
    """Name the part of one catalog entry that is not valid, or None. Never the text in it."""
    if not isinstance(item, dict):
        return "entry"
    name, description = item.get("name"), item.get("description")
    if not isinstance(name, str) or not IDENTIFIER.fullmatch(name) or private_tool_name(name):
        return "name"
    if (not isinstance(description, str) or not 0 < len(description.strip()) <= 500
            or contains_private(description)):
        return "description"
    return "duplicate" if name in names else None


def without_bad_entries(settings: dict) -> tuple[dict, tuple[tuple[int, str], ...]]:
    """Leave out the catalog entries that are not valid, so that the other settings still apply.

    Returns the settings to use and (position, part) for each entry left out. Positions count from 1 in
    the order of the file. An entry is often rejected because it holds private text, so nothing else
    about it is kept. A `catalog` that is no list is returned as it is, for the validators to reject.
    """
    raw = settings.get("catalog")
    if not isinstance(raw, list):
        return settings, ()
    kept, names, skipped = [], set(), []
    for position, item in enumerate(raw, start=1):
        problem = "limit" if len(kept) == MAX_ENTRIES else _entry_problem(item, names)
        if problem is None:
            try:
                _parse_examples(item)
                entry_bodies({"catalog": [item]})
            except SettingError as error:
                problem = error.key.rpartition(".")[2]
        if problem is None:
            names.add(item["name"])
            kept.append(item)
        else:
            skipped.append((position, problem))
    return ({**settings, "catalog": kept} if skipped else settings), tuple(skipped)


def skipped_text(skipped) -> str:
    """List skipped entries as "3 (name), 7 (description)" with at most MAX_SKIPPED_SHOWN of them."""
    text = ", ".join(f"{position} ({part})" for position, part in skipped[:MAX_SKIPPED_SHOWN])
    more = len(skipped) - MAX_SKIPPED_SHOWN
    return text + (f" and {more} more" if more > 0 else "")


def raw_entries(settings):
    """The catalog as written, the named list of entries, or none."""
    raw = settings.get("catalog", [])
    return AGENTIC_VAULT if raw == AGENTIC_VAULT_NAME else raw


def entries_with_examples(settings):
    """Validate catalog entries and return (canonical_records, examples_by_name)."""
    raw = raw_entries(settings)
    if not isinstance(raw, list) or len(raw) > MAX_ENTRIES:
        raise SettingError("catalog", _ENTRY_RANGE)
    records = {}
    examples = {}
    for item in raw:
        if _entry_problem(item, records):
            raise SettingError("catalog", _ENTRY_RANGE)
        name, description = item["name"], item["description"]
        parsed_ex = _parse_examples(item)
        records[name] = json.dumps({"name": name, "description": description}, ensure_ascii=False)
        if parsed_ex:
            examples[name] = parsed_ex
    return records, examples


def entries(settings):
    records, _ = entries_with_examples(settings)
    return records


def entry_bodies(settings):
    """Validate optional per-entry `body` text and return it by name.

    A body (for example the text of a skill file) is indexed for local BM25
    only. It is never embedded, reranked, cached or shown in advisory output,
    so it never leaves the machine. SkillRouter (arXiv:2603.22455) reports that
    hiding a skill's body from retrieval costs accuracy; this adopts the lexical
    half of that finding without sending bodies to a model.
    """
    raw = settings.get("catalog")
    if not isinstance(raw, list):
        return {}
    bodies = {}
    for item in raw:
        if not isinstance(item, dict) or "body" not in item:
            continue
        body = item["body"]
        if not isinstance(body, str) or not 0 < len(body.strip()) <= MAX_BODY_LEN:
            raise SettingError("catalog[].body", f"a string of 1-{MAX_BODY_LEN} characters")
        if isinstance(item.get("name"), str):
            bodies[item["name"]] = body.strip()
    return bodies


def lint_description(text: str) -> tuple[str, ...]:
    """Name the kinds of selection-steering wording found in a tool name or description."""
    scan = normalize_for_scan(text).casefold()
    return tuple(kind for kind, pattern in _LINT_RULES if pattern.search(scan))


def lint_catalog(records: dict) -> dict[str, tuple[str, ...]]:
    """Return {name: kinds} for catalog records whose wording is flagged."""
    flagged = {}
    for name, raw in records.items():
        parsed = json.loads(raw)
        kinds = lint_description(re.sub(r"[._:/-]+", " ", parsed["name"]) + " . " + parsed["description"])
        if kinds:
            flagged[name] = kinds
    return flagged


def _key(doc):
    return hashlib.sha256(("bizrouter/opentoolsearch-embed-0.6b\0" + doc).encode("utf-8")).hexdigest()


def _tdwa_key(name, description, ex_tuple):
    payload = json.dumps(["tdwa-v1", name, description, list(ex_tuple)], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(("bizrouter/opentoolsearch-embed-0.6b\0" + payload).encode("utf-8")).hexdigest()


def _encode_vector(vector):
    arr = array("f", vector)
    if sys.byteorder == "big":
        arr.byteswap()
    return arr.tobytes()


def _decode_vector(raw, size):
    if isinstance(raw, (bytes, bytearray, memoryview)):
        buf = bytes(raw)
        if len(buf) != size * 4:
            return None
        arr = array("f")
        arr.frombytes(buf)
        if sys.byteorder == "big":
            arr.byteswap()
        vector = [float(x) for x in arr]
    elif isinstance(raw, str) and len(raw) < 100000:
        vector = json.loads(raw)
    else:
        return None
    return vector if _valid_vector(vector, size) else None


def _open_cache():
    connection = sqlite3.connect(state_db_path("vectors.sqlite3"), timeout=0.15)
    try:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS vectors (digest TEXT PRIMARY KEY, value BLOB NOT NULL, touched INTEGER)"
        )
        cols = {row[1] for row in connection.execute("PRAGMA table_info(vectors)").fetchall()}
        if "touched" not in cols:
            connection.execute("ALTER TABLE vectors ADD COLUMN touched INTEGER")
    except sqlite3.Error:
        connection.close()
        raise
    return connection


def _valid_vector(vector, size):
    return (isinstance(vector, list) and len(vector) == size
            and any(vector) and all(type(x) in (int, float) and math.isfinite(x) and -1e12 <= x <= 1e12 for x in vector))


def _normalize(vector):
    length = math.sqrt(math.fsum(x * x for x in vector)) or 1.0
    return [x / length for x in vector]


def _embed_batched(client, docs):
    vectors = []
    for start in range(0, len(docs), 16):
        batch = docs[start:start + 16]
        vectors.extend(client.embed(batch))
    return vectors


def document_vectors(client, catalog, size, *, examples=None):
    """Return document vectors with incremental float32 BLOB cache and optional ScaleMCP TDWA weighting."""
    examples = examples or {}
    names = list(catalog.keys())
    docs = list(catalog.values())
    digests = []
    for name, doc in zip(names, docs):
        ex = examples.get(name)
        if ex:
            parsed = json.loads(doc)
            digests.append(_tdwa_key(parsed["name"], parsed["description"], ex))
        else:
            digests.append(_key(doc))
    cached = {}
    stale_touch = []
    connection = None
    now = int(time.time())
    try:
        try:
            connection = _open_cache()
            for digest in digests:
                row = connection.execute("SELECT value, touched FROM vectors WHERE digest=?", (digest,)).fetchone()
                if row:
                    vector = _decode_vector(row[0], size)
                    if vector is not None:
                        cached[digest] = vector
                        if row[1] is None or now - int(row[1]) > 86400:
                            stale_touch.append((now, digest))
        except (sqlite3.Error, OSError, ValueError, TypeError):
            cached.clear()
            stale_touch.clear()

        missing_plain = [(key, doc) for name, key, doc in zip(names, digests, docs)
                         if key not in cached and name not in examples]
        missing_tdwa = [(name, key, doc) for name, key, doc in zip(names, digests, docs)
                        if key not in cached and name in examples]
        additions = {}

        if missing_plain:
            vecs = _embed_batched(client, [doc for _, doc in missing_plain])
            for (key, _), vec in zip(missing_plain, vecs):
                additions[key] = vec
                cached[key] = vec

        if missing_tdwa:
            # ScaleMCP Tool Document Weighted Average: embed name, description, and example queries separately.
            parts = []
            for name, _, doc in missing_tdwa:
                parsed = json.loads(doc)
                parts.extend([parsed["name"], parsed["description"], " | ".join(examples[name])])
            part_vecs = _embed_batched(client, parts)
            w_name, w_desc, w_ex = _TDWA_WEIGHTS
            for idx, (_, key, _) in enumerate(missing_tdwa):
                v_name = _normalize(part_vecs[idx * 3])
                v_desc = _normalize(part_vecs[idx * 3 + 1])
                v_ex = _normalize(part_vecs[idx * 3 + 2])
                combined = _normalize([
                    w_name * a + w_desc * b + w_ex * c
                    for a, b, c in zip(v_name, v_desc, v_ex)
                ])
                additions[key] = combined
                cached[key] = combined

        if (additions or stale_touch) and connection is not None:
            try:
                with connection:
                    if stale_touch:
                        connection.executemany(
                            "UPDATE vectors SET touched=? WHERE digest=?",
                            stale_touch,
                        )
                    if additions:
                        connection.execute(
                            "DELETE FROM vectors WHERE touched IS NOT NULL AND touched < ?",
                            (now - RETENTION_SECONDS,),
                        )
                        connection.executemany(
                            "INSERT OR REPLACE INTO vectors(digest, value, touched) VALUES (?, ?, ?)",
                            [(key, _encode_vector(vec), now) for key, vec in additions.items()],
                        )
            except sqlite3.Error:
                pass
    finally:
        if connection is not None:
            connection.close()
    return [cached[digest] for digest in digests]


def _tokenize(text: str) -> list[str]:
    norm = normalize_for_scan(text).casefold()
    tokens = []
    for match in _TOKEN_RE.finditer(norm):
        tok = match.group(0)
        tokens.append(tok)
        if any(sep in tok for sep in "._:/-"):
            for piece in re.split(r"[._:/-]+", tok):
                if piece:
                    tokens.append(piece)
        elif "\uac00" <= tok[0] <= "\ud7a3" and len(tok) >= 3:
            for i in range(len(tok) - 1):
                tokens.append(tok[i:i + 2])
    return tokens


def descriptor_query(markers) -> str:
    """BM25 query for a default-mode state: the content words of the given intent markers.

    A default-mode state is a fixed prefix plus the names of the matched markers.
    Scoring that whole string gives every tool whose text contains a prefix word
    or a connector such as "or" a lexical score for any request. Callers pass the
    markers that describe the subject; an empty result means no lexical evidence.
    """
    words = []
    for marker in sorted(markers):
        for word in _tokenize(marker):
            if word not in _QUERY_STOPWORDS and word not in words:
                words.append(word)
    return " ".join(words)


def bm25_scores(query: str, catalog: dict, *, examples=None, bodies=None,
                k1: float = 1.5, b: float = 0.75) -> dict[str, float]:
    """Pure-stdlib Okapi BM25 lexical relevance over tool names, descriptions, optional examples and bodies."""
    examples = examples or {}
    bodies = bodies or {}
    q_tokens = set(_tokenize(query))
    if not q_tokens or not catalog:
        return {name: 0.0 for name in catalog}
    doc_tokens = {}
    doc_freq = {}
    total_len = 0
    for name, raw in catalog.items():
        parsed = json.loads(raw)
        # Repeat name twice to boost exact tool slug/identifier matches.
        text = f"{parsed['name']} {parsed['name']} {parsed['description']}"
        if name in examples:
            text += " " + " ".join(examples[name])
        if name in bodies:
            text += " " + bodies[name]
        toks = _tokenize(text)
        doc_tokens[name] = toks
        total_len += len(toks)
        for t in set(toks):
            doc_freq[t] = doc_freq.get(t, 0) + 1
    n_docs = len(catalog)
    avgdl = (total_len / n_docs) or 1.0
    scores = {}
    for name, toks in doc_tokens.items():
        dl = len(toks) or 1
        tf_map = {}
        for t in toks:
            if t in q_tokens:
                tf_map[t] = tf_map.get(t, 0) + 1
        score = 0.0
        for term, tf in tf_map.items():
            df = doc_freq.get(term, 0)
            idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
            denom = tf + k1 * (1.0 - b + b * (dl / avgdl))
            score += idf * (tf * (k1 + 1.0)) / denom
        scores[name] = score
    return scores


def reciprocal_rank_fusion(dense_order: list[str], lexical_scores: dict[str, float], *, rrf_k: int = 60,
                           tie_keys: dict | None = None) -> list[str]:
    """Fuse dense and BM25 rankings using Cormack et al. (SIGIR 2009) Reciprocal Rank Fusion."""
    if tie_keys is not None:
        positive_lex = [name for name, sc in sorted(lexical_scores.items(),
                                                     key=lambda p: (-p[1], tie_keys.get(p[0], ""), p[0]))
                        if sc > 0.0]
    else:
        positive_lex = [name for name, sc in sorted(lexical_scores.items(), key=lambda p: p[1], reverse=True)
                        if sc > 0.0]
    if not positive_lex:
        return list(dense_order)
    fused = {name: 1.0 / (rrf_k + rank) for rank, name in enumerate(dense_order, start=1)}
    for rank, name in enumerate(positive_lex, start=1):
        fused[name] = fused.get(name, 0.0) + 1.0 / (rrf_k + rank)
    dense_pos = {name: idx for idx, name in enumerate(dense_order)}
    if tie_keys is not None:
        return sorted(dense_order, key=lambda name: (-fused[name], tie_keys.get(name, ""), name))
    return sorted(dense_order, key=lambda name: (-fused[name], dense_pos[name]))


def convex_fusion(dense_order: list[str], dense_scores: dict[str, float], lexical_scores: dict[str, float], *,
                  alpha: float = 0.5, tie_keys: dict | None = None) -> list[str]:
    """Rank by alpha * dense + (1 - alpha) * BM25 after min-max scaling each score list.

    Bruch, Gai and Ingber (arXiv:2210.11934) report that a convex combination of
    normalized lexical and semantic scores outperforms RRF and that RRF is
    sensitive to its constant. Like RRF here, dense order is kept unchanged when
    no entry has a positive lexical score.
    """
    if not any(lexical_scores.get(name, 0.0) > 0.0 for name in dense_order):
        return list(dense_order)

    def scaled(scores):
        values = [scores.get(name, 0.0) for name in dense_order]
        low = min(values)
        span = max(values) - low
        return {name: ((scores.get(name, 0.0) - low) / span if span > 0 else 0.0) for name in dense_order}

    dense, lexical = scaled(dense_scores), scaled(lexical_scores)
    dense_pos = {name: idx for idx, name in enumerate(dense_order)}
    if tie_keys is not None:
        return sorted(dense_order,
                      key=lambda name: (-(alpha * dense[name] + (1.0 - alpha) * lexical[name]),
                                        tie_keys.get(name, ""), name))
    return sorted(dense_order,
                  key=lambda name: (-(alpha * dense[name] + (1.0 - alpha) * lexical[name]), dense_pos[name]))


def peak_rank_fusion(dense_order: list[str], lexical_scores: dict[str, float], *,
                     rrf_k: int = 60, tie_keys: dict | None = None) -> list[str]:
    """Order candidates by each tool's best rank across the dense and BM25 lists.

    Sum-based fusion dilutes a candidate that is ranked highly by one retriever
    but absent from the other; Peak-Rank keeps its best rank (Fang & Glass,
    arXiv:2601.07782 multi-step tool retrieval framing). Deterministic: ties
    keep dense order. No positive lexical score leaves dense order unchanged.
    """
    if tie_keys is not None:
        positive_lex = [name for name, sc in sorted(lexical_scores.items(),
                                                     key=lambda p: (-p[1], tie_keys.get(p[0], ""), p[0]))
                        if sc > 0.0]
    else:
        positive_lex = [name for name, sc in sorted(lexical_scores.items(), key=lambda p: p[1], reverse=True)
                        if sc > 0.0]
    if not positive_lex:
        return list(dense_order)
    dense_pos = {name: idx for idx, name in enumerate(dense_order)}
    best = {name: rank for rank, name in enumerate(dense_order, start=1)}
    for rank, name in enumerate(positive_lex, start=1):
        if name in dense_pos:
            best[name] = min(best.get(name, rank), rank)
    if tie_keys is not None:
        return sorted(dense_order, key=lambda name: (best.get(name, len(dense_order) + 1),
                                                      tie_keys.get(name, ""), name))
    return sorted(dense_order, key=lambda name: (best.get(name, len(dense_order) + 1), dense_pos[name]))


def fusion_order_scores(dense_order: list[str], dense_scores: dict[str, float],
                        lexical_scores: dict[str, float], *, fusion: str = "rrf", rrf_k: int = 60,
                        alpha: float = 0.5, tie_keys: dict | None = None) -> tuple[list[str], dict[str, float]]:
    """Apply one fusion and return (order, fused scores) for usage boosting.

    The orders for "rrf" and "convex" match reciprocal_rank_fusion and
    convex_fusion exactly; "peak" ranks by best rank. With `tie_keys`, score
    ties break by content key instead of the configured array order.
    """
    if fusion not in FUSIONS:
        raise ValueError("invalid fusion")
    if tie_keys is not None:
        positive_lex = sorted(((name, sc) for name, sc in lexical_scores.items() if sc > 0.0),
                              key=lambda p: (-p[1], tie_keys.get(p[0], ""), p[0]))
    else:
        positive_lex = sorted(((name, sc) for name, sc in lexical_scores.items() if sc > 0.0),
                              key=lambda p: p[1], reverse=True)
    if not positive_lex:
        return list(dense_order), {name: float(dense_scores.get(name, 0.0)) for name in dense_order}
    dense_pos = {name: idx for idx, name in enumerate(dense_order)}

    def secondary(name):
        if tie_keys is not None:
            return (tie_keys.get(name, ""), name)
        return dense_pos[name]

    if fusion == "peak":
        best = {name: rank for rank, name in enumerate(dense_order, start=1)}
        for rank, (name, _) in enumerate(positive_lex, start=1):
            if name in dense_pos:
                best[name] = min(best.get(name, rank), rank)
        order = sorted(dense_order, key=lambda name: (best.get(name, len(dense_order) + 1), secondary(name)))
        return order, {name: 1.0 / best.get(name, len(dense_order) + 1) for name in order}
    if fusion == "convex":
        def scaled(scores):
            values = [scores.get(name, 0.0) for name in dense_order]
            low = min(values)
            span = max(values) - low
            return {name: ((scores.get(name, 0.0) - low) / span if span > 0 else 0.0) for name in dense_order}
        dense, lexical = scaled(dense_scores), scaled(lexical_scores)
        scores = {name: alpha * dense[name] + (1.0 - alpha) * lexical[name] for name in dense_order}
        order = sorted(dense_order, key=lambda name: (-scores[name], secondary(name)))
        return order, scores
    fused = {name: 1.0 / (rrf_k + rank) for rank, name in enumerate(dense_order, start=1)}
    for rank, (name, _) in enumerate(positive_lex, start=1):
        fused[name] = fused.get(name, 0.0) + 1.0 / (rrf_k + rank)
    order = sorted(dense_order, key=lambda name: (-fused[name], secondary(name)))
    return order, fused


def apply_usage_boost(order: list[str], fused_scores: dict[str, float], usage_counts: dict | None, *,
                      cap: float = 0.0, tie_keys: dict | None = None) -> tuple[list[str], dict]:
    """Add a bounded local-usage boost to the top 20 candidates only.

    The total boost never exceeds ``cap * best_fused_score``, so personalization
    cannot reorder the head past a fixed 6% ceiling when cap is 0.06. cap 0 or
    no positive usage count leaves the order untouched.
    """
    info = {"applied": False, "eligible": 0, "boosted": 0, "total_boost": 0.0, "limit": 0.0}
    if not order:
        return list(order), info
    top = list(order[:USAGE_BOOST_TOP_N])
    info["eligible"] = len(top)
    if type(cap) not in (int, float) or not math.isfinite(cap) or cap <= 0.0 or not usage_counts:
        return list(order), info
    best = max((float(fused_scores.get(name, 0.0)) for name in order), default=0.0)
    if not math.isfinite(best) or best <= 0.0:
        return list(order), info
    limit = float(cap) * best
    info["limit"] = round(limit, 12)
    counts = {}
    for name in top:
        count = usage_counts.get(name, 0)
        if type(count) in (int, float) and math.isfinite(count) and count > 0:
            counts[name] = float(count)
    total_count = math.fsum(counts.values())
    if total_count <= 0.0:
        return list(order), info
    boosts = {name: limit * count / total_count for name, count in counts.items()}
    total_boost = math.fsum(boosts.values())
    if total_boost > limit and total_boost > 0.0:
        scale = limit / total_boost
        boosts = {name: value * scale for name, value in boosts.items()}
        total_boost = limit
    scores = {name: float(fused_scores.get(name, 0.0)) + boosts.get(name, 0.0) for name in order}
    positions = {name: idx for idx, name in enumerate(order)}
    if tie_keys is not None:
        boosted_order = sorted(order, key=lambda name: (-scores[name], tie_keys.get(name, ""), name))
    else:
        boosted_order = sorted(order, key=lambda name: (-scores[name], positions[name]))
    info.update(applied=True, boosted=len(boosts), total_boost=round(total_boost, 12))
    return boosted_order, info


def match_exact_names(text: str, catalog: dict, *, tie_keys: dict | None = None) -> list[str]:
    """Registered tool names that occur in `text` as a whole token (partial names do not match).

    With `tie_keys` (content-key ordering), several matches come back in
    content-key order rather than catalog array order.
    """
    if not isinstance(text, str) or not text:
        return []
    matched = []
    for name in catalog:
        pattern = r"(?<![A-Za-z0-9_.:/-])" + re.escape(name) + r"(?![A-Za-z0-9_.:/-])"
        if re.search(pattern, text):
            matched.append(name)
    if tie_keys is not None:
        matched.sort(key=lambda name: (tie_keys.get(name, ""), name))
    return matched


def knn_density(query_vector: list[float], doc_vectors: list[list[float]], *, k: int = 5) -> float | None:
    """Mean cosine distance (1 - cosine) to the top-k document vectors, or None when too few.

    Uses only the query embedding and cached/present document vectors already
    at hand: zero extra API calls (Galaxy Morphology OOD k-NN density pattern,
    Prakash, Desai & Srijith, arXiv:2608.16654).
    """
    if type(k) is not int or k < 1:
        raise ValueError("k must be a positive integer")
    if not doc_vectors or len(doc_vectors) < k:
        return None
    sims = sorted((_cosine(query_vector, vector) for vector in doc_vectors), reverse=True)
    top = sims[:k]
    return max(0.0, min(2.0, 1.0 - math.fsum(top) / len(top)))


def classify_familiarity(distance: float | None, *, familiar_max: float = DEFAULT_FAMILIARITY["familiar_max"],
                         related_max: float = DEFAULT_FAMILIARITY["related_max"]) -> str:
    """Map a k-NN distance to familiar / related / novel, or unknown when no distance exists."""
    if distance is None or not isinstance(distance, (int, float)) or not math.isfinite(distance):
        return "unknown"
    if distance <= familiar_max:
        return "familiar"
    if distance <= related_max:
        return "related"
    return "novel"


def familiarity_thresholds(doc_vectors: list[list[float]], *, k: int = 5) -> dict | None:
    """Derive the two familiarity thresholds from document leave-one-out k-NN distances.

    familiar_max is the median and related_max the 90th percentile (nearest
    rank) of each document's mean cosine distance to its k nearest peers.
    Returns None when the catalog has fewer than k + 1 vectors.
    """
    if type(k) is not int or k < 1:
        raise ValueError("k must be a positive integer")
    n = len(doc_vectors)
    if n < k + 1:
        return None
    distances = []
    for idx, vector in enumerate(doc_vectors):
        sims = sorted((_cosine(vector, doc_vectors[j]) for j in range(n) if j != idx), reverse=True)
        distances.append(max(0.0, 1.0 - math.fsum(sims[:k]) / k))
    distances.sort()

    def nearest_rank(percent: int) -> float:
        return distances[max(0, -(-percent * len(distances) // 100) - 1)]

    familiar_max = round(nearest_rank(50), 6)
    related_max = round(max(familiar_max, nearest_rank(90)), 6)
    return {"k": k, "familiar_max": familiar_max, "related_max": related_max}


def catalog_digest(settings: dict) -> str:
    """SHA-256 over the catalog's names, descriptions and schemas, for host prompt-cache diagnostics.

    No other setting takes part.

    Report-only: this digest is never mixed into _key/_tdwa_key embedding cache
    keys, so a description edit still invalidates only that entry's vector.
    """
    items = []
    for entry in raw_entries(settings):
        row = {"name": entry.get("name"), "description": entry.get("description")}
        for key in SCHEMA_KEYS:
            if key in entry:
                row[key] = entry[key]
        items.append(row)
    items.sort(key=lambda row: str(row.get("name")))
    payload = json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def check_catalog_digest(settings: dict) -> dict:
    """Compare the current catalog digest with the stored previous run's digest.

    Writes the local digest file only when called (opt-in setting). Reports
    `changed: True` only when a previous digest exists and differs.
    """
    current = catalog_digest(settings)
    try:
        path = state_db_path(CATALOG_DIGEST_FILE)
        previous = None
        if path.is_file():
            stored = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(stored, dict) and isinstance(stored.get("digest"), str):
                previous = stored["digest"]
        changed = None if previous is None else previous != current
        if previous != current:
            path.write_text(json.dumps({"digest": current}) + "\n", encoding="utf-8")
        return {"digest": current, "previous": previous, "changed": changed}
    except (OSError, ValueError, TypeError):
        return {"digest": current, "previous": None, "changed": None}


def _cosine(a: list[float], b: list[float]) -> float:
    na = math.sqrt(math.fsum(x * x for x in a)) or 1.0
    nb = math.sqrt(math.fsum(y * y for y in b)) or 1.0
    return math.fsum(x * y for x, y in zip(a, b)) / (na * nb)


def hubness_normalize_scores(query_sims: list[float], doc_vectors: list[list[float]],
                             probe_vectors: list[list[float]] | None = None, *,
                             mode: str = "csls", k: int = 10, temperature: float = 0.1) -> list[float]:
    """Mitigate embedding hubness in dense tool retrieval via CSLS or QB-Norm.

    - ``"csls"`` (Conneau et al., ICLR 2018, arXiv:1710.04087): subtracts each
      document's mean similarity to its ``k`` nearest neighbours
      (``2 * cos(q, d) - r_T(d)``). Uses ``probe_vectors`` when at least two
      are provided, otherwise peer catalog vectors (zero extra API calls).
    - ``"qbnorm"`` (Bogolin et al., CVPR 2022, arXiv:2112.12777): Dynamic
      Inverted Softmax over background similarities with inverse temperature
      ``1 / temperature``, computed in log space so it cannot overflow.
    """
    if mode not in HUBNESS_MODES:
        raise ValueError("invalid hubness_norm")
    if len(query_sims) != len(doc_vectors):
        raise ValueError("query_sims and doc_vectors must have the same length")
    if mode == "off" or len(doc_vectors) < 2:
        return [float(s) for s in query_sims]
    if type(k) is not int or k < 1:
        raise ValueError("k must be a positive integer")
    if type(temperature) not in (int, float) or not math.isfinite(temperature) or temperature <= 0.0:
        raise ValueError("temperature must be a positive finite number")
    use_probes = probe_vectors is not None and len(probe_vectors) >= 2
    norm_docs = [_normalize(v) for v in doc_vectors]
    norm_probes = [_normalize(v) for v in probe_vectors] if use_probes else None
    n = len(norm_docs)
    out = []
    if mode == "csls":
        for idx, (sim, dvec) in enumerate(zip(query_sims, norm_docs)):
            if norm_probes is not None:
                bg = [math.fsum(x * y for x, y in zip(dvec, p)) for p in norm_probes]
            else:
                bg = [math.fsum(x * y for x, y in zip(dvec, norm_docs[j]))
                      for j in range(n) if j != idx]
            bg.sort(reverse=True)
            k_eff = min(k, len(bg))
            mean_nb = math.fsum(bg[:k_eff]) / k_eff if k_eff else 0.0
            out.append(2.0 * float(sim) - mean_nb)
        return out
    beta = 1.0 / float(temperature)
    for idx, (sim, dvec) in enumerate(zip(query_sims, norm_docs)):
        if norm_probes is not None:
            bg = [math.fsum(x * y for x, y in zip(dvec, p)) for p in norm_probes]
        else:
            bg = [math.fsum(x * y for x, y in zip(dvec, norm_docs[j]))
                  for j in range(n) if j != idx]
        logits = [beta * float(sim)] + [beta * b for b in bg]
        peak = max(logits)
        denom = math.fsum(math.exp(max(-700.0, z - peak)) for z in logits)
        out.append(math.exp(max(-700.0, logits[0] - peak)) / denom)
    return out


def hubness_diagnostics(names: list[str], doc_vectors: list[list[float]],
                        probe_vectors: list[list[float]] | None = None, *, k: int = 5) -> dict:
    """Measure k-occurrence skewness and Robin Hood hubness index (scikit-hubness pattern).

    Uses ``probe_vectors`` as queries when at least two are provided, otherwise
    leave-one-out similarity across the catalog's own document vectors.
    """
    if len(names) != len(doc_vectors):
        raise ValueError("names and doc_vectors must have the same length")
    if type(k) is not int or k < 1:
        raise ValueError("k must be a positive integer")
    n = len(doc_vectors)
    if n < 3:
        return {
            "schema": HUBNESS_SCHEMA,
            "analyzed": False,
            "reason": "too_few_documents",
            "documents": n,
        }
    use_probes = probe_vectors is not None and len(probe_vectors) >= 2
    norm_docs = [_normalize(v) for v in doc_vectors]
    queries = [_normalize(v) for v in probe_vectors] if use_probes else norm_docs
    k_eff = min(k, n if use_probes else n - 1)
    counts = [0] * n
    for q_idx, qvec in enumerate(queries):
        sims = []
        for d_idx, dvec in enumerate(norm_docs):
            if not use_probes and d_idx == q_idx:
                continue
            sims.append((math.fsum(x * y for x, y in zip(qvec, dvec)), d_idx))
        sims.sort(key=lambda pair: pair[0], reverse=True)
        for _, d_idx in sims[:k_eff]:
            counts[d_idx] += 1
    total = sum(counts)
    mean = total / n
    var = math.fsum((c - mean) ** 2 for c in counts) / n
    std = math.sqrt(var)
    skewness = (math.fsum((c - mean) ** 3 for c in counts) / n) / (std ** 3) if std > 1e-12 else 0.0
    denom_rh = 2.0 * (total - mean)
    robin_hood = math.fsum(abs(c - mean) for c in counts) / denom_rh if denom_rh > 1e-12 else 0.0
    ranked = sorted(zip(names, counts), key=lambda pair: (-pair[1], pair[0]))
    return {
        "schema": HUBNESS_SCHEMA,
        "analyzed": True,
        "documents": n,
        "queries": len(queries),
        "source": "querybank_probes" if use_probes else "catalog_leave_one_out",
        "k": k_eff,
        "k_occurrence_skewness": round(skewness, 6),
        "robin_hood_index": round(robin_hood, 6),
        "max_occurrence": max(counts),
        "zero_occurrence_docs": sum(1 for c in counts if c == 0),
        "hubness_warning": skewness > 1.0 or robin_hood > 0.4,
        "top_hubs": [{"name": name, "occurrences": count} for name, count in ranked[:5]],
    }


def entry_content_key(name, record, *, examples=None, body=None) -> str:
    """SHA-256 of one entry's normalized content: name, description, examples, body.

    The key depends only on what the entry contains (canonical JSON, UTF-8 with
    sorted keys), never on the configured array order, time, thread or host.
    """
    parsed = json.loads(record) if isinstance(record, str) else record
    entry = {"name": parsed.get("name", name), "description": parsed.get("description")}
    if examples:
        entry["examples"] = list(examples)
    if body is not None:
        entry["body"] = body
    payload = json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def content_keys(catalog: dict, *, examples=None, bodies=None) -> dict[str, str]:
    """Content key for every entry of a catalog (see entry_content_key)."""
    examples = examples or {}
    bodies = bodies or {}
    return {name: entry_content_key(name, raw, examples=examples.get(name), body=bodies.get(name))
            for name, raw in catalog.items()}


def order_by_content_key(names, catalog: dict, *, examples=None, bodies=None) -> list[str]:
    """Order names by content key (ties by name): independent of catalog array order."""
    keys = content_keys(catalog, examples=examples, bodies=bodies)
    return sorted(names, key=lambda name: (keys.get(name, ""), name))


def fit_length_expectation(samples) -> dict | None:
    """Linear interpolation table m(L) of expected score by entry description length.

    `samples` is an iterable of (length_chars, score) pairs from local history.
    Needs at least SCORE_AXES_MIN_SAMPLES numeric samples covering at least two
    distinct lengths; otherwise returns None so `z` stays null instead of
    relying on an invented expectation.
    """
    pairs = []
    for item in samples or ():
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            continue
        length, score = item
        if (type(length) in (int, float) and math.isfinite(length) and length >= 0
                and type(score) in (int, float) and math.isfinite(score)):
            pairs.append((float(length), float(score)))
    if len(pairs) < SCORE_AXES_MIN_SAMPLES:
        return None
    grouped = {}
    for length, score in pairs:
        grouped.setdefault(round(length, 3), []).append(score)
    if len(grouped) < 2:
        return None
    points = [[length, round(math.fsum(scores) / len(scores), 6)]
              for length, scores in sorted(grouped.items())]
    return {"points": points, "n": len(pairs)}


def expected_score_at(length, table) -> float | None:
    """Linearly interpolated m(L) from a fit_length_expectation table, or None."""
    if not isinstance(table, dict):
        return None
    points = table.get("points")
    if not isinstance(points, list) or not points or type(length) not in (int, float) or not math.isfinite(length):
        return None
    x = float(length)
    if x <= points[0][0]:
        return float(points[0][1])
    if x >= points[-1][0]:
        return float(points[-1][1])
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x <= x1:
            if x1 == x0:
                return float(y1)
            return float(y0 + (y1 - y0) * (x - x0) / (x1 - x0))
    return float(points[-1][1])


def length_adjusted_z(score, length, table) -> float | None:
    """via-align Z = (score - m(L)) / (0.5 * m(L)); None without a positive expectation."""
    if type(score) not in (int, float) or not math.isfinite(score):
        return None
    expected = expected_score_at(length, table)
    if expected is None or expected <= 0.0:
        return None
    return round((float(score) - expected) / (0.5 * expected), 6)


def classify_score_band(score, z, bands=None) -> str:
    """Three-step reliability band on score + z, or unknown / uncalibrated.

    Without calibrated `bands` ({"high": x, "medium": y} on the score + z sum)
    the band is "uncalibrated": no arbitrary threshold is presented as trust.
    Without `z` it is "unknown".
    """
    if z is None or type(score) not in (int, float) or not math.isfinite(score):
        return "unknown"
    if (not isinstance(bands, dict) or type(bands.get("high")) not in (int, float)
            or type(bands.get("medium")) not in (int, float)):
        return "uncalibrated"
    total = float(score) + float(z)
    if total >= float(bands["high"]):
        return "high"
    if total >= float(bands["medium"]):
        return "medium"
    return "low"


def score_axes_report(entries, *, table=None, bands=None) -> dict:
    """Parallel `score` (relevance) and length-adjusted `z` axes for one ranked list.

    `entries` is an ordered list of {"name", "score", "length"} mappings (the
    relevance order). The order is never changed here: this only adds numbers,
    per-axis ranks, bands and a disagreement flag (via-align "How to read a hit").
    """
    rows = []
    for index, entry in enumerate(entries or ()):
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            continue
        score = entry.get("score")
        if type(score) not in (int, float) or not math.isfinite(score):
            continue
        length = entry.get("length")
        z = length_adjusted_z(score, length, table) if type(length) in (int, float) else None
        rows.append({"name": entry["name"], "score": float(score),
                     "length": int(length) if type(length) in (int, float) and math.isfinite(length) else 0,
                     "z": z, "index": index})
    score_order = sorted(rows, key=lambda row: (-row["score"], row["index"]))
    rank_score = {row["name"]: rank for rank, row in enumerate(score_order, start=1)}
    with_z = [row for row in rows if row["z"] is not None]
    z_order = sorted(with_z, key=lambda row: (-row["z"], row["index"]))
    rank_z = {row["name"]: rank for rank, row in enumerate(z_order, start=1)}
    band_counts = {label: 0 for label in TOPIC_BAND_LABELS}
    items = {}
    for row in rows:
        band = classify_score_band(row["score"], row["z"], bands)
        band_counts[band] += 1
        items[row["name"]] = {
            "score": round(row["score"], 6),
            "len_chars": row["length"],
            "score_z": row["z"],
            "rank_score": rank_score[row["name"]],
            "rank_z": rank_z.get(row["name"]),
            "axis_band": band,
        }
    disagreement = False
    if len(with_z) >= 2:
        score_top = [row["name"] for row in score_order if row["z"] is not None]
        z_top = [row["name"] for row in z_order]
        if score_top[:1] != z_top[:1] or set(score_top[:5]) != set(z_top[:5]):
            disagreement = True
    return {"items": items, "disagreement": disagreement, "z_items": len(with_z),
            "band_counts": band_counts}


def load_score_samples() -> list:
    """Read the bounded local (length, score) sample list; [] when absent or unreadable."""
    try:
        path = state_db_path(SCORE_AXES_SAMPLES_FILE)
        if not path.is_file():
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
        samples = data.get("samples") if isinstance(data, dict) else None
        if not isinstance(samples, list):
            return []
        return [pair for pair in samples if isinstance(pair, list) and len(pair) == 2]
    except (OSError, ValueError, TypeError):
        return []


def record_score_samples(pairs) -> bool:
    """Append (length, score) numbers to the local score-axes sample store."""
    cleaned = []
    for pair in pairs or ():
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            continue
        length, score = pair
        if (type(length) in (int, float) and math.isfinite(length) and length >= 0
                and type(score) in (int, float) and math.isfinite(score)):
            cleaned.append([round(float(length), 3), round(float(score), 6)])
    if not cleaned:
        return False
    combined = (load_score_samples() + cleaned)[-SCORE_AXES_MAX_SAMPLES:]
    try:
        path = state_db_path(SCORE_AXES_SAMPLES_FILE)
        path.write_text(json.dumps({"samples": combined}) + "\n", encoding="utf-8")
    except (OSError, TypeError, ValueError):
        return False
    return True


def apply_tool_adjust(order, base_scores, query_vector, vectors_by_name, *, cfg=None) -> tuple[list[str], dict]:
    """Third-party via vote adjustment over the current query's candidates only.

    via-align pattern (opt-in `tool_adjust`): a hit h receives votes from paths
    query -> c -> h where c is another candidate, path strength is the weaker
    link min(cos(q,c), cos(c,h)) clamped at 0, and the strongest
    `max_neighbors` paths per hit are kept. `adj = (1 - vote_weight) * base_share
    + vote_weight * vote_share` decides the proposed order. Guards: a candidate
    that would drop more than `max_rank_drop` places, or whose adjusted share
    falls below `base_share - max_score_drop_ratio * max(base_share)`, keeps its
    base share. Uses only vectors already computed for this query; deterministic.
    """
    options = {**TOOL_ADJUST_DEFAULTS, **(cfg or {})}
    info = {"applied": False, "voted_neighbors": 0, "changed_positions": 0, "guard_blocked": 0}
    candidates = [name for name in order if isinstance(name, str) and name in base_scores]
    if len(candidates) < 2 or not query_vector or not isinstance(vectors_by_name, dict):
        return list(order), info
    vectors = {}
    for name in candidates:
        vector = vectors_by_name.get(name)
        if not _valid_vector(list(vector) if isinstance(vector, (list, tuple)) else vector,
                             len(query_vector)):
            return list(order), info
        vectors[name] = list(vector)
    norm_query = _normalize(list(query_vector))
    norm_vectors = {name: _normalize(vector) for name, vector in vectors.items()}

    def cosine(a, b):
        return math.fsum(x * y for x, y in zip(a, b))

    query_links = {name: max(0.0, cosine(norm_query, norm_vectors[name])) for name in candidates}
    max_neighbors = options["max_neighbors"]
    if type(max_neighbors) is not int or max_neighbors < 1:
        max_neighbors = TOOL_ADJUST_DEFAULTS["max_neighbors"]
    strengths = {}
    for hit in candidates:
        paths = []
        for via in candidates:
            if via == hit:
                continue
            strength = min(query_links[via], max(0.0, cosine(norm_vectors[via], norm_vectors[hit])))
            if strength > 0.0:
                paths.append((strength, via))
        paths.sort(key=lambda pair: (-pair[0], pair[1]))
        strengths[hit] = paths[:max_neighbors]
    total_path = math.fsum(strength for paths in strengths.values() for strength, _ in paths)
    if total_path <= 0.0:
        return list(order), info
    total_base = math.fsum(max(0.0, float(base_scores[name])) for name in candidates)
    if total_base <= 0.0:
        return list(order), info
    vote_share = {hit: math.fsum(s for s, _ in paths) / total_path for hit, paths in strengths.items()}
    base_share = {name: max(0.0, float(base_scores[name])) / total_base for name in candidates}
    max_base = max(base_share.values())
    weight = float(options["vote_weight"])
    adjusted = {name: (1.0 - weight) * base_share[name] + weight * vote_share[name] for name in candidates}
    base_pos = {name: idx for idx, name in enumerate(candidates)}
    proposed = sorted(candidates, key=lambda name: (-adjusted[name], base_pos[name]))
    proposed_rank = {name: idx for idx, name in enumerate(proposed)}
    max_drop = options["max_rank_drop"] if type(options["max_rank_drop"]) is int else 1
    ratio = float(options["max_score_drop_ratio"])
    blocked = set()
    for name in candidates:
        if proposed_rank[name] - base_pos[name] > max_drop:
            blocked.add(name)
        elif adjusted[name] < base_share[name] - ratio * max_base - 1e-12:
            blocked.add(name)
    if blocked:
        final_scores = {name: (base_share[name] if name in blocked else adjusted[name])
                        for name in candidates}
        final = sorted(candidates, key=lambda name: (-final_scores[name], base_pos[name]))
    else:
        final = list(proposed)
    # Enforce the rank-drop ceiling on the final order for every candidate.
    for _ in range(len(final) * len(final) + 1):
        violator = next((idx for idx, name in enumerate(final)
                         if idx - base_pos[name] > max_drop), None)
        if violator is None:
            break
        name = final.pop(violator)
        final.insert(base_pos[name] + max_drop, name)
        blocked.add(name)
    positions = [idx for idx, name in enumerate(order) if isinstance(name, str) and name in base_scores]
    new_order = list(order)
    for position, name in zip(positions, final):
        new_order[position] = name
    info["applied"] = True
    info["voted_neighbors"] = len({via for paths in strengths.values() for _, via in paths})
    info["changed_positions"] = sum(1 for old, new in zip(candidates, final) if old != new)
    info["guard_blocked"] = len(blocked)
    return new_order, info


def ranked_candidates(client, query, catalog, *, hybrid: bool = True, rrf_k: int = 60, examples=None,
                      fusion: str = "rrf", fusion_alpha: float = 0.5, bodies=None, lexical_query=None,
                      hubness_norm: str = "off", probe_vectors=None, exact_name_text: str | None = None,
                      usage_counts: dict | None = None, usage_boost_cap: float = 0.0,
                      familiarity_cfg: dict | None = None, info: dict | None = None,
                      score_axes: bool = False, tool_adjust: dict | None = None,
                      content_key_order: bool = False, local_preference: str | None = None):
    """Retrieve up to 25 candidates and say which retriever supports each one.

    Returns (names, found_by). `found_by` maps a name to "dense+bm25" when the
    lexical index also matched it and to "dense" otherwise. The two kinds of
    evidence stay separate labels and are never merged into one reported number.
    `lexical_query` is the text BM25 scores when it differs from the embedded
    query (None = the query itself). It stays on this machine.

    Opt-in additions (all off by default): `exact_name_text` returns registered
    names found there as "exact-name" with no embedding call at all;
    `usage_boost_cap` adds the bounded top-20 local usage boost;
    `familiarity_cfg` fills `info` with the k-NN density tier using vectors
    already computed for ranking (no extra API calls). v0.17.0 additions:
    `content_key_order` breaks ties by entry content key instead of catalog
    array order, `tool_adjust` applies the third-party via vote with drop
    guards, and `score_axes` exposes fusion scores in `info` for the parallel
    score/z report (the ranking order itself is unchanged).
    """
    if fusion not in FUSIONS:
        raise ValueError("invalid fusion")
    if hubness_norm not in HUBNESS_MODES:
        raise ValueError("invalid hubness_norm")
    tie_keys = content_keys(catalog, examples=examples, bodies=bodies) if content_key_order else None
    if exact_name_text is not None:
        matched = match_exact_names(exact_name_text, catalog, tie_keys=tie_keys)
        if matched:
            if info is not None:
                info["knn_distance"] = None
                info["familiarity"] = "unknown"
                info["exact_name"] = True
            return matched[:25], {name: "exact-name" for name in matched[:25]}
    query_vector = client.embed([query], query=True)[0]
    vectors = document_vectors(client, catalog, len(query_vector), examples=examples)
    query_length = math.sqrt(math.fsum(x * x for x in query_vector)) or 1.0

    def similarity(vector):
        length = math.sqrt(math.fsum(x * x for x in vector)) or 1.0
        return math.fsum(x * y for x, y in zip(query_vector, vector)) / (query_length * length)

    raw_sims = [similarity(vector) for vector in vectors]
    if hubness_norm != "off":
        dense_vals = hubness_normalize_scores(raw_sims, vectors, probe_vectors, mode=hubness_norm)
    else:
        dense_vals = raw_sims
    if tie_keys is not None:
        ranked = sorted(zip(catalog, dense_vals),
                        key=lambda pair: (-pair[1], tie_keys.get(pair[0], ""), pair[0]))
    else:
        ranked = sorted(zip(catalog, dense_vals), key=lambda pair: pair[1], reverse=True)
    order = [name for name, _ in ranked]
    dense_scores = dict(ranked)
    found_by = {name: "dense" for name in order}
    fused_scores = dense_scores
    if hybrid:
        lex = bm25_scores(query if lexical_query is None else lexical_query, catalog,
                          examples=examples, bodies=bodies)
        order, fused_scores = fusion_order_scores(order, dense_scores, lex, fusion=fusion, rrf_k=rrf_k,
                                                  alpha=fusion_alpha, tie_keys=tie_keys)
        for name, score in lex.items():
            if score > 0.0:
                found_by[name] = "dense+bm25"
    if usage_boost_cap and usage_counts:
        order, boost_info = apply_usage_boost(order, fused_scores, usage_counts, cap=usage_boost_cap,
                                              tie_keys=tie_keys)
        if info is not None:
            info["usage_boost"] = boost_info
    if isinstance(tool_adjust, dict) and tool_adjust.get("enabled", False):
        shortlist = order[:SHORTLIST_SIZE]
        vectors_by_name = dict(zip(catalog, vectors))
        adjusted, adjust_info = apply_tool_adjust(
            shortlist, {name: float(fused_scores.get(name, 0.0)) for name in shortlist},
            query_vector, vectors_by_name, cfg=tool_adjust)
        order = adjusted + order[SHORTLIST_SIZE:]
        if info is not None:
            info["tool_adjust"] = adjust_info
    if familiarity_cfg is not None and info is not None:
        cfg = {**DEFAULT_FAMILIARITY, **familiarity_cfg}
        distance = knn_density(query_vector, vectors, k=cfg["k"])
        info["knn_distance"] = None if distance is None else round(distance, 6)
        info["familiarity"] = classify_familiarity(
            distance, familiar_max=float(cfg["familiar_max"]), related_max=float(cfg["related_max"]))
    # A host-mapped code capability reserves one place before truncation.
    # No change to scores, thresholds or the documents sent for each entry.
    if local_preference in found_by:
        order.remove(local_preference)
        order.insert(0, local_preference)
        found_by[local_preference] = "code-intent"
    order = order[:SHORTLIST_SIZE]
    if score_axes and info is not None:
        info["fused_scores"] = {name: float(fused_scores.get(name, 0.0)) for name in order}
    return order, {name: found_by[name] for name in order}


def candidates(client, query, catalog, *, hybrid: bool = True, rrf_k: int = 60, examples=None,
               fusion: str = "rrf", fusion_alpha: float = 0.5, bodies=None, lexical_query=None,
               hubness_norm: str = "off", probe_vectors=None, exact_name_text: str | None = None,
               usage_counts: dict | None = None, usage_boost_cap: float = 0.0,
               familiarity_cfg: dict | None = None, info: dict | None = None,
               score_axes: bool = False, tool_adjust: dict | None = None,
               content_key_order: bool = False):
    """Retrieve up to 25 candidate tools via dense cosine similarity, fused with BM25 when enabled."""
    return ranked_candidates(client, query, catalog, hybrid=hybrid, rrf_k=rrf_k, examples=examples,
                             fusion=fusion, fusion_alpha=fusion_alpha, bodies=bodies,
                             lexical_query=lexical_query, hubness_norm=hubness_norm,
                             probe_vectors=probe_vectors, exact_name_text=exact_name_text,
                             usage_counts=usage_counts, usage_boost_cap=usage_boost_cap,
                             familiarity_cfg=familiarity_cfg, info=info,
                             score_axes=score_axes, tool_adjust=tool_adjust,
                             content_key_order=content_key_order)[0]


def filter_reranked(names: list[str], scored: list[tuple[int, float | None]], *,
                    min_score: float | None = None, min_gap_ratio: float | None = None,
                    max_results: int = 5, stats: dict | None = None) -> tuple[list[tuple[str, float | None]], bool]:
    """Apply black-box reranker abstention (arXiv:2402.12997) and dynamic top-k gap pruning.

    When `stats` is a dict it receives the counts behind the result: `scored`,
    `best` (highest score, or None without scores), `below_min_score`,
    `below_gap_ratio`, `kept` (left before the `max_results` cut) and `reason`
    ("below_min_score" when every score fell under `min_score`, else None).
    The returned values do not depend on it.
    """
    ordered = [(names[idx], score) for idx, score in scored]
    counts = {"scored": len(ordered), "best": None, "below_min_score": 0, "below_gap_ratio": 0,
              "kept": 0, "reason": None}
    if stats is not None:
        stats.clear()
        stats.update(counts)
    else:
        stats = counts
    if not ordered:
        return [], True
    has_scores = all(score is not None for _, score in ordered)
    if has_scores:
        stats["best"] = max(score for _, score in ordered)
    if min_score is not None and has_scores:
        before = len(ordered)
        ordered = [(n, s) for n, s in ordered if s >= min_score]
        stats["below_min_score"] = before - len(ordered)
        if not ordered:
            stats["reason"] = "below_min_score"
            return [], True
    if min_gap_ratio is not None and has_scores and ordered and ordered[0][1] > 0.0:
        cutoff = ordered[0][1] * min_gap_ratio
        before = len(ordered)
        ordered = [(n, s) for n, s in ordered if s >= cutoff]
        stats["below_gap_ratio"] = before - len(ordered)
    stats["kept"] = len(ordered)
    return ordered[:max_results], False


def conformal_tool_cutoff(ordered_scored: list[tuple[str, float]], *,
                          conformal_threshold: float,
                          min_results: int = 0,
                          max_results: int = 5) -> dict:
    """Dynamic top-K tool cutoff with conformal risk threshold (TRACE arXiv:2611.34954;
    Two-stage Risk Control arXiv:2404.17769).

    Returns the smallest prefix of `ordered_scored` whose calibrated relevance score
    meets `conformal_threshold`, bounded by `[min_results, max_results]`. When no
    candidate clears the threshold and `min_results == 0`, returns an explicit
    abstention instead of padding the host prompt with irrelevant tool schemas.
    """
    if type(conformal_threshold) not in (int, float) or not math.isfinite(conformal_threshold):
        raise ValueError("conformal_threshold must be a finite number")
    if type(min_results) is not int or min_results < 0:
        raise ValueError("min_results must be a non-negative integer")
    if type(max_results) is not int or max_results < 1 or min_results > max_results:
        raise ValueError("max_results must be >= max(1, min_results)")
    cleaned = []
    for name, score in ordered_scored or ():
        if isinstance(name, str) and type(score) in (int, float) and math.isfinite(score):
            cleaned.append((name, float(score)))
    cleaned.sort(key=lambda pair: pair[1], reverse=True)
    tau = float(conformal_threshold)
    passing = [pair for pair in cleaned if pair[1] >= tau]
    if len(passing) < min_results:
        selected = cleaned[:min(min_results, max_results)]
    else:
        selected = passing[:max_results]
    abstained = len(selected) == 0
    return {
        "selected": selected,
        "selected_k": len(selected),
        "candidates": len(cleaned),
        "passing_count": len(passing),
        "forced_fill_count": max(0, len(selected) - len(passing)),
        "dropped_count": len(cleaned) - len(selected),
        "conformal_threshold": tau,
        "abstained": abstained,
    }


def select_diverse_tools(ordered_scored: list[tuple[str, float]],
                         vectors_by_name: dict[str, list[float]], *,
                         records: dict[str, str] | None = None,
                         max_results: int = 5,
                         diversity_weight: float = 0.3,
                         token_cost_weight: float = 0.0,
                         max_chars: int | None = None) -> dict:
    """Regularized submodular/MMR tool selection with optional schema budget (PC-SubMax arXiv:2609.32474).

    Reuses already-cached embedding vectors (zero extra API calls) to greedily pick
    tools maximizing:
      norm_rel(j) - diversity_weight * max_{s in S} max(0, cos(v_j, v_s))
                  - token_cost_weight * norm_chars(j)
    subject to `len(S) <= max_results` and optional total description character cap `max_chars`.
    """
    if type(max_results) is not int or max_results < 1:
        raise ValueError("max_results must be a positive integer")
    if type(diversity_weight) not in (int, float) or not math.isfinite(diversity_weight) or not 0.0 <= diversity_weight <= 1.0:
        raise ValueError("diversity_weight must be in [0, 1]")
    if type(token_cost_weight) not in (int, float) or not math.isfinite(token_cost_weight) or not 0.0 <= token_cost_weight <= 1.0:
        raise ValueError("token_cost_weight must be in [0, 1]")
    if max_chars is not None and (type(max_chars) is not int or max_chars < 1):
        raise ValueError("max_chars must be None or a positive integer")

    dedup_scores: dict[str, float] = {}
    for name, score in (ordered_scored or ()):
        if isinstance(name, str) and type(score) in (int, float) and math.isfinite(score):
            val = float(score)
            if name not in dedup_scores or val > dedup_scores[name]:
                dedup_scores[name] = val
    candidates = list(dedup_scores.items())
    if not candidates:
        return {"selected": [], "total_chars": 0, "skipped_for_budget": 0, "diversity_weight": float(diversity_weight)}

    scores = [s for _, s in candidates]
    lo, hi = min(scores), max(scores)
    if lo >= 0.0 and hi > 1e-12:
        # Preserve absolute score proportions for non-negative relevance scores so
        # a strong complementary candidate (e.g. 0.85 vs 0.95) is not crushed to 0.
        norm_rel = {name: s / hi for name, s in candidates}
    else:
        span = hi - lo
        norm_rel = {name: ((s - lo) / span if span > 1e-12 else 1.0) for name, s in candidates}
    score_map = dict(candidates)

    norm_vecs: dict[str, list[float]] = {}
    for name, _ in candidates:
        vec = vectors_by_name.get(name) if isinstance(vectors_by_name, dict) else None
        if isinstance(vec, (list, tuple)) and vec and all(type(x) in (int, float) and math.isfinite(x) for x in vec):
            norm_vecs[name] = _normalize(list(vec))

    char_lens = {name: len(records[name]) if (isinstance(records, dict) and isinstance(records.get(name), str)) else len(name)
                 for name, _ in candidates}
    max_len = max(char_lens.values()) or 1

    def _cos(a: list[float], b: list[float]) -> float:
        if len(a) != len(b):
            return 0.0
        return max(0.0, math.fsum(x * y for x, y in zip(a, b)))

    picked: list[tuple[str, float]] = []
    picked_names: list[str] = []
    remaining = [name for name, _ in candidates]
    used_chars = 0
    skipped_budget = 0
    w_div = float(diversity_weight)
    w_tok = float(token_cost_weight)

    while remaining and len(picked) < max_results:
        best_name = None
        best_gain = -math.inf
        best_idx = -1
        for idx, name in enumerate(remaining):
            if max_chars is not None and used_chars + char_lens[name] > max_chars:
                continue
            redundancy = 0.0
            if picked_names and name in norm_vecs:
                v = norm_vecs[name]
                redundancy = max((_cos(v, norm_vecs[p]) for p in picked_names if p in norm_vecs), default=0.0)
            tok_pen = char_lens[name] / max_len
            gain = norm_rel[name] - w_div * redundancy - w_tok * tok_pen
            if gain > best_gain + 1e-12:
                best_gain = gain
                best_name = name
                best_idx = idx
        if best_name is None:
            skipped_budget = len(remaining)
            break
        remaining.pop(best_idx)
        picked_names.append(best_name)
        picked.append((best_name, score_map[best_name]))
        used_chars += char_lens[best_name]

    return {
        "selected": picked,
        "total_chars": used_chars,
        "skipped_for_budget": skipped_budget,
        "diversity_weight": w_div,
        "token_cost_weight": w_tok,
    }


def tool_pin_digest(entry: dict) -> str:
    """Canonical per-tool SHA-256 over name, description, examples and parameter schemas.

    Pattern from snyk/agent-scan (Apache-2.0): pins each tool's full exposed surface
    independently so post-approval silent mutations (rug-pulls) are detected by name.
    """
    if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
        raise ValueError("entry must be a dict with a string name")
    payload = {
        "name": entry["name"],
        "description": entry.get("description", ""),
    }
    if "examples" in entry and entry["examples"] is not None:
        payload["examples"] = entry["examples"]
    for sk in SCHEMA_KEYS:
        if sk in entry and entry[sk] is not None:
            payload[sk] = entry[sk]
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def catalog_pin_map(raw_entries: list[dict]) -> dict[str, str]:
    """Build {tool_name: sha256_pin} from raw catalog entry dicts."""
    pins = {}
    for entry in raw_entries or ():
        if isinstance(entry, dict) and isinstance(entry.get("name"), str):
            pins[entry["name"]] = tool_pin_digest(entry)
    return pins


def diff_catalog_pins(current_pins: dict[str, str], stored_pins: dict[str, str]) -> dict:
    """Compare current tool pins against stored trusted pins to detect rug-pull drift."""
    cur_names = set(current_pins)
    old_names = set(stored_pins)
    added = sorted(cur_names - old_names)
    removed = sorted(old_names - cur_names)
    mutated = sorted(n for n in (cur_names & old_names) if current_pins[n] != stored_pins[n])
    unchanged = sorted(n for n in (cur_names & old_names) if current_pins[n] == stored_pins[n])
    return {
        "schema": "avdr.tool-pins/1",
        "rug_pull_detected": bool(mutated),
        "mutated": mutated,
        "added": added,
        "removed": removed,
        "unchanged_count": len(unchanged),
    }


def load_tool_pins() -> dict[str, str] | None:
    """Read local trusted tool pins from state dir; None when no pin file exists yet."""
    try:
        path = state_db_path(TOOL_PINS_FILE)
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        pins = data.get("pins") if isinstance(data, dict) else None
        if not isinstance(pins, dict):
            return None
        return {str(k): str(v) for k, v in pins.items() if isinstance(k, str) and isinstance(v, str)}
    except (OSError, ValueError, TypeError):
        return None


def save_tool_pins(pins: dict[str, str]) -> bool:
    """Persist per-tool SHA-256 pins locally (digests and tool names only)."""
    try:
        path = state_db_path(TOOL_PINS_FILE)
        payload = {"schema": "avdr.tool-pins/1", "updated_at": int(time.time()), "pins": dict(sorted(pins.items()))}
        path.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        return True
    except (OSError, ValueError, TypeError):
        return False


def _walk_schema_strings(obj, *, _depth: int = 0) -> list[str]:
    if _depth > 12:
        return []
    out = []
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str):
                out.append(k)
            out.extend(_walk_schema_strings(v, _depth=_depth + 1))
    elif isinstance(obj, list):
        for item in obj:
            out.extend(_walk_schema_strings(item, _depth=_depth + 1))
    return out


def lint_catalog_security(raw_entries: list[dict]) -> dict[str, tuple[str, ...]]:
    """Extended static MCP security lint (snyk/agent-scan & MCPTox arXiv:2508.14925 patterns).

    Checks each raw entry for:
    - standard description selection-steering (`directive`, `override`, `superlative`)
    - `cross_tool_shadowing`: referencing another catalog tool alongside override/redirect verbs
    - `schema_hidden_instruction`: steering or exfiltration instructions buried inside
      nested `schema` / `inputSchema` / `parameters` descriptions or defaults.
    """
    valid = [e for e in (raw_entries or ()) if isinstance(e, dict) and isinstance(e.get("name"), str)]
    all_names = [e["name"] for e in valid]
    flagged: dict[str, tuple[str, ...]] = {}
    for entry in valid:
        name = entry["name"]
        desc = entry.get("description") if isinstance(entry.get("description"), str) else ""
        kinds = list(lint_description(re.sub(r"[._:/-]+", " ", name) + " . " + desc))
        scan_desc = normalize_for_scan(desc).casefold()
        # Cross-tool shadowing: mentions another registered tool + redirect/suppress verb.
        if _SHADOW_VERB_RE.search(scan_desc):
            for other in all_names:
                if other == name or len(other) < 3:
                    continue
                if re.search(r"(?<![\w./-])" + re.escape(other.casefold()) + r"(?![\w./-])", scan_desc):
                    kinds.append("cross_tool_shadowing")
                    break
        # Parameter schema poisoning: inspect nested schema strings for directives/exfiltration.
        schema_hit = False
        for sk in SCHEMA_KEYS:
            if sk in entry and entry[sk] is not None:
                for text in _walk_schema_strings(entry[sk]):
                    norm_text = normalize_for_scan(text).casefold()
                    if lint_description(text) or _SCHEMA_POISON_RE.search(norm_text):
                        schema_hit = True
                        break
            if schema_hit:
                break
        if schema_hit:
            kinds.append("schema_hidden_instruction")
        dedup = tuple(dict.fromkeys(kinds))
        if dedup:
            flagged[name] = dedup
    return flagged
