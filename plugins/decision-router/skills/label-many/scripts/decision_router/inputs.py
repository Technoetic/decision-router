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


# Passwords, keys and codes that are given, not only mentioned. What stands next to the word decides: "비밀번호는 무지개떡입니다",
# "my pw is sunshine" and "482913 인증번호입니다" give one, "비밀번호는 필수입니다", "the password is wrong" and "인증번호를 3번
# 보냈는데" do not. docs/hook-details.md lists the forms. tests/test_secret_sentences.py has sentences of both sorts.
# "암호화폐", "passwords", "/etc/passwd" and "your zip code" are other words.
_ANNOUNCED = re.compile(
    r"(?P<code>인증\s?번호|(?:인증|확인|보안)\s?코드|일회용\s?(?:비밀\s?)?번호|(?<![a-z])otp(?![a-z])"
    r"|(?:verification|security|one[- ]time|log-?in|auth(?:entication)?|confirmation|access|sms|[2m]fa|two[- ]factor)\s(?:pass)?code"
    r"(?![a-z])"
    r"|your\s(?:(?!area|booking|coupon|discount|error|order|post|promo|tracking|zip)\w{1,20}\s)?code(?=\sis\s|:))"
    r"|(?P<card>(?<![a-z])cv[cv]2?(?![a-z]))"
    r"|(?P<key>인증\s?키|(?:api|액세스|access|시크릿|secret)[ _-]?(?:키|토큰|key|token)(?![a-z])|secret(?=['\"]?\s?[:=])"
    r"|토큰|(?<![a-z])(?:token|(?-i:[Pp]ass)(?=\s?[:=]))(?![a-z]))"
    r"|(?P<password>비밀\s?번호|비번|패스워드|패스코드|암호(?![화학문명])|핀\s?번호|(?<=my\s)pass(?=\sis\s)"
    r"|(?<!(?<!id)(?<!디)/)(?:password|passwd|pass\s?code|pass\s?phrase|(?<![a-z0-9])(?:pwd|pw|pin(?:\s?(?:번호|code|number))?))"
    r"(?![a-z0-9]))"
    r"|(?P<login>아이디|계정|로그인|접속|(?<![a-z0-9])(?:id|login|account|credentials|user(?:\s?name)?)(?![a-z0-9]))",
    re.I,
)
# What may follow a value: "1234입니다", "qwer1234라고", "hunter2.", "sunshine으로 바꿨어요". "안보이고" and "안보였어요" are verbs.
_QUOTE = "'\"“”‘’`"
_IS = (r"[" + _QUOTE + r")\]]{0,2}\s?(?:번\s?)?(?:입니다|이?[에예]요|이었[어습]|인데|이라[고는서]|이래요?"
       r"|(?<![보쓰쌓높줄속섞꼬먹붙직빡되])(?:이고|이며|이거든|였[어습]))")
_COPULA = re.compile(_IS + r"|[" + _QUOTE + r")\]]{0,2}\s?(?:(?:이야|야|임|이다)(?![가-힣])|라고|래요?|이[죠지]|맞[나죠아습])")
_END = re.compile(r"[" + _QUOTE + r")\]]{0,2}\s*(?:[.,!;)\]~]|$|\n|(?:and|but)\b)", re.I)
_CHANGED = re.compile(r"[" + _QUOTE + r"]?\s?(?:으로|로)\s?(?:(?:다시|새로|임시로)\s)?"
                      r"(?:바꾸|바꿔|바꿨|변경|재?설정|초기화|지정|정했|정해|했|해\s?[놨두뒀]|리셋|등록)")
# What makes it something else: an amount, a place, an example, a year, the name of something.
_COUNTER = r"(?:글?자|번|회|개|가지|종|일|주간|달|년|월|시간?|분|초|단계|차|명|건|[억천만]|원|인[당분용]|위|배|줄|대|점|층|장|쪽|호|살|세|%)"
_COUNTED = re.compile(
    r"[-+~]?\d*" + _COUNTER + r"(?!요)"
    r"|\s(?!시간\s?(?:초과|만료|제한))" + _COUNTER + r"(?:리|째|간|[은는이가을를로에의도만씩]|으로|이상|이하|까지|부터|정도|쯤){0,2}(?![가-힣])"
    r"|[-+~]?\d*[- ]?(?:bits?|bytes?|steps?|char\w*|digits?|letters?|words?|days?|weeks?|months?|years?|hours?|min\w*|sec\w*|ms|times?"
    r"|tries|attempts?|users?|factors?|million|billion|percent|th|[kmg]b?|px)(?![a-z])", re.I)
