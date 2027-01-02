"""Build the smallest external input for a submission with Unicode hardening and 3-tier sanitization."""

from bisect import bisect_right
from dataclasses import dataclass
import re
import unicodedata


# These public descriptors may leave the machine. Matching text itself stays local.
SIGNALS = {
    "find tools or information": r"찾|조회|검색|도구|스킬|\b(find|look up|lookup|search|tools?|skills?|mcp)\b",
    "compare or rank candidates": r"후보|재정렬|리랭|비교|\b(rerank|rank|candidates?|compare)\b",
    "calendar or meetings": r"회의|캘린더|일정|\b(meetings?|schedule|calendar)\b",
    "tomorrow": r"내일|\btomorrow\b",
    "morning": r"오전|아침|\bmorning\b",
    "orders or stock": r"발주|주문|재고|\b(orders?|stock|inventory)\b",
    "shipping or delivery": r"배송|납기|납품|\b(delivery|shipping|shipment)\b",
    "billing or payment": r"청구|결제|환불|\b(billing|payment|refund)\b",
    "vault notes or inbox": r"인박스|메모|노트|옵시디언|볼트|\b(vault|inbox|notes?|obsidian)\b",
    "source or evidence": r"출처|근거|\b(evidence|sources?|citations?)\b",
    "draft or rewrite": r"작성|공지|초안|편집|다듬|써\s*줘|번역|\b(write|draft|rewrite|edit|translate)\b",
    "code or tests": r"코드|구현|버그|테스트|함수|\b(code|coding|implement|bug|tests?|function|refactor)\b",
    "explain or summarize": r"설명|요약|차이|\b(explain|summari[sz]e|difference)\b",
    "classification or tagging": r"분류|태깅|태그|\b(classify|classification|tags?|tagging)\b",
    "binary judgment": r"예\s*[/·]\s*아니오|참\s*[/·]\s*거짓|\b(yes/no|true/false|noul)\b",
    "rubric score": r"명확도|채점|점수|\b(score|scoring|rubric|clarity)\b",
    "greeting or conversation": r"안녕|반가|\b(hello|hi|hey)\b",
}
EXCERPT = re.compile(r"<route-input>(.*?)</route-input>", re.S | re.I)

# Linear, non-overlapping English street address pattern (immune to ReDoS).
_EN_STREET = r"\d+[ \t]+[A-Za-z]+(?:[ \t]+[A-Za-z]+){0,6}[ \t]+(?:Street|Road|Avenue|Boulevard)\b"

# High-risk secrets and regulated identifiers are always hard-blocked, never redacted-and-sent.
SECRET_HARD_BLOCK = re.compile(
    r"-----BEGIN|(?:sk|gh[pousr]|github_pat|AIza|AKIA|ASIA)[_-]?[a-zA-Z0-9_-]{12,}"
    r"|[A-Za-z0-9_+/=-]{30,}"
    r"|(?:api[_ -]?key|access[_ -]?token|authorization|password|secret|bearer|비밀번호|주민등록)\s*[:=： ]"
    r"|(?<!\d)\d{6}[-\s]{0,3}[1-8]\d{6}(?!\d)",
    re.I,
)

# Combined private-content detector used by default fail-closed mode and post-redaction checks.
PRIVATE = re.compile(
    r"-----BEGIN|(?:sk|gh[pousr]|github_pat|AIza|AKIA|ASIA)[_-]?[a-zA-Z0-9_-]{12,}"
    r"|[A-Za-z0-9_+/=-]{30,}|https?://\S*[?@]|[\w.+-]+@[\w.-]+\.\w+"
    r"|(?:\+?\d[\d(). -]{6,}\d)|(?:api[_ -]?key|access[_ -]?token|authorization|password|secret|bearer|비밀번호|주민등록|연락처|주소)\s*[:=： ]"
    r"|(?:[A-Za-z]:\\|/(?:home|Users|etc)/)|(?:[가-힣]+(?:특별시|광역시|자치도|로|길)\s*\d)"
    r"|" + _EN_STREET,
    re.I,
)

