"""Local, opt-in intent hints for registered code navigation tools.

Never construct a tool, execute a command or include the hint in the query
sent to a provider. A matching tool still goes through the usual reranker.
"""

from dataclasses import dataclass
import re

from . import catalog, inputs
from .calibration import SettingError


# Keep both ends of a call edge distinct. A bare "called by" has no
# direction without its subject, so only match explicit constructions.
_PATTERNS = {
    "definition": (r"\b(?:definitions?|declarations?|defined|declared)\b|"
                   r"정의(?=된|부|를|가|는|로|나|와|및|도|랑|하고|[^\w]|$)|선언"),
    "callers": (r"\b(?:callers?|(?:who|what|which functions?) calls?|inbound calls?|"
                r"where (?:is|was) .{1,48} called|is (?:this|the) function called by)\b|"
                r"(?<!피)호출자|(?:을|를)\s*호출하는|호출(?:하는)?\s*(?:곳|위치)"),
    "callees": (r"\b(?:callees?|outgoing calls?|outbound calls?|"
                r"(?:functions?|methods?|symbols?) (?:that are )?called by \w+|"
                r"(?:which|what)(?: (?:functions?|methods?))? does .{1,48} call)\b|"
                r"피호출(?:자|함수)?|(?:가|이|에서)\s*호출하는|호출되는\s*함수"),
    "impact": r"\b(?:impact|blast radius|what breaks|affected by)\b|(?:변경|수정)\s*영향|영향\s*범위",
    "dependencies": r"\b(?:dependency|dependencies|depends on|imports?)\b|의존(?:성|관계|하는)|종속성",
}
_CODE_CONTEXT = (r"\b(?:source code|codebase|functions?|"
                 r"(?:this|that|the|java|python|typescript|c\+\+|code) (?:class|methods?|symbols?|modules?))\b|"
                 r"함수|클래스|메서드|(?:이|코드)\s*(?:심볼|모듈)|소스\s*코드|코드베이스")
_KEY_ERROR = "a map of code intents to catalog names with optional revision metadata"
_REVISION = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", re.I)


@dataclass(frozen=True)
class Mapping:
    tools: dict
    freshness: str


def load_config(settings):
    raw = settings.get("code_search", False)
    if raw is False:
        return None
    if not isinstance(raw, dict) or raw.keys() - {"tools", "indexed_revision", "current_revision", "dirty"}:
        raise SettingError("code_search", _KEY_ERROR)
    tools = raw.get("tools")
    if (not isinstance(tools, dict) or not tools or tools.keys() - _PATTERNS.keys() - {"explore"}
            or any(not isinstance(v, str) or not catalog.IDENTIFIER.fullmatch(v)
                   or inputs.private_tool_name(v) for v in tools.values())):
        raise SettingError("code_search", _KEY_ERROR)
    for field in ("indexed_revision", "current_revision"):
        if field in raw and (not isinstance(raw[field], str) or not _REVISION.fullmatch(raw[field])):
            raise SettingError("code_search", _KEY_ERROR)
    if "dirty" in raw and type(raw["dirty"]) is not bool:
        raise SettingError("code_search", _KEY_ERROR)
    both = "indexed_revision" in raw and "current_revision" in raw
    stale = raw.get("dirty") or (both and raw["indexed_revision"].lower() != raw["current_revision"].lower())
    freshness = "stale" if stale else "aligned" if both and raw.get("dirty") is False else "unknown"
    return Mapping(dict(tools), freshness)


def match(item, mapping, records):
    """One unambiguous positive hint. Only consider entries left after lint."""
    if mapping is None or not records or item.selected:
        return None
    command = re.sub(r"피\s+호출", "피호출", item.command)
    # In "함수 호출자 말고 정의" the general negation window covers 함수
    # as well as 호출자. Keep the subject locally, still negate each intent.
    subject = re.search(r"함수(?:의)?\s*(?:피?호출|선언|정의|변경|영향|의존)", command)
    # A bare "code" may be a postal, airport or order code.
    if not subject and not inputs.requested(command, _CODE_CONTEXT):
        return None
    intents = [kind for kind, pattern in _PATTERNS.items() if inputs.requested(command, pattern)]
    # Preserve explicitly named tools even when the route starts with a decision.
    if len(intents) != 1 or catalog.match_exact_names(item.command, records):
        return None
    kind = intents[0]
    for key in (kind, "explore"):
        name = mapping.tools.get(key)
        if name in records:
            return kind, name
    return None


def note(hint, mapping):
    freshness = {
        "stale": "index may be stale, check working files",
        "aligned": "host reports matching revisions and a clean tree",
        "unknown": "index freshness unknown",
    }
    return f" | Local code intent: {hint[0]} ({freshness[mapping.freshness]})."