# An example is no value: "1234 같은 쉬운 비밀번호". A word like 오류 behind it changes nothing: "rainbow7 오류 나요".
_LIKE = re.compile(r"[" + _QUOTE + r"]?\s?(?:같은|처럼)\s?(?:쉬운|쉽|간단|단순|뻔한|흔한|약한|연속|반복|너무|아주)")
_EXAMPLE = re.compile(r"(?:최악의|가장\s\S{1,6}\s|흔한|흔히|worst|(?:most|very)\s(?:common|used|popular))[^.!?\n]{0,30}$", re.I)
_YEAR = re.compile(r"(?:19|20)\d\d")
_THING = re.compile(
    r"(?:sha|md|aes|aria|seed|rsa|3?des|utf|iso|rfc|cve|ipv|http|tls|ssl|base|oauth|wpa|fido|x|[ebt]rc)[-_. ]?\d[\d.]*(?![a-z0-9])"
    r"|(?:gpt|win(?:dows)?|ios|iphone|galaxy|android|chrome|python|java|php|web|usb|lte|top|step|level|lv|v|ver|version)"
    r"[-_. ]?\d{1,3}(?:\.\d+)*(?![a-z0-9])"
    r"|[123](?:fa|password|st|nd|rd|d)(?![a-z0-9])|log4j|i18n|a11y|k8s|mp[34]|a-z"
    r"|\$\d|@[a-z]|https?:|www\.|[\w.+-]+@[\w-]+\.|\w+=|[a-z_]+\("
    r"|\d{2,4}[-./]\d{1,2}[-./]\d{1,4}|\d{1,2}:\d\d|0\d{1,2}-\d{3,4}-\d{4}|1\d{3}-\d{4}(?!\d)"
    r"|v?\d+(?:[./]\d+)+|\d{1,3}(?:,\d{3})+|\d+~\d+", re.I)
# What stands behind ":" or "=" when the value is left out, hidden or read from somewhere else.
_PLACEHOLDER = re.compile(
    r"[*•●._-]+(?![A-Za-z0-9])|x{3,}(?![a-z0-9])|<[^>\n]*>|\$[{(]|\$[A-Z_]{2,}(?![a-z0-9])|\{\{|%[sd(]|!vault|\[[a-z ]+\]|\d{4}-\d\d-\d\d"
    r"|(?:self|this|args|opts|options|params|props|config|settings|process|os|env|req|request|data|form|user|credentials?)\.\w"
    r"|[a-z_][a-z_.]*[(\[](?![가-힣])|your[-_]|(?:\w*_)?(?:password|passwd|pass|pwd|pw|secret|token|key)(?![\w!@#$%^&*-])", re.I)
