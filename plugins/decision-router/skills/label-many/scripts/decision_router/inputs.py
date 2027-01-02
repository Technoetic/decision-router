"""Build the smallest external input for a submission with Unicode hardening and 3-tier sanitization."""

from bisect import bisect_right
from dataclasses import dataclass
from functools import lru_cache
import re
import unicodedata


# The group names are public and may leave the machine. Matching text itself stays local.
#
# Each group lists its marker words. A word with wrong readings is a tuple: the word first, then the phrases
# in which it means something else. An occurrence inside such a phrase does not count; another one still does.
# Notation: lower case; a space stands for zero to three blanks (one to three between two Latin letters);
# (a|b), [0-9] and lookarounds are regular expressions. A Latin word must stand alone, but a Korean particle
# may follow it ("bug를"). Korean words may stand inside a longer word ("주간회의"). Every word has a sentence
# in tests/test_markers.py and an example in eval/dataset.json; both fail when one is missing.
SIGNALS = {
    "find tools or information": (
        ("찾", "찾아(왔|갔|뵙|뵐|오시|가시)"),                       # to visit
        ("조회", "조회 수(?!행)", "(상|노)조회"),                     # view count, mutual aid society
        ("검색", "검색(창|어| 엔진)"),                                # a search box as the subject
        ("도구", "(필기|청소|조리)도구", "[가-힣]도구(간|축|역)"),     # pens, brooms; 온도 구간, 제도 구축
        "스킬", "find", "look up", "lookup",
        ("search", "search (bar|box|button|engine)"),
        "tool", "tools", "skill", "skills", "mcp"),
    "compare or rank candidates": (
        ("후보", "(대통령|대선|시장|국회의원) 후보", "(이|오|전|추)후보"),  # elections; 이후 보고
        "재정렬", "리랭",
        ("비교", "비교(적|과)", "(장|설|준|대|정)비교(육|체|환|사|실)"),   # relatively; 장비 교체
        "rerank", "rank", "candidate",
        ("candidates", "(presidential|mayoral) candidates"),
        "compare"),
    "calendar or meetings": (
        ("회의", "회의(적|감|론|주의)", "대회의(?!실)",               # scepticism; 대회+의, 사회+의
         "(협|학|위원|전시|음악|동호|국|(?<!학)교|(?<![회전])사|(?<![가-힣])기)회의"),
        "캘린더",
        ("일정", "일정(한|하게|하지|하고|량)", "일정 (금액|비율|기간|수준|부분|간격|온도|속도|크기)",  # constant, a certain
         "일정 시간 (이|동안|이상|마다)", "(파|메|매|통|단)일정"),        # 파일 정리
        "meeting", "meetings", "schedule", "calendar"),
    "tomorrow": (("내일", "(사|국|시|실)내일"), "tomorrow"),         # 사내 일정
    "morning": (
        ("오전", "디오전"),                                          # 오디오 전송
        ("아침", "좋은 아침", "아침 (밥|식사|메뉴)"),                 # a greeting, breakfast
        ("morning", "good morning")),
    "orders or stock": (
        ("발주", "(출|개|유)발주"),                                  # 개발 주기
        ("주문", "주문(을|를)? (외[우운웠워]|걸[었어])", "(음|거|입|광|민|우)주문", "(?<!어)제주문"),  # a spell; 입주 문의
        ("재고", "재고(해|하|할|한|용)", "재고의 여지",               # to reconsider, to measure
         "(치수|온도|길이|체온|혈압|무게|키)(를|을) 재고"),
        ("order", "in order", "in the (right|same|correct|wrong) order", "out of order",
         "(alphabetical|chronological|numerical|ascending|descending|reverse|random|sort) order",
         r"(?<!the\s)(?<!an\s)(?<!this\s)(?<!my\s)(?<!our\s)order by", "order of (magnitude|operations)"),
        ("orders", "orders of magnitude"),
        ("stock", "stock (photos?|images?|market|prices?|exchange)"),
        "inventory"),
    "shipping or delivery": (
        "배송", ("납기", "(미|수|반|완|체)납기"), ("납품", "(미|수|반|완|체)납품"),  # 미납 기간, 미납 품목
        ("delivery", "continuous delivery"), "shipping", "shipment", "shipments"),
    "billing or payment": (
        ("청구", "청구항", "(요|신)청구"),                           # a patent claim; 요청 구분
        ("결제", "(연|해|완)결제"),                                  # 연결 제한
        ("환불", "(교|전|변)환불가"),                                # 변환 불가
        "billing", "payment", "payments", "refund", "refunds"),
    "vault notes or inbox": (
        ("인박스", "(확|자)인박스"),                                 # 확인 박스
        ("메모", "메모리"),                                          # memory
        ("노트", "노트(북|패드|르담)", "키노트", "(갤럭시|릴리스|릴리즈|패치) 노트"),
        "옵시디언",
        ("볼트", "[0-9] 볼트", "(몇|킬로|밀리|썬더|우사인|육각|앵커) 볼트", "볼트(와|랑|하고|,|/|·)? 너트",  # volts, screws
         "너트(와|랑|하고|,|/|·)? 볼트", "볼트(가|를)? (조[이여인임]|풀[리려어렸]|헐거)"),
        ("vault", "(pole|bank) vault"),
        "inbox",
        ("note", "(please|sticky|release|bank) note", "note that"),
        ("notes", "(release|patch|musical|sticky|bank) notes"),
        "obsidian"),
    "source or evidence": (
        ("출처", "(제|지|매|대|수)출처"),                            # 매출처: a customer
        ("근거", "근거리", "당근거래"),                              # short range
        "evidence",
        ("source", "open[ -]source", "source (code|files?|control|tree)", "power source"),
        ("sources", "power sources"),
        "citation", "citations"),
    "draft or rewrite": (
        ("작성", "작성(자|일|된|한(?! (뒤|후|다음)))", "(조|(?<![공자수])동|제|창)작성"),  # the author; 동작 성공
        ("공지", "[가-힣]공지(능|식|표|도|원|역|연|점)"),              # 인공지능
        ("초안", "기초안", "최초안내"),
        ("편집", "편집(자|숍|샵|증|국)", "남편집"),
        "다듬",
        ("써 줘", "(힘|애|신경|마음|마스크|모자|안경|헬멧|안전모)(을|를)? 써 줘"),  # to take care, to wear
        ("써 주", "(힘|애|신경|마음|마스크|모자|안경|헬멧|안전모)(을|를)? 써 주"),
        ("써 줄", "(힘|애|신경|마음|마스크|모자|안경|헬멧|안전모)(을|를)? 써 줄"),
        ("번역", "번역(가|기|본)"),
        ("write", "read[ /-]write", "read (and|or) write", "write (access|permissions?|speed|lock)"),
        ("draft", "draft (beer|pick)"),
        "rewrite", ("edit", "edit (distance|button)"), "translate"),
    "code or tests": (
        ("코드", "(바|레|디스)코드", "qr 코드", "코드 진행",            # bar code, record, Discord, chords, cord
         "(큐알|드레스|색상|색|컬러|우편|국가|지역|공항|상품|품목|제품|자재|거래처|할인|쿠폰|초대|인증|기타|전원) 코드"),
        ("구현", "구현황"),                                          # 요구 현황
        ("버그", "(햄|저커|스필|블룸)버그"),
        ("테스트", "콘테스트", "(심리|성격|혈액) 테스트"),
        ("함수", "포함수", "함수율"),
        ("code", "(dress|zip|postal|area|country|colou?r|qr|bar|promo|discount|airport|morse) code"),
        "coding", "implement",
        ("bug", "(bed|stink) bug", "bug (bites?|spray)"),
        ("bugs", "(bed|stink) bugs"),
        ("test", "(blood|driving|drug|math|eye|pregnancy) test", "test drive"),
        ("tests", "(blood|driving|drug|math|eye|pregnancy) tests"),
        ("function", "(kidney|liver|brain|heart) function"),
        "functions", "refactor"),
    "explain or summarize": (
        ("설명", "설명(서|회)"),                                     # a manual, a briefing session
        ("요약", "(중|필|주)요약(속|품|관|물)"),                      # 중요 약속
        ("차이", "차이(나타운|코프스키)", "[가-힣0-9]차이(다|고|며)"),   # 자동차이고
        "explain", "summarize", "summarise",
        ("difference", "(make|makes|made) a difference"),
        "differences"),
    "classification or tagging": (
        "분류", "태깅",
        ("태그", "(html|xml|git|a|p|div|img|script) 태그", "> 태그", "(깃|닫는|여는|가격) 태그",  # markup, git, prices
         "태그(가|를)? (안 )?닫", "(스태그|태그호이어)"),
        "classify", "classification",
        ("tag", "(html|xml|git|div|script|closing|opening|price|name) tag"),
        ("tags", "(html|xml|git|div|script|closing|opening|price|name) tags"),
        "tagging"),
    "binary judgment": ("예 [/·] 아니오", "참 [/·] 거짓", "yes/no", "true/false", "noul"),
    "rubric score": (
        "명확도", "채점",
        ("점수", "(지|맹|매)점수", "(경기|게임|신용|토익) 점수"),        # number of shops; games, credit
        ("score", "(credit|game|final|film) score"),
        "scoring", "rubric", "clarity"),
    "greeting or conversation": (
        ("안녕", "안녕과"),                                          # well-being
        ("반가", "(일|절|동)반가", "반가(격|량|부좌)"),                # 일반 가정, half price
        ("hello", "hello (world|kitty)"),
        ("hi", "hi-(fi|res)"),
        "hey"),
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
# "do not search", "without the tests", "instead of a draft": up to two words may stand between the refusal and
# the marker. "don't forget to", "don't understand the", "without delay" and "no longer" refuse nothing, and
# "there is no order" only tells what is missing.
_EN_NEG_PREFIX = re.compile(
    r"(?<![\w'’-])(?:don['’]?t|do\s+not|never|no\s+need|not\s+to|without|skip|avoid|instead\s+of|rather\s+than"
    r"|(?<!there\s)(?<!there\sis\s)(?<!there['’]s\s)(?<!there\s(?:are|was)\s)(?<!there\swere\s)no)\s+"
    r"(?:(?!(?:and|but|just|instead|then|rather|forget|hesitate|hesitation|delay|ado|fail|know|understand|see|think|longer|matter"
    r"|have(?!\s+to))\b)\w+\s+){0,2}$",
    re.I,
)
# "-지 마", "-지 말고", "-지 않아도". "잊지 마" and "건너뛰지 마" ask for the thing, "까지 말고" is no verb, and
# "-지 않아도 되나요" is a question.
_KO_DO_NOT = (r"(?<!잊)(?<!놓치)(?<!뜨리)(?<!트리)(?<![까빼]먹)(?<!건너뛰)(?<!미루)(?<!생략하)(?<!멈추)(?<!까)지\s{0,3}[는도를]?\s{0,3}"
              r"(?:마(?![가-힣])|마[세라십시요]|말[고아라자기]"
              r"|않(?:아도(?!\s{0,3}(?:되나|되냐|되니(?!까)|되는\s?[지거건]|될까|될지|됩니까))|고))")
# After a noun marker: a bare noun and an object may come first ("회의 일정을 잡지 마", "코드 리뷰 말고"), but no
# word that ends a clause or describes the next noun ("검색하고 지우지 마", "작성한 글은 지우지 마"). "요약만 하지
# 말고" means "not only".
_KO_NEG_NOUN = re.compile(
    r"['\"’”)\]]?(?![가-힣\s]{0,7}(?:문제|빠짐|틀림|실수|오류|상관)\s?없이)"
    r"(?:\s{0,3}[가-힣]{1,4}(?<![를을에서고며면한된은는이가만로해줘요뒤후])\s{1,3}|\s{1,3})?"
    r"(?:[가-힣]{1,5}(?<![에서고며면한된해줘요뒤후]))?"
    r"(?:(?<![이가만])\s{0,3}[가-힣]{0,5}" + _KO_DO_NOT +
    r"|\s{0,3}(?:하는\s?[것거]\s?)?(?:말고|빼고|제외|없이|아니라|아니고|필요\s?[가는]?\s?없|안\s?(?:해도|할))"
    r"|할\s?필요\s?[가는]?\s?없)")
# After a verb marker ("찾지 마", "찾아 주지 마", "찾을 필요 없어") the refusal must belong to that verb.
_KO_VERB = re.compile(r"(?:찾|다듬|써\s{0,3}[줘주줄])$")
_KO_NEG_VERB = re.compile(
    r"(?:[아어]\s{1,3})?[가-힣]{0,4}" + _KO_DO_NOT +
    r"|(?:기|는\s?[것거])\s{0,3}말고|을\s?필요\s?[가는]?\s?없")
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
    if _EN_NEG_PREFIX.search(text, max(0, start - 40), start):
        return True
    suffix = _KO_NEG_VERB if _KO_VERB.search(text, max(0, end - 6), end) else _KO_NEG_NOUN
    return bool(suffix.match(text, end, end + 28))


def requested(command: str, pattern: str) -> bool:
    """Apply the same negation check to intent descriptors and routing controls."""
    return any(not _is_negated(command, match.start(), match.end())
               for match in re.finditer(pattern, command, re.I))


_LATIN = r"[^\W가-힣]"  # A Hangul syllable is a word character too, so \b does not end "bug" in "bug를".


def _marker_regex(phrase: str) -> str:
    """One word or phrase of SIGNALS in the notation described there."""
    body = re.sub(r"(?<=[a-z]) (?=[a-z])", r"\\s{1,3}", phrase).replace(" ", r"\s{0,3}")
    return ((rf"(?<!{_LATIN})" if re.match(r"\(?[a-z]", phrase) else "") + body
            + (rf"(?!{_LATIN})" if re.search(r"[a-z][)?]*$", phrase) else ""))


@lru_cache(maxsize=None)
def _marker_pattern(entry) -> re.Pattern:
    """Wrong readings come first and are skipped; the group "word" is the word itself."""
    word, *wrong = (entry,) if isinstance(entry, str) else entry
    return re.compile("|".join([f"(?:{_marker_regex(phrase)})" for phrase in wrong] + [f"(?P<word>{_marker_regex(word)})"]))


def marker_words() -> dict:
    """The marker words of every group, without their wrong readings."""
    return {label: tuple(entry if isinstance(entry, str) else entry[0] for entry in entries)
            for label, entries in SIGNALS.items()}


def marker_requested(command: str, entry) -> bool:
    """True when this entry of SIGNALS stands in a casefolded command, rightly read and not refused."""
    word = entry if isinstance(entry, str) else entry[0]
    # Most words are absent. Their patterns need not be compiled.
    if not all(part in command for part in word.split(" ") if part.isalpha()):
        return False
    return any(match["word"] and not _is_negated(command, match.start(), match.end())
               for match in _marker_pattern(entry).finditer(command))


def _match_signals(command: str) -> frozenset:
    return frozenset(label for label, entries in SIGNALS.items()
                     if any(marker_requested(command, entry) for entry in entries))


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