# Selected text only (<route-input> with allow_selected_text). Labels and catalog
# entries are validated without these rules, so configurations that validated
# before keep validating. A match hard-blocks the selected text like the rules above.
#
# Token formats from the default rules of gitleaks (MIT License, Copyright (c) 2019
# Zachary Rice; config/gitleaks.toml, minVersion v8.25.0, read 2026-12-14), kept to the
# formats that can be shorter than the 30-character run above. Lengths and alphabets
# follow gitleaks; RE2's ASCII \w is spelled out, and the Square rule's closing
# delimiter list is replaced by "no further token character".
_GITLEAKS_RULES = (
    ("gitlab-cicd-job-token", r"glcbt-[0-9A-Za-z]{1,5}_[0-9A-Za-z_-]{20}"),
    ("gitlab-deploy-token", r"gldt-[0-9A-Za-z_-]{20}"),
    ("gitlab-feature-flag-client-token", r"glffct-[0-9A-Za-z_-]{20}"),
    ("gitlab-feed-token", r"glft-[0-9A-Za-z_-]{20}"),
    ("gitlab-pat", r"glpat-[0-9A-Za-z_-]{20}"),
    ("gitlab-rrt", r"GR1348941[0-9A-Za-z_-]{20}"),
    ("gitlab-runner-authentication-token", r"glrt-[0-9A-Za-z_-]{20}"),
    ("gitlab-scim-token", r"glsoat-[0-9A-Za-z_-]{20}"),
    ("square-access-token", r"(?<![0-9A-Za-z_])(?:EAAA|sq0atp-)[0-9A-Za-z_-]{22,60}(?![0-9A-Za-z_-])"),
)
_SELECTED_TOKENS = re.compile("|".join(pattern for _, pattern in _GITLEAKS_RULES))
# Password keywords SECRET_HARD_BLOCK lacks. Unlike its keyword rule, a plain space is
# not a separator: "pwd 명령" or "비번 바꾸는 법" stays selectable, "pwd=..." or
# "비번: ..." does not. A letter, digit or '/' before passwd/pwd means another word or
# a path such as /etc/passwd.
_SELECTED_KEYWORDS = re.compile(r"(?<![A-Za-z0-9/])(?:passwd|pwd)\s*[:=]|(?:비번|패스워드)\s*[:=]", re.I)
# user:password@ after "://" in any scheme except http(s), whose URLs are already
# caught or redacted as a whole. The user part may be empty (redis://:password@host).
# The idea of detect-secrets' BasicAuthDetector (Apache-2.0); no text was copied.
# Bounded classes without whitespace, ':', '/' and '@' keep it linear.
_URI_CREDENTIALS = re.compile(r"(?<!http)(?<!https)://[^\s:/@]{0,256}:[^\s:/@]{1,256}@", re.I)


# A word that announces a secret together with a value behind it: "비밀번호는 Abc123! 입니다", "암호: 무지개",
# "PW: x", "my password is hunter2". After ":" or "=" anything counts as the value. After a particle, "is" or a
# space it must look like one: four or more characters with a digit, a symbol or, in a Korean sentence, Latin
# letters. So "비밀번호를 바꾸고 싶어요", "비밀번호 10자리" and "password reset" are only mentions.
_SECRET_WORD = (r"(?:비밀\s?번호|비번|패스워드|암호|핀\s?번호|인증\s?키|(?:api|액세스|access|시크릿|secret)[ _-]?(?:키|토큰)"
                r"|(?<![A-Za-z0-9/])(?:password|passwd|passcode|pass\s?phrase|pwd|pw|pin|(?:api|access|secret)[ _-]?(?:key|token))"
                r"(?![A-Za-z0-9]))")
_COUNTED = r"\d+\s?(?:자|번|회|개|일|분|초|시|년|월|글자|단계|차|명|건|원|%|characters?|digits?|days?|times?)"
_SECRET_VALUE = re.compile(
    _SECRET_WORD + r"(?:\s?(?:는|은|가|이|를|을|로|으로))?\s*(?:[:=]\s*\S"
    r"|(?:\s(?:is|was)\s+|\s+|(?<=[는은가이를을로]))(?!" + _COUNTED + r")"
    r"(?=\S{0,60}[0-9!@#$%^&*])(?=\S{4})[!-~]{3})"
    r"|" + _SECRET_WORD + r"(?:는|은)\s+(?=[!-~]{4})(?=\S{0,40}[A-Za-z])[!-~]{4,64}\s?(?:입니다|이에요|예요|이야|야|임)"
    # A one-time code: the digits stand close behind the word.
    r"|(?:인증\s?(?:번호|코드)|확인\s?코드|일회용\s?(?:번호|비밀번호)|\botp\b|(?:verification|security|one[- ]time|login)\s+code)"
    r"[^0-9\n]{0,8}(?<![0-9])[0-9](?:[ -]?[0-9]){3,7}(?![0-9])",
    re.I,
)