# An everyday word in the place of a value only tells something about it. Any other word there is the value.
_EVERYDAY = frozenset((
    "a about above absolutely acceptable accepted access accessible accurate active actually added adequate admins again all "
    "allowed alphanumeric alright altered always ambiguous an ancient and android annoying annoyingly anonymous any api app "
    "apparently appropriate arbitrary archaic are argon2id as ask assigned at auto-filled auto-generated autofilled "
    "autogenerated automatic automatically available average away awesome awful awkward back backwards bad bare barely basic "
    "basically bcrypt because before behind being below better beyond blah blank blocked bool boring both bottom box broken "
    "bug buggy but button by cached called can can't cancelled cannot careful case change changeable changed changing cheap "
    "check checked childish chosen chrome clear clearly clever close clumsy committed common completely complex complicated "
    "compromised computed confidential configured confirmed confusing consistent constant constantly contact containing "
    "continue convenient cool copied correct correctly corrupted crackable cracked crap crazy created critical cryptic "
    "cumbersome current currently custom cute dangerous deactivated dead decent decrypted deep default definitely deleted "
    "delivered denied deprecated derived detected different difficult digital dirty disabled displayed do does doesn't don't "
    "done down due dull dumb duplicate duplicated during dynamic e-mail easily easy either else elsewhere email embedded empty "
    "enabled encoded encrypted endless enforced english enough enter entered entire entirely equal error errors escaped "
    "essential eventually ever every everything everywhere exact exactly example exceeded excellent excessive excluded "
    "existing expected expensive expired expires expiring exposed external extra extremely faceid fail failed failing failure "
    "fair fairly fake false familiar far fast faulty few field fields filled filtered finally find fine first flaky following "
    "foolish for foreign forever forgot forgotten form format fragile free frequent frequently fresh friendly from frustrating "
    "full fully fun funny further general generally generated generic genuine get getting given global going gone good google "
    "great greek guessable guessed hackable hacked had half handled hard hardcoded hardly harmful has hash hashed have having "
    "help helpful here hidden highly hint historic history hopefully hopeless horrible how huge human id idiotic if ignored "
    "illegal immediately important impossible impractical in inactive inadequate included incoming incompatible inconsistent "
    "inconvenient incorrect incorrectly incredibly independent individual ineffective initial initially inline input insane "
    "insecure insensitive inside instant instantly instead int intact internal internally into introduced invalid invalidated "
    "invisible ios ipad iphone irrelevant is isn't issue issued issues it it's joke junk just kept key kinda known korean lame "
    "large last late later ldap leaked leaking left legacy legal length lengthy less like likely limited list listed literal "
    "literally loaded loading local locked log logged logging login long longer longish lost lousy low lower lowercase lying "
    "made mail managed manager mandatory manual manually many masked matched matching max maximum maybe meaning meaningless "
    "meant medium memorable merely messy mild min mine minimal minimum minor mismatched missing misspelled mistyped mixed "
    "mobile modified more most mostly much must my n/a naive name named narrow nasty natural near nearly neat necessary needed "
    "never new newly next nice nil no none nonsense normal normally not nothing notorious now nowhere null numeric numerical "
    "obfuscated obscure obsolete obvious obviously odd of off offline often ok okay old omitted on once one online only open "
    "opened optional or ordinary original originally other otp our out outdated over overall overdue overkill overly "
    "overwritten own page painful partial partially particular partly passed passkey passwordless past pasted pathetic pc "
    "pending perfect perhaps permanent permanently personal phished phone pin plain please pointless policy poor popular "
    "possible possibly posted practical precise predefined predictable prefilled preloaded presumably pretty previous "
    "previously primary printed private probably problem problems proceed processed prompted prone proper properly protected "
    "provided public published purely pwned qr question quick quiet quite quoted random randomized randomly rare rarely rather "
    "raw read-only readable ready real really reasonable received recent recently recognized recoverable recovery redacted "
    "redundant refer refused regardless regenerated regular rejected relatively released remaining remembered remote removed "
    "renewed repeated replaced reported request requested required reserved reset resetting restored restricted restrictive "
    "retrievable retrieved returned returning reused revealed revoked ridiculous ridiculously right rigid risky robust rotated "
    "rough rubbish rude rule rules sad safe safely safer salted same saved scary scrambled screen scrypt secret secure secured "
    "securely see seen send sensitive sent separate serialized set severe shared short shortened shorter should showing shown "
    "sick sign signed silent silly similar simple simpler simply since single six-digit skipped slightly sloppy slow small "
    "smart smooth sms so solid some someone something sometimes soon sorry spare special specific specified sso stale standard "
    "static sticky still stolen stored str strange strict string stripped strong stronger stuck stupid submitted subtle "
    "successful such suddenly sufficient supplied supported supposedly sure surely suspended synced taken tbd tedious "
    "temporarily temporary terrible terribly terrifying text than that the their them then there these they this those through "
    "tight tiny to today todo together token tomorrow tonight too top totally touchid tough traditional transferred "
    "transmitted transparent trash tricky trimmed trivial troublesome true truly truncated twice type typed typical typically "
    "typing ugly unacceptable unavailable unbelievably unbreakable unchanged unclear uncommon undefined under unencrypted "
    "unexpected unfortunately unguessable unique universal unknown unlock unlocked unmasked unnecessarily unnecessary "
    "unpredictable unprotected unreadable unrecognized unsafe unsalted unspecified unsuccessful unsupported until untouched "
    "unusable unused unusual up update updated updating upper uppercase upset urgent url us use used useful useless user "
    "username using usually vague valid validated verifiable verified very viable viewed violated virtual visible visit vital "
    "vulnerable waiting wanted was weak weaker web weird what whatever when where which white who why wide wild will windows "
    "wiped with withheld within without working worse worst worthless written wrong wrongly yes yesterday yet you your yours "
    "zero "
    "가능 가짜 각각 각자 간단 갱신 거기 걱정 결과 고민 고정 골치 공란 공백 과거 관건 구식 권장 그대로 금지 기념일 기밀 기억 까먹음 나중 난리 내일 누구 다음 덕분 도난 도움 "
    "동일 둘다 등록 똑같 랜덤 로그인 마찬가지 만료 매번 모두 모레 모양 무관 무료 무작위 문의 미발급 미사용 미설정 미입력 미정 발급 발송 변경 별도 별로 별표 보안 복구 복잡 분실 "
    "불가 불편 비공개 빈칸 사번 사실 사용 삭제 상동 새로 생년월일 생략 생일 선택 설정 성공 수동 숙제 숨김 스트레스 실패 아래 아직 안내 안전 암기 약점 어디 어제 언제 얼마 엉망 "
    "여기 열쇠 옛말 오늘 완료 요청 원인 위험 유일 유출 의무 이메일 이유 일치 입력 있음 잊어버림 잊음 자동 잠금 잠김 재발급 재설정 저기 저장 전부 정답 정상 제각각 제외 제한 "
    "중요 지문 진짜 질문 찾기 처음 초기화 최고 최소 최악 추가 취약 틀림 표시 필수 필요 하나 학번 함정 해제 해킹 핵심 확인 힌트 "
).split())
_EVERYDAY_END = tuple((
    "값 개인 거 거리 건 것 게 공개 공용 공유 공통 규정 규칙 글자 기본 기호 까지 대상 때 마다 마지막 메일 몇 무엇 문자 문제 뭐 방식 버그 번호 본인 부터 불일치 비밀 뿐 사항 "
    "숫자 실수 아니 에게 에러 에서 영문 영어 오류 오타 왜 요일 용 으로 이름 이상 이하 임시 자리 적 전화 정보 정책 제도 조합 주소 중 착각 초기 한글 한테 형식 회사 "
).split())
_EVERYDAY_SHAPE = re.compile(
    r"[가-힣\s]*(?:[어아해돼네까나래세]요|니다|는데|[어아]서|[음됨함림])|[*._-]+|x{3,}", re.I)
