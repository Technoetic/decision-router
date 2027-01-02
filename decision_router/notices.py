"""Short notices for the person: what happened and what to do, in the language of the submission.

A notice never holds text of the submission, a rejected settings value or the key.
"""

import math
import re


_HANGUL = re.compile("[\u1100-\u11ff\u3130-\u318f\uac00-\ud7a3]")
# kind: (Korean, English)
TEXTS = {
    "missing_key": (
        "환경 변수 BIZROUTER_API_KEY가 없어 모델에 묻지 못했습니다. BizRouter(https://bizrouter.ai)에서 키를 만들어 "
        "이 변수에 넣고 이 프로그램을 다시 시작하세요.",
        "The environment variable BIZROUTER_API_KEY is not set, so no model was asked. Create a key at BizRouter "
        "(https://bizrouter.ai), put it in this variable and restart this program."),
    "bad_key": (
        "BizRouter가 키를 받아들이지 않았습니다. BIZROUTER_API_KEY의 값이 맞는지 확인하세요.",
        "BizRouter did not accept the key. Check the value of BIZROUTER_API_KEY."),
    "payment_required": (
        "BizRouter에 남은 금액이 없어 답을 받지 못했습니다. BizRouter의 결제 화면을 확인하세요.",
        "BizRouter has no credit left, so there was no answer. Check your BizRouter billing page."),
    "rate_limit": (
        "요청이 많아 BizRouter가 지금은 받지 않습니다. {wait} 다시 물어보세요.",
        "BizRouter is not taking requests right now. Ask again in {wait}."),
    "no_answer": (
        "BizRouter에서 쓸 수 있는 답을 받지 못했습니다({code}). 요청은 그대로 진행합니다.",
        "There was no usable answer from BizRouter ({code}). Your request goes on without it."),
    "sending_off": (
        "<route-input>으로 표시한 글을 보내지 않았습니다. 보내려면 설정 파일({path})에 "
        '"allow_selected_text": true를 넣으세요.',
        "The text marked with <route-input> was not sent. To send it, put "
        '"allow_selected_text": true in the settings file ({path}).'),
    "text_held": (
        "표시한 글에 비밀번호, 연락처, 주소, 링크처럼 보이는 부분이 있어 보내지 않았습니다. 그 부분을 빼고 다시 보내세요.",
        "The marked text seems to contain a password, contact, address or link, so it was not sent. "
        "Remove that part and try again."),
    "text_form": (
        "표시한 글을 보내지 않았습니다. <route-input>과 </route-input>을 한 번씩만 쓰고, 그 사이에 글을 1,600자까지 넣으세요.",
        "The marked text was not sent. Use <route-input> and </route-input> once each, with at most 1,600 characters between them."),
    "daily_cap": (
        "정해 둔 하루 한도에 닿아 더 보내지 않았습니다. 한도는 설정 파일의 {key}에서 바꿉니다.",
        "The daily limit you set is reached, so no further request was sent. Change it at {key} in the settings file."),
    "bad_settings": (
        "설정 파일의 {key} 값을 쓸 수 없습니다(쓸 수 있는 값: {allowed}). {then}",
        "The value of {key} in the settings file cannot be used (allowed: {allowed}). {then}"),
    "settings_file": (
        "설정 파일을 읽을 수 없습니다(쓸 수 있는 값: {allowed}). {then}",
        "The settings file cannot be read (allowed: {allowed}). {then}"),
    "unknown_limit": (
        "설정 파일의 {key}는 없는 이름이라 한도로 쓸 수 없습니다. daily_call_cap(하루 호출 수)을 쓰세요. "
        "고칠 때까지 아무것도 보내지 않습니다.",
        "{key} in the settings file is not a known name, so it cannot work as a limit. Use daily_call_cap "
        "(calls per day). Nothing is sent until it is fixed."),
    "state_folder": (
        "기록 폴더({path})를 쓸 수 없습니다. 다른 폴더를 환경 변수 DR_STATE_DIR로 정하거나, 이 폴더를 지우면 새로 만듭니다.",
        "The record folder ({path}) cannot be used. Name another folder in the environment variable DR_STATE_DIR, "
        "or delete this one and it is made again."),
    "asked": (
        "표시한 글을 {model}에 보내 물었습니다. 답: {answer}.{cost}",
        "The marked text was sent to {model}. Answer: {answer}.{cost}"),
}
_THEN = {True: ("고칠 때까지 아무것도 보내지 않습니다.", "Nothing is sent until it is fixed."),
         False: ("이 값은 빼고 진행합니다.", "The rest goes on without it.")}