def has_secret_value(normalized: str) -> bool:
    """True when a password, key or one-time code stands in the text, not only the word for it."""
    return bool(_SECRET_VALUE.search(normalized))


def _selected_secret(normalized: str) -> bool:
    return bool(_SELECTED_TOKENS.search(normalized) or _SELECTED_KEYWORDS.search(normalized)
                or _URI_CREDENTIALS.search(normalized) or has_secret_value(normalized))


# Redactable contextual PII patterns for opt-in Minim 3-tier sanitization (keep / abstract / prune).
_PII_REDACTORS = (
    (re.compile(r"https?://\S*[?@]\S*", re.I), "<URL>"),
    (re.compile(r"[\w.+-]+@[\w.-]+\.\w+", re.I), "<EMAIL>"),
    (re.compile(r"(?:[A-Za-z]:\\[^\s\"'<>|]+|/(?:home|Users|etc)/[^\s\"'<>|]+)", re.I), "<PATH>"),
    (re.compile(r"(?:연락처|주소)\s*[:=： ][^\n,;]+", re.I), "<CONTACT>"),
    (re.compile(r"(?:[가-힣]+(?:특별시|광역시|자치도|로|길)\s*\d[^\n,;]*)", re.I), "<ADDRESS>"),
    (re.compile(_EN_STREET + r"[^\n,;]*", re.I), "<ADDRESS>"),
    (re.compile(r"\+?\d[\d(). -]{6,}\d"), "<PHONE>"),
)

_CARD_CANDIDATE = re.compile(r"(?<!\d)(?:\d(?:[ \t./-]|\r?\n)?){13,19}(?!\d)")
_EN_NEG_PREFIX = re.compile(
    r"(?:^|[\s,;.(])(?:don['’]?t|do\s+not|never|no|not\s+to|without|skip|avoid)\s+"
    r"(?:(?!(?:and|but|just|instead|then|rather)\b)\w+\s+){0,2}$",
    re.I,
)
_KO_NEG_SUFFIX = re.compile(r"^[가-힣\s]{0,6}(?:하지\s*말|하지\s*마|짜지\s*말|짜지\s*마|말고|않고|없이|제외|빼고|안\s*해도|안\s*할)")
_DELIM_SPOOF = re.compile(r"</?\s*route-input\b", re.I)
_DELIM_TAG = re.compile(r"</?\s*route-input\s*>", re.I)

# Default_Ignorable_Code_Point, one entry per line of DerivedCoreProperties-18.0.0.txt
# (Unicode 18.0.0, 2026-08-07; 4,174 code points). UTS #39 Revision 34 removes these
# characters in internalSkeleton (section 4). Python's unicodedata does not expose the
# property. The set contains every range the v0.8.0 list named by hand (soft hyphen,
# CGJ, Hangul fillers, Mongolian FVS 1-3 and MVS, zero-width and BiDi controls,
# variation selectors, tag characters). Beyond that list and gc=Cf it adds U+17B4..U+17B5,
# U+180F and reserved code points (U+2065, U+FFF0..U+FFF8, U+E0080..U+E00FF,
# U+E01F0..U+E0FFF). U+2800 BRAILLE PATTERN BLANK is not in the set.
_DEFAULT_IGNORABLE = (
    (0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x115F, 0x1160),
    (0x17B4, 0x17B5), (0x180B, 0x180D), (0x180E, 0x180E), (0x180F, 0x180F),
    (0x200B, 0x200F), (0x202A, 0x202E), (0x2060, 0x2064), (0x2065, 0x2065),
    (0x2066, 0x206F), (0x3164, 0x3164), (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF),
    (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8), (0x1BCA0, 0x1BCA3), (0x1D173, 0x1D17A),
    (0xE0000, 0xE0000), (0xE0001, 0xE0001), (0xE0002, 0xE001F), (0xE0020, 0xE007F),
    (0xE0080, 0xE00FF), (0xE0100, 0xE01EF), (0xE01F0, 0xE0FFF),
)
_DEFAULT_IGNORABLE_STARTS = tuple(low for low, _ in _DEFAULT_IGNORABLE)
_MAX_RAW_EXCERPT = 4096
# UTS #39 Revision 34, section 5.4 (Optional Detection): forbid more than four
# nonspacing marks (gc=Mn or gc=Me) in a row and sequences of the same nonspacing mark.
_MAX_NONSPACING_RUN = 4


def _is_default_ignorable(cp: int) -> bool:
    idx = bisect_right(_DEFAULT_IGNORABLE_STARTS, cp) - 1
    return idx >= 0 and cp <= _DEFAULT_IGNORABLE[idx][1]