_VALUE = re.compile(
    r"(?:[(\[<]\s?)?(?:[" + _QUOTE + r"](?P<quoted>[^" + _QUOTE + r"\s][^" + _QUOTE + r"\n]{1,40})[" + _QUOTE + r"]"
    r"|(?P<plain>[가-힣]{0,10}[A-Za-z0-9!@#$%^*~_][!-~]{0,63}))")


def _everyday(value: str) -> bool:
    words = value.casefold().split()
    return not words or words[0] in _EVERYDAY or value.endswith(_EVERYDAY_END) or _EVERYDAY_SHAPE.fullmatch(value) is not None


def _value(text: str) -> tuple:
    """The value at the start of the text, what follows it, and whether it stands in quotation marks."""
    found = _VALUE.match(text)
    if not found:
        return "", "", False
    if found["quoted"]:
        return found["quoted"], text[found.end():], True
    value = found["plain"].rstrip(".,;:!?)]}>/" + _QUOTE)
    return value, text[found.start("plain") + len(value):], False


def _strong(value: str, after: str, stated=False) -> bool:
    """Letters with digits or signs, or four and more digits. `stated`: "입니다" or "로 바꿨어요" follows."""
    if len(value) < 4 or _THING.match(value) or _LIKE.match(after):
        return False
    amount = re.fullmatch(r"\d+(?:[-~]\d+)?([a-z]*)", value, re.I)
    if amount and _COUNTED.match(amount[1] + after) and not _COPULA.match(after):
        return False
    number = re.fullmatch(r"([가-힣]*)(\d+)", value)
    if number:
        return (3 if number[1] else 4) <= len(number[2]) <= 12 and (stated or not _YEAR.fullmatch(number[2]))
    return bool(re.search(r"\d|[!-~][!@#$%^&*][A-Za-z0-9]", value))


# A remark in brackets, such as (필수) or (8~16), is passed over. One that is a value, such as (1234), is not.
_BRACKET = (r"\s?(?:\((?!\s?(?=[^()\n]*\d)(?!\d{1,2}[-~]\d{1,3}\s?\))(?:[!-~]{4,20}|[가-힣]{1,10}\d{3,12})\s?\))[^()\n]{0,20}\)\s?)?")
# Longer particles, behind which only a value with digits or signs counts: "비밀번호에는 rainbow7을 넣었어요".
_LONG = r"란에[는다]?|에[는다도]|으?로[는도]|만(?=\s)"
_SIGN = re.compile(r"['\"]?" + _BRACKET + r"값?(?:[은는이가]|is|was)?\s?(?:(?:다음과|아래와)\s?같[가-힣]{1,4}\s?)?[:=]{1,2}>?[^\S\n]*", re.I)
_NEAR = re.compile(
    r"(?:['’]s(?=\s)|['\"])?" + _BRACKET + r"값?(?:" + _LONG + r"|(?P<particle>[은는이가도를을에]|으?로))?\s?"
    r"(?:(?:for|of|to|on|in|i|we|that)\s[^\n.?!]{1,30}?\s(?=is\s|was\s))?"
    r"(?P<link>→|[-=]>|>{1,2}|-(?=\s)|\)|(?:(?:(?:is|was|has\sbeen)\s)?(?:re)?(?:set|changed)\sto|is|was|to)(?=\s))?\s*"
    r"(?:(?:그냥|이제|지금은?|현재|임시로|기존에?|원래|이전에?|예전에?|(?:영문|영어|숫자|[대소]문자)(?:으로|로)|just|still|now|currently)\s)?", re.I)