# A settings name is text the user typed. Only plain words are repeated (the rule of doctor.py).
_PLAIN_NAME = re.compile(r"[A-Za-zㄱ-ㅎㅏ-ㅣ가-힣$_.-]{1,40}")
_MAX_ALLOWED = 150
# Ranges that are too long or too technical for one line.
_ALLOWED = {
    "daily_cost_cap_usd": ("0보다 크고 1000000 이하인 수. cost_prices에 모델마다 단가가 있어야 합니다",
                           "a number above 0 and at most 1000000, with a price for every model in cost_prices"),
    "configuration": ("131,072바이트까지의 UTF-8 JSON 객체, 링크가 아닌 폴더에 있는 읽을 수 있는 파일",
                      "a readable file with a UTF-8 JSON object of at most 131,072 bytes, in a folder that is not a link"),
    "catalog": ('"agentic-vault" 또는 도구 128개까지의 목록. 항목마다 겹치지 않는 name과 500자까지의 description이 '
                "있고 개인 정보가 없어야 합니다",
                '"agentic-vault" or a list of at most 128 tools, each with its own name and a description of at most '
                "500 characters, without private text"),
}
_KOREAN_RANGES = (
    (re.compile(r"^null or "), "null 또는 "),
    (re.compile(r"an integer from (\S+) to (\S+)"), r"\1에서 \2까지의 정수"),
    (re.compile(r"a number from (\S+) to (\S+)"), r"\1에서 \2까지의 수"),
    (re.compile(r"a number above (\S+) and at most (\S+)"), r"\1보다 크고 \2 이하인 수"),
    (re.compile(r"true or false"), "true 또는 false"),
    (re.compile(r"an absolute path"), "전체 경로"),
)


def korean(prompt):
    return bool(_HANGUL.search(prompt))


def _allowed(key, allowed, in_korean):
    known = _ALLOWED.get(key.partition(" ")[0])
    if known:
        return known[0 if in_korean else 1]
    if len(allowed) > _MAX_ALLOWED:
        return "docs/hook.md의 설정 표에 있는 값" if in_korean else "the values in the settings table of docs/hook.md"
    if in_korean:
        for pattern, text in _KOREAN_RANGES:
            allowed = pattern.sub(text, allowed)
    return allowed


def won(amount):
    """Two significant digits without an exponent: 0.0123 -> 0.012, 3 -> 3.0, 1234 -> 1200."""
    if not amount:
        return "0"
    rounded = float(f"{amount:.1e}")
    return f"{rounded:.{max(0, 1 - math.floor(math.log10(rounded)))}f}"


def _answer(answer, in_korean):
    """`answer` is ("nothing",), ("tool", name), ("choice", name, p), ("noul", p) or ("score", value)."""
    kind = answer[0]
    if kind == "tool":
        return ("도구 " if in_korean else "tool ") + answer[1]
    if kind == "choice":
        return f"{answer[1]} {answer[2] * 100:.0f}%"
    if kind == "noul":
        return ("예 " if in_korean else "yes ") + f"{answer[1] * 100:.0f}%"
    if kind == "score":
        return f"{answer[1]:.2f}/2"
    return "알릴 것이 없음" if in_korean else "nothing to add"


def text(kind, prompt, **values):
    """The notice of this kind, in Korean when the submission has Hangul and in English otherwise."""
    in_korean = korean(prompt)
    side = 0 if in_korean else 1
    if kind == "bad_settings":
        if values["key"] == "configuration":
            kind = "settings_file"
        values = {**values, "allowed": _allowed(values["key"], values["allowed"], in_korean),
                  "then": _THEN[bool(values["stopped"])][side]}
    elif kind == "unknown_limit" and not _PLAIN_NAME.fullmatch(values["key"]):
        values["key"] = "이름 하나" if in_korean else "A name"
    elif kind == "rate_limit":
        seconds = values.get("seconds")
        if seconds is None or seconds >= 10 ** 6:
            values["wait"] = "잠시 뒤에" if in_korean else "a moment"
        else:
            values["wait"] = f"{seconds}초 뒤에" if in_korean else f"{seconds} second{'' if seconds == 1 else 's'}"
    elif kind == "asked":
        cost = values.get("cost")
        values = {**values, "answer": _answer(values["answer"], in_korean),
                  "cost": "" if cost is None else (f" 요금 {won(cost)}원." if in_korean else f" Cost {won(cost)} won.")}
    return "Decision Router: " + TEXTS[kind][side].format(**values)