def _is_stealth_or_control(ch: str) -> bool:
    if ch in "\t\r\n":
        return False
    cp = ord(ch)
    if cp < 0x00AD:
        # Below the soft hyphen only C0 controls, DEL and C1 controls can match.
        return cp < 0x20 or 0x7F <= cp <= 0x9F
    return unicodedata.category(ch) in ("Cf", "Cc") or _is_default_ignorable(cp)


def has_stealth_unicode(text: str) -> bool:
    """Detect Cf/Cc controls (incl. DEL/C1) and Default_Ignorable_Code_Point characters.

    The second group covers BiDi controls, variation selectors, CGJ, Hangul fillers,
    tag characters and the reserved ignorable ranges (Unicode 18.0 table above).
    """
    return any(_is_stealth_or_control(ch) for ch in text)


def normalize_for_scan(text: str) -> str:
    """NFKC-normalize and strip Cf/Cc and Default_Ignorable_Code_Point characters before security scanning."""
    return "".join(ch for ch in unicodedata.normalize("NFKC", text) if not _is_stealth_or_control(ch))


def _unusual_selected_unicode(text: str) -> bool:
    """Selected text only: unassigned code points or unlikely nonspacing-mark sequences.

    gc=Cn is read from this interpreter's Unicode tables (Python 3.10 ships 13.0), so a
    character newer than those tables counts as unassigned. Marks are counted on the NFD
    form, so a precomposed letter cannot hide a repeated mark. Hangul syllables and jamo
    are not marks. Labels and catalog entries are not checked here.
    """
    run = 0
    previous = ""
    for ch in unicodedata.normalize("NFD", text):
        category = unicodedata.category(ch)
        if category == "Cn":
            return True
        if category in ("Mn", "Me"):
            run += 1
            if run > _MAX_NONSPACING_RUN or ch == previous:
                return True
            previous = ch
        else:
            run = 0
            previous = ""
    return False


def script_class(text: str) -> str:
    """Coarse writing-system class of a prompt: "hangul", "latin", "mixed" or "other".

    Recorded only in opt-in local telemetry so escalation rates can be compared
    across language groups. Hossen et al. (arXiv:2610.23249) report that routing
    on one global confidence threshold escalates some languages far more often
    than others. No text, token or count leaves this function.
    """
    hangul = latin = 0
    for ch in _DELIM_TAG.sub(" ", text[:8192]):
        cp = ord(ch)
        if 0xAC00 <= cp <= 0xD7A3 or 0x1100 <= cp <= 0x11FF or 0x3130 <= cp <= 0x318F:
            hangul += 1
        elif ch.isascii() and ch.isalpha():
            latin += 1
    if not hangul and not latin:
        return "other"
    # Hangul syllables carry roughly a word part each; weigh them against Latin letters.
    weighted = hangul * 2
    if hangul and latin and min(weighted, latin) * 4 >= max(weighted, latin):
        return "mixed"
    return "hangul" if weighted >= latin else "latin"


def _has_luhn_card(text: str) -> bool:
    for match in _CARD_CANDIDATE.finditer(text):
        digits = [int(c) for c in match.group(0) if c.isdigit()]
        if not 13 <= len(digits) <= 19:
            continue
        total = 0
        parity = len(digits) % 2
        for idx, digit in enumerate(digits):
            if idx % 2 == parity:
                digit *= 2
                if digit > 9:
                    digit -= 9
            total += digit
        if total % 10 == 0:
            return True
    return False


def contains_private(text: str, *, selected_text: bool = False) -> bool:
    """True when text contains stealth/control Unicode, secrets, RRN, Luhn cards, or PII.

    selected_text=True adds the checks kept for <route-input> text: the extra token,
    keyword and URI-credential rules, unassigned code points and nonspacing-mark runs.
    Labels and catalog entries are validated with the default, so a configuration that
    validated before still validates unless it contains a Default_Ignorable character.
    """
    if has_stealth_unicode(text) or (selected_text and _unusual_selected_unicode(text)):
        return True
    normalized = normalize_for_scan(text)
    if selected_text and _selected_secret(normalized):
        return True
    return bool(SECRET_HARD_BLOCK.search(normalized) or PRIVATE.search(normalized) or _has_luhn_card(normalized))