# "무지개떡입니다", "무지개야". "달라야" and "안보임" are verbs.
_NAMED = re.compile(
    r"[" + _QUOTE + r"]?(?P<name>[가-힣]{2,12}?)(?=" + _IS
    + r"|[" + _QUOTE + r"]?(?:(?<![어아여라러려워와봐꿔둬줘춰켜져쳐써해돼가내])이?야(?=\s*(?:[.!?,~)]|$|\n))|(?<![보쓰쌓높줄속섞꼬먹붙직빡])임(?![가-힣])))")
_ACCOUNT = r"(?:아이디|계정|(?<![a-z0-9])(?:id|user(?:\s?name)?|login|account))"
_ACCOUNT_BEFORE = re.compile(
    _ACCOUNT + r"\s?[은는이가]?\s?[:=]?\s?['\"]?(?P<name>[A-Za-z0-9][\w.@-]{1,30})['\"]?\s?(?:[,/·;|]|이고|이며|and|이랑|하고)?\s{0,3}$", re.I)
_BOTH_BEFORE = re.compile(_ACCOUNT + r"\s?[/,&·+]\s?$", re.I)
_BOTH = re.compile(r"\s?[은는이가]?\s?\(?(?P<one>[A-Za-z0-9][\w.@-]{1,30})\s?[/,]\s?(?P<two>[!-~]{2,64})")
_CHANGE_BEFORE = re.compile(r"(?:chang|set|updat|switch)\w*\s(?:\w+\s){0,3}$", re.I)
_VALUE_BEFORE = re.compile(
    r"(?<![!-~])(?P<value>[!-~]{4,64})"
    r"(?:\s?[가이은는]\s(?:\S{1,8}\s)?|\s(?:is|was|as)\s(?:my|our|the|your)\s(?:[\w-]+\s){0,2})$", re.I)
_NOT_AS = re.compile(r"(?:never|not|n['’]t)\s(?:ever\s)?use\s[!-~]{4,64}\sas\s(?:the|your)\s(?:[\w-]+\s){0,2}$", re.I)
# "rainbow7 비번입니다", "1234를 비밀번호로 쓰고 있어요"
_VALUE_BARE = re.compile(r"(?<![!-~])(?P<value>[!-~]{4,64})\s$")
_VALUE_USED = re.compile(r"(?<![!-~])(?P<value>[!-~]{4,64})\s?[을를]\s$")
_USED = re.compile(
    r"\s?(?:으로|로)\s?(?:쓰(?:고(?!\s?있는(?!데))|는데|던)|써(?:요|왔|서|\s?[주줘])|썼|사용\s?(?:중|하고(?!\s?있는(?!데))|했|하는데|합니다|해요)"
    r"|(?:설정|지정|등록)\s?(?:했|해\s?[주줘놨두뒀서])|정했|했|해\s?[주줘놨두뒀])")
_VALUE_LATER = re.compile(r"(?P<gap>[^\n.?!]{1,20}?\s)(?=[!-~]{4})")
_OTHER_NUMBER = re.compile(r"(?:[은는이가번]|번호|코드|계정|아이디|오류|에러|주문|회원|담당)\s$")
_TWO_DIGITS = re.compile(r"\s?[앞뒤]\s?(?:두|네|[24])\s?자리(?:\s?숫자)?[은는이가]?\s?[:=]?\s?\d{2,4}(?!\d)")


def _given_behind_sign(rest: str) -> bool:
    """Behind ":" or "=" every value counts, also "무지개" and "abc"."""
    if rest.startswith("\n"):
        value, after, _ = _value(rest.lstrip())
        return _strong(value, after, True)
    if _PLACEHOLDER.match(rest.lstrip("'\"")):
        return False
    value, after, _ = _value(rest)
    if not value:
        named = _NAMED.match(rest) or re.match(r"(?P<name>[가-힣]{1,12})(?=[ \t]*(?:[,;/|().!]|$|\n))", rest)
        return bool(named and not _everyday(named["name"]))
    amount = re.fullmatch(r"[가-힣]*[\d,.~+-]+", value) and _COUNTED.match(after) and not _COPULA.match(after)
    return len(value) > 1 and not _everyday(value) and not amount


def _password_given(before: str, behind: str, word: str) -> bool:
    if re.match(r"[\s:=" + _QUOTE + r"]{1,4}(?:is\W{1,2})?correct horse", behind, re.I):    # The best known passphrase.
        return True
    if word.startswith("pin") and re.match(r"[\s:=]{0,4}(?:is\s)?\d{1,3}(?![\w#*])", behind, re.I):    # "Connect the LED to pin 13"
        return False
    sign = _SIGN.match(behind)
    if sign:
        return _given_behind_sign(behind[sign.end():])
    near = _NEAR.match(behind)
    particle, link, rest = near["particle"] or "", (near["link"] or "").casefold(), behind[near.end():]
    value, after, quoted = _value(rest)
    stated, changed = bool(_COPULA.match(after)), bool(_CHANGED.match(after))
    example = bool(_EXAMPLE.search(before))
    if value and not example and _strong(value, after, stated or changed):              # "비번 qwer1234 안 돼요"
        return True
    if not value:
        named = particle and particle not in "를을" and _NAMED.match(rest)
        if named and not _everyday(named["name"]):                                     # "비밀번호는 무지개떡입니다"
            return True
    elif (len(value) >= (2 if quoted else 3) and not value.isdigit() and not _everyday(value) and not _THING.match(value)
            and not _LIKE.match(after)):
        latin, ends = value.isascii(), (quoted or value.isalpha()) and _END.match(after)
        if (stated and (particle or latin) or latin and changed                        # "비번은 abc예요", "sunshine으로 바꿨어요"
                or latin and particle in ("은", "는") and re.match(r"[" + _QUOTE + r")]*\s*?(?:[.!~]|$|\n)", after)
                or ends and link in ("is", "was")                                      # "my pw is sunshine"
                or ends and link.endswith("to") and (link != "to" or _CHANGE_BEFORE.search(before))):
            return True
    part = _TWO_DIGITS.match(behind)
    if part and not _COUNTED.match(behind[part.end():]):                               # "카드 비밀번호 앞 두 자리는 48"
        return True
    if len(value) > 1 and value.isascii() and not _everyday(value) and (stated or _END.match(after) or re.match(r"\s?(?:으로|로)\s", after)):
        account = _ACCOUNT_BEFORE.search(before)
        if account and not _everyday(account["name"]):                                 # "아이디 admin 비번 admin"
            return True
    both = _BOTH_BEFORE.search(before) and _BOTH.match(behind)
    if both and not _everyday(both["one"]) and not _everyday(both["two"]):             # "아이디/비번 admin/admin"
        return True
    found = not example and ((_COPULA.match(behind) or _END.match(behind)) and not _NOT_AS.search(before) and _VALUE_BEFORE.search(before)
                             or _COPULA.match(behind) and _VALUE_BARE.search(before) or _USED.match(behind) and _VALUE_USED.search(before))
    if found and _strong(found["value"], "", True):                                    # "qwer1234가 비밀번호예요"
        return True
    later = _VALUE_LATER.match(behind)
    if not later or _OTHER_NUMBER.search(later["gap"]):
        return False
    value, after, _ = _value(behind[later.end():])
    return bool(_COPULA.match(after) and _strong(value, after, True))                  # "비밀번호 알려 드리면 qwer1234입니다"