# A tool name made of plain words, such as mcp__github__pull_request_read. Each word is lowercase,
# UPPERCASE, Capitalized or camelCase and ends in at most two digits. Random keys mix case and digits.
_NAME_WORD = re.compile(r"(?:[A-Z]?[a-z]+(?:[A-Z][a-z]+)*|[A-Z]+)[0-9]{0,2}")
_MAX_NAME_WORD = 20
_KEY_PREFIX = re.compile(r"(?:^|[._:/-])(?:sk|gh[pousr]|github_pat|AIza|AKIA|ASIA)(?=[_-])", re.I)


def private_tool_name(name: str) -> bool:
    """contains_private for a tool name, which may be a long run of words joined by "_" or "-".

    The run rule of SECRET_HARD_BLOCK takes any 30 letters, digits, "_" and "-" in a row for a key, and
    MCP tool names often have more. Only a name whose words all look like words is checked again word by
    word. Every other name keeps the full check, and so does all other text.
    """
    if not contains_private(name):
        return False
    words = [word for word in re.split(r"[._:/-]+", name) if word]
    if (len(words) < 2 or _KEY_PREFIX.search(name)
            or any(len(word) > _MAX_NAME_WORD or not _NAME_WORD.fullmatch(word) for word in words)):
        return True
    return contains_private(re.sub(r"[_-]+", ".", name))


def _is_negated(text: str, start: int, end: int) -> bool:
    before = text[max(0, start - 28):start]
    if _EN_NEG_PREFIX.search(before):
        return True
    after = text[end:min(len(text), end + 20)]
    if _KO_NEG_SUFFIX.search(after):
        return True
    return False


def requested(command: str, pattern: str) -> bool:
    """Apply the same negation check to intent descriptors and routing controls."""
    return any(not _is_negated(command, match.start(), match.end())
               for match in re.finditer(pattern, command, re.I))


def _match_signals(command: str) -> frozenset:
    return frozenset(label for label, pattern in SIGNALS.items() if requested(command, pattern))


def sanitize_excerpt_text(text: str) -> tuple[str | None, bool]:
    """Minim 3-tier sanitization: hard-block secrets/stealth Unicode, abstract PII spans, verify clean.

    Used only for selected text, so the selected-text checks of contains_private apply.
    """
    if len(text) > _MAX_RAW_EXCERPT or has_stealth_unicode(text) or _unusual_selected_unicode(text):
        return None, False
    normalized = normalize_for_scan(text).strip()
    if not 0 < len(normalized) <= 1600 or _DELIM_SPOOF.search(normalized):
        return None, False
    if SECRET_HARD_BLOCK.search(normalized) or _selected_secret(normalized) or _has_luhn_card(normalized):
        return None, False
    redacted = normalized
    changed = False
    for pattern, placeholder in _PII_REDACTORS:
        updated = pattern.sub(placeholder, redacted)
        if updated != redacted:
            changed = True
            redacted = updated
    if (not 0 < len(redacted) <= 1600 or SECRET_HARD_BLOCK.search(redacted) or _selected_secret(redacted)
            or PRIVATE.search(redacted) or _has_luhn_card(redacted)):
        return None, False
    return redacted, changed


@dataclass(frozen=True)
class Input:
    command: str
    state: str
    signals: frozenset
    selected: bool
    short: bool
    sanitized: bool = False


def prepare(prompt, *, allow_excerpt=False, sanitize_excerpt=False):
    limited = prompt[:32768]
    parts = EXCERPT.findall(limited)
    # Keep in-band route controls outside excerpts. Private input only contributes
    # descriptors from the finite vocabulary; no substring from it is emitted.
    command = normalize_for_scan(EXCERPT.sub(" ", limited)).casefold()
    signals = _match_signals(command)
    if allow_excerpt and len(parts) == 1:
        raw_part = parts[0]
        if len(raw_part) <= _MAX_RAW_EXCERPT and not has_stealth_unicode(raw_part):
            norm_part = normalize_for_scan(raw_part)
            stripped = raw_part.strip()
            if (0 < len(stripped) <= 1600
                    and not _DELIM_SPOOF.search(norm_part)
                    and not contains_private(stripped, selected_text=True)):
                return Input(command, stripped, signals, True, len(stripped) <= 1600, False)
            if sanitize_excerpt:
                redacted, was_sanitized = sanitize_excerpt_text(raw_part)
                if redacted is not None:
                    return Input(command, redacted, signals, True, len(redacted) <= 1600, was_sanitized)
    state = "Local intent descriptors: " + (", ".join(sorted(signals)) or "unspecified user request")
    return Input(command, state, signals, False, len(prompt) <= 1600, False)