# A code has four to eight digits, also in pairs: "482913", "482-913". Next to it may stand a name, a bracket or "왔어요".
_DIGITS = r"(?:(?<=G-)|(?<![\d.,~-])(?<!\d\s))(?:\d{3}[ -]\d{3}|\d{2}[ -]\d{2}[ -]\d{2}|\d{4}[ -]\d{4}|\d{4,8})(?![\d~]|[.,-]\d)"
_OPEN, _CLOSE = r"[\s:" + _QUOTE + r"(\[<]{0,4}(?:G-)?", r"[" + _QUOTE + r")\]>]{0,2}"
_CODE_NEAR = re.compile(
    r"['\"]?\s?(?:번호|코드|숫자|값|확인|문자|code|number)?\s?(?:" + _LONG + r"|(?P<particle>[은는이가을를도에]|으?로))?\s?(?:\(?\d\s?자리\)?)?\s?"
    r"(?P<sign>(?:(?:다음과|아래와)\s?같[가-힣]{1,4}\s?)?[:=]|→|-\s)?[\s" + _QUOTE + r"(\[<]{0,4}(?P<is>(?:is|was|as)\b:?)?" + _OPEN
    + r"(?:(?P<digits>" + _DIGITS + r")|(?P<mixed>(?-i:(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-Z0-9]{4,12})(?![A-Za-z0-9]))"
    r"|(?P<three>\d{3}(?!\d)))", re.I)
_CODE_LATER = re.compile(
    r"(?:[은는이가]?\s?(?:\[[^\]\d\n]{1,20}\]|\([^)\d\n]{1,20}\)|(?:문자로\s?)?(?:왔|도착|받았)[가-힣]{0,6}[.!~]{0,3}"
    r"|\s?(?:알려|보내|불러)\s?(?:드[가-힣]{1,5}|줄게요?)[.!~]{0,3})"
    r"|(?:\s(?!not|never|order|number|ticket)[a-z']+){1,6}\sis)" + _OPEN + r"(?P<digits>" + _DIGITS + ")", re.I)
_CODE_END = re.compile(_COPULA.pattern + r"|" + _CLOSE + r"(?:\s?[을를]?\s?입력|\s*(?:[.!,]|$|\n))")
_CODE_BEFORE = re.compile(
    r"(?<!번호\s)(?<!번호:\s)(?<!번호는\s)(?<!주문\s)(?<!번호)(?P<digits>" + _DIGITS + r")"
    r"(?P<after>" + _CLOSE + r"\s?(?:은\(는\)|이\(가\)|[은는이가:-])?\s?)(?P<gap>(?:(?!번호|주문)[가-힣A-Za-z]{1,12}\s){0,3})[" + _QUOTE + r"(\[]?$")
_CODE_BEFORE_EN = re.compile(
    r"(?P<digits>" + _DIGITS + r")(?:\s(?:is|was|as|=|-)|\s?:)\s(?:your|the|my|our|an?)\s(?:\S{1,20}\s){0,3}$", re.I)


def _code(digits: str, after: str, stated: bool) -> bool:
    """A phone number, an amount and, unless it is stated as the code, a year are none."""
    return not (_COUNTED.match(after) and not _COPULA.match(after) or _LIKE.match(after) or re.match(r"1\d{3}-", digits)
                or _YEAR.fullmatch(digits) and not stated)


def _code_given(before: str, behind: str, word: str) -> bool:
    near = _CODE_NEAR.match(behind)
    if near:
        after = behind[near.end():]
        stated = bool(near["sign"] or near["is"] or _CODE_END.match(after))
        if near["digits"] and _code(near["digits"], after, stated):
            return True
        if near["mixed"] and (stated or near["particle"]) and not _THING.match(near["mixed"]):
            return True
        if near["three"] and re.match("보안|security", word) and _CODE_END.match(after):      # The number on a card.
            return True
    later = _CODE_LATER.match(behind)
    if later and _code(later["digits"], behind[later.end():], True):
        return True
    ends = _CODE_END.match(re.sub(r"^\s?(?:번호|코드|code|number)(?![A-Za-z])", "", behind, count=1, flags=re.I))
    if (ends or re.match(r"\s(?:for|to|on|at|in|and|with)\b", behind, re.I)) and _CODE_BEFORE_EN.search(before):
        return True
    found = ends and _CODE_BEFORE.search(before)
    return bool(found and _code(found["digits"], found["after"] + found["gap"], True)
                and not (word.isascii() and re.search("[a-z]", found["gap"], re.I)))           # "item 48213 without verification code"


def _card_given(before: str, behind: str, word: str) -> bool:
    found = re.match(r"\s?(?:번호|코드|code|number)?\s?(?:(?:\d|세)\s?자리)?[은는이가]?\s?[:=]?\s?(?:is\s)?[\s'\"(\[]{0,3}\d{3,4}(?!\d)", behind, re.I)
    return bool(found and not _COUNTED.match(behind[found.end():]))


def _key_given(before: str, behind: str, word: str) -> bool:
    """"API key: abc". But "token", "pass" and "secret" have many meanings: there the value needs letters and digits."""
    if word.isascii() and behind.startswith(("[", "(", ".")):                          # "token[0]", "token.value"
        return False
    light = word in ("토큰", "token", "pass") or word == "secret" and not before.endswith(("_", "-"))
    sign = _SIGN.match(behind)
    rest = behind[(sign or _NEAR.match(behind)).end():]
    value, after, _ = _value(rest)
    if not value.isascii() or _everyday(value) or sign and _PLACEHOLDER.match(rest.lstrip("'\"")):
        return False
    if sign and not light:
        return len(value) > 2
    if sign and word == "pass" and len(value) > 1 and _ACCOUNT_BEFORE.search(before):  # "user: admin pass: admin"
        return True
    if not light:
        return _strong(value, after, bool(_COPULA.match(after)))
    mixed = re.search(r"\d", value) and re.search("[a-z]", value, re.I) and not re.match("test", value, re.I)
    return bool(mixed and len(value) >= (5 if sign else 10) and (sign and not _THING.match(value) or _strong(value, after)))


# An account and its password written together: "공용 계정 admin / Welcome123", "admin/admin으로 로그인". "a.com/x1" is an address.
_PAIR = r"(?![\w.-]+\.[A-Za-z]{2,4}/)(?P<one>[A-Za-z][\w.@-]{1,30})\s?/\s?(?P<two>[!-~]{4,64})"
_PAIR_BEHIND = re.compile(r"\s?(?:정보|with|as|is)?[은는이가]?\s?[:=]?\s?" + _PAIR + r"(?P<enter>\s?(?:으로|로)\s?(?:로그인|접속|들어))?", re.I)
_PAIR_BEFORE = re.compile(r"(?<![!-~])" + _PAIR + r"\s?(?:으로|로)\s?$")


def _login_given(before: str, behind: str, word: str) -> bool:
    for pair in (_PAIR_BEHIND.match(behind), word in ("로그인", "접속") and _PAIR_BEFORE.search(before)):
        if pair and not _everyday(pair["one"]) and not _everyday(pair["two"]) and not re.search(r"\.[a-z]{1,4}$", pair["two"], re.I):
            entered = pair.re is _PAIR_BEFORE
            if pair.groupdict().get("enter") or _strong(pair["two"].rstrip(".,;:!?)]}>"), "" if entered else behind[pair.end():], entered):
                return True
    return False


_GIVEN = {"password": _password_given, "code": _code_given, "card": _card_given, "key": _key_given, "login": _login_given}
# Both tools treat a link with "?" or "@" as a whole, by a rule of their own.
_LINK = re.compile(r"https?://[^\s?@]{0,200}[?@]\S*", re.I)


def has_secret_value(normalized: str) -> bool:
    """True when a password, key or one-time code stands in the text, not only the word for it."""
    text = _LINK.sub("<URL>", normalized)
    for count, word in enumerate(_ANNOUNCED.finditer(text)):
        start, end = word.span()
        # Nobody writes such a word 500 times. That text is held unread, which keeps the time short.
        if count == 500 or _GIVEN[word.lastgroup](text[max(0, start - 60):start], text[end:end + 120], word[0].casefold()):
            return True
    return False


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
# A card number by itself, when its expiry date or another number stands beside it: 4-4-4-4 or 4-6-5 digits.
_CARD_GROUPS = re.compile(r"(?<!\d)(?=(\d{4}([ ./-]?)\d{4}\2\d{4}\2\d{4}|3[47]\d\d([ ./-]?)\d{6}\3\d{5})(?!\d))")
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
    r"['\"’”)\]]?(?![가-힣\s]{0,7}(?:(?:문제|빠짐|틀림|실수|오류|상관|생략)\s?없이|생략\s?(?:하지|하면\s?안|해서는?\s?안)))"
    r"(?:\s{0,3}[가-힣]{1,4}(?<![를을에서고며면한된은는이가만로해줘요뒤후])\s{1,3}|\s{1,3})?"
    r"(?:[가-힣]{1,5}(?<![에서고며면한된해줘요뒤후]))?"
    r"(?:(?<![이가만])\s{0,3}[가-힣]{0,5}" + _KO_DO_NOT +
    r"|\s{0,3}(?:하는\s?[것거]\s?)?(?:말고|빼고|제외|생략|없이|아니라|아니고|필요\s?[가는]?\s?없|안\s?(?:해도|할))"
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
    for part in [match[0] for match in _CARD_CANDIDATE.finditer(text)] + [match[1] for match in _CARD_GROUPS.finditer(text)]:
        digits = [int(c) for c in part if c.isdigit()]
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
