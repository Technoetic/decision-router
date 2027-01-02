"""The marker words of inputs.SIGNALS: one sentence per word, everyday sentences that only look alike, and refusals.

The words and sentences are written out here and not taken from SIGNALS, so a word that disappears is noticed.
"""

import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from decision_router import inputs  # noqa: E402

FIND = "find tools or information"
COMPARE = "compare or rank candidates"
CALENDAR = "calendar or meetings"
TOMORROW = "tomorrow"
MORNING = "morning"
ORDERS = "orders or stock"
SHIPPING = "shipping or delivery"
BILLING = "billing or payment"
VAULT = "vault notes or inbox"
SOURCE = "source or evidence"
DRAFT = "draft or rewrite"
CODE = "code or tests"
EXPLAIN = "explain or summarize"
TAGGING = "classification or tagging"
BINARY = "binary judgment"
RUBRIC = "rubric score"
GREETING = "greeting or conversation"

# word -> a sentence in which only this word switches its group on
WORDS = {
    FIND: {
        "찾": "지난달 계약서 파일을 찾아 줘",
        "조회": "이번 주 출고 내역을 조회해 줘",
        "검색": "사내 규정에서 연차 이월을 검색해 봐",
        "도구": "이미지 크기를 줄이는 도구가 있어?",
        "스킬": "엑셀 파일을 다루는 스킬을 추천해 줘",
        "find": "Can you find last week's invoice?",
        "look up": "Please look up the bus timetable",
        "lookup": "Do a quick lookup of this serial number",
        "search": "Search the archive for the 2024 contract",
        "tool": "Which tool resizes images?",
        "tools": "List the tools for PDF files",
        "skill": "Is there a skill for spreadsheets?",
        "skills": "Show me the installed skills",
        "mcp": "MCP를 하나 연결하고 싶어",
    },
    COMPARE: {
        "후보": "이름 후보 세 개 중에 골라 줘",
        "재정렬": "목록을 중요한 순서로 재정렬해 줘",
        "리랭": "결과를 리랭크해 줘",
        "비교": "두 견적을 비교해 줘",
        "rerank": "Rerank these results for me",
        "rank": "Rank the three offers by price",
        "candidate": "Which candidate fits this role best?",
        "candidates": "Here are four candidates for the logo",
        "compare": "Compare the two quotes",
    },
    CALENDAR: {
        "회의": "주간회의 자료를 준비해야 해",
        "캘린더": "캘린더에 휴가를 넣어 줘",
        "일정": "다음 주 일정이 어떻게 돼?",
        "meeting": "Move the meeting to Friday",
        "meetings": "How many meetings do I have today?",
        "schedule": "What is on my schedule?",
        "calendar": "Add the dentist to my calendar",
    },
    TOMORROW: {
        "내일": "내일 비가 올까?",
        "tomorrow": "Remind me tomorrow",
    },
    MORNING: {
        "오전": "오전 열 시에 알려 줘",
        "아침": "아침 일찍 출발해야 해",
        "morning": "I leave early in the morning",
    },
    ORDERS: {
        "발주": "볼펜 백 자루를 발주해 줘",
        "주문": "어제 넣은 주문이 처리됐어?",
        "재고": "창고에 재고가 몇 개 남았어?",
        "order": "Has my order been confirmed?",
        "orders": "Show the open orders of this week",
        "stock": "How many units are in stock?",
        "inventory": "Update the inventory for warehouse B",
    },
    SHIPPING: {
        "배송": "배송이 왜 이렇게 늦어?",
        "납기": "납기를 사흘 늦출 수 있을까?",
        "납품": "이번 납품 수량이 맞는지 봐 줘",
        "delivery": "When is the delivery due?",
        "shipping": "How much is shipping to Busan?",
        "shipment": "The shipment got stuck at customs",
        "shipments": "Two shipments are late",
    },
    BILLING: {
        "청구": "이번 달 청구 금액이 이상해",
        "결제": "카드 결제가 두 번 됐어",
        "환불": "환불은 언제 들어와?",
        "billing": "Change my billing address",
        "payment": "The payment failed twice",
        "payments": "List all payments from June",
        "refund": "I want a refund",
        "refunds": "How long do refunds take?",
    },
    VAULT: {
        "인박스": "인박스를 비워 줘",
        "메모": "이 내용을 메모해 둬",
        "노트": "어제 쓴 노트를 열어 줘",
        "옵시디언": "옵시디언에 이 글을 저장해 줘",
        "볼트": "볼트에 저장된 회사 소개를 열어 줘",
        "vault": "Save this page to my vault",
        "inbox": "Empty my inbox",
        "note": "Add a note about the call",
        "notes": "Open my notes from Monday",
        "obsidian": "Does Obsidian support tables?",
    },
    SOURCE: {
        "출처": "이 숫자의 출처가 어디야?",
        "근거": "그렇게 말하는 근거가 뭐야?",
        "evidence": "What evidence supports this claim?",
        "source": "Give me a source for that number",
        "sources": "Add three sources to the report",
        "citation": "This citation looks wrong",
        "citations": "Format the citations in APA style",
    },
    DRAFT: {
        "작성": "출장 보고서를 작성해 줘",
        "공지": "휴무 공지를 올려야 해",
        "초안": "제안서 초안이 필요해",
        "편집": "이 문단을 편집해 줘",
        "다듬": "문장을 부드럽게 다듬어 줘",
        "써 줘": "감사 편지를 써 줘",
        "써 주": "감사 편지를 써 주세요",
        "써 줄": "감사 편지를 써 줄 수 있어?",
        "번역": "이 메일을 영어로 번역해 줘",
        "write": "Write a thank-you letter",
        "draft": "Draft a short reply",
        "rewrite": "Rewrite this paragraph",
        "edit": "Edit my cover letter",
        "translate": "Translate this mail into Korean",
    },
    CODE: {
        "코드": "이 코드가 왜 느려?",
        "구현": "로그인 화면을 구현해 줘",
        "버그": "화면이 깜빡이는 버그가 있어",
        "테스트": "단위테스트를 돌려 봐",
        "함수": "이 함수가 하는 일이 뭐야?",
        "code": "Why is this code slow?",
        "coding": "Help me with a coding exercise",
        "implement": "Implement the login page",
        "bug": "bug를 고쳐 줘",
        "bugs": "Fix the two bugs in the parser",
        "test": "Add a unit test for the parser",
        "tests": "Run all the tests",
        "function": "What does this function return?",
        "functions": "Split it into smaller functions",
        "refactor": "Refactor the login module",
    },
    EXPLAIN: {
        "설명": "복리가 뭔지 쉽게 설명해 줘",
        "요약": "이 기사를 세 줄로 요약해 줘",
        "차이": "둘의 차이가 뭐야?",
        "explain": "Explain compound interest",
        "summarize": "Summarize this article",
        "summarise": "Summarise this article in three lines",
        "difference": "What is the difference between the two?",
        "differences": "List the differences between both plans",
    },
    TAGGING: {
        "분류": "문의 메일을 종류별로 분류해 줘",
        "태깅": "사진을 장소별로 태깅해 줘",
        "태그": "이 글에 맞는 태그를 달아 줘",
        "classify": "Classify these mails by topic",
        "classification": "Check the classification of this ticket",
        "tag": "Give this photo a tag",
        "tags": "Suggest five tags for this post",
        "tagging": "Automatic tagging would save time",
    },
    BINARY: {
        "예 [/·] 아니오": "이 제품이 방수인지 예/아니오로 답해",
        "참 [/·] 거짓": "다음 문장이 참 / 거짓 중 무엇인지 말해",
        "yes/no": "Give me a yes/no answer",
        "true/false": "Turn this into a true/false question",
        "noul": "Use a noul question here",
    },
    RUBRIC: {
        "명확도": "이 글의 명확도를 봐 줘",
        "채점": "학생 답안을 채점해 줘",
        "점수": "이 에세이에 점수를 매겨 줘",
        "score": "Give this essay a score from 1 to 5",
        "scoring": "The scoring seems too strict",
        "rubric": "Use the rubric below",
        "clarity": "Judge the clarity of this paragraph",
    },
    GREETING: {
        "안녕": "안녕하세요",
        "반가": "만나서 반가워",
        "hello": "Hello there",
        "hi": "Hi, how are you?",
        "hey": "Hey, got a minute?",
    },
}

# (group that must stay off, sentence). Every wrong reading listed in SIGNALS occurs here.
EVERYDAY = (
    (FIND, "손님이 찾아왔어"),
    (FIND, "월요일에 찾아뵙겠습니다"),
    (FIND, "영상 조회수가 늘었어"),
    (FIND, "상조회 회비를 냈어"),
    (FIND, "검색창 색을 파랗게 바꿔 줘"),
    (FIND, "필기도구를 챙겨 와"),
    (FIND, "온도구간을 세 개로 나눠 줘"),
    (FIND, "Make the search box wider"),
    (FIND, "The research took a year"),
    (COMPARE, "대통령 후보 토론이 몇 시야?"),
    (COMPARE, "오후보고는 누가 해?"),
    (COMPARE, "오늘은 비교적 따뜻하네"),
    (COMPARE, "장비교체 비용이 얼마야?"),
    (COMPARE, "The presidential candidates met on TV"),
    (CALENDAR, "그 계획에는 회의적이야"),
    (CALENDAR, "요즘 일에 회의감이 들어"),
    (CALENDAR, "체육대회의 규칙을 알려 줘"),
    (CALENDAR, "우리 사회의 문제가 뭐야?"),
    (CALENDAR, "전 사회의 관심이 쏠렸어"),
    (CALENDAR, "기회의 땅이라고들 해"),
    (CALENDAR, "교회의 역사를 알려 줘"),
    (CALENDAR, "일정한 간격으로 점을 찍어 줘"),
    (CALENDAR, "일정 금액을 넘으면 알려 줘"),
    (CALENDAR, "일정 비율로 줄여 줘"),
    (CALENDAR, "일정 시간이 지나면 화면을 꺼 줘"),
    (CALENDAR, "바탕화면의 파일정리를 해 줘"),
    (TOMORROW, "사내일정 화면을 열어 줘"),
    (MORNING, "오디오전송이 끊겨"),
    (MORNING, "좋은 아침이에요"),
    (MORNING, "아침 식사로 뭐가 좋을까?"),
    (MORNING, "Good morning, everyone"),
    (ORDERS, "개발주기를 이 주로 줄이자"),
    (ORDERS, "마법사가 주문을 외우는 장면이야"),
    (ORDERS, "마녀가 주문을 걸었어"),
    (ORDERS, "아파트 입주문의 전화가 왔어"),
    (ORDERS, "제주문화를 소개하는 행사야"),
    (ORDERS, "그 결정을 재고해 보세요"),
    (ORDERS, "재고의 여지가 없어"),
    (ORDERS, "체온을 재고 병원에 갔어"),
    (ORDERS, "In order to win, we need a plan"),
    (ORDERS, "Put the steps in the right order"),
    (ORDERS, "The lift is out of order"),
    (ORDERS, "List the names in alphabetical order"),
    (ORDERS, "SELECT name FROM users ORDER BY name"),
    (ORDERS, "Explain the order of operations"),
    (ORDERS, "It is orders of magnitude faster"),
    (ORDERS, "I need a stock photo of a cat"),
    (ORDERS, "How did the stock market do today?"),
    (SHIPPING, "요금 미납기간이 석 달이야"),
    (SHIPPING, "미납품목만 보여 줘"),
    (SHIPPING, "Set up continuous delivery for the site"),
    (BILLING, "특허 청구항을 읽어 줘"),
    (BILLING, "요청구분을 하나 더 넣어 줘"),
    (BILLING, "연결제한을 풀어 줘"),
    (BILLING, "이 형식은 변환불가라고 나와"),
    (VAULT, "확인박스를 가운데로 옮겨 줘"),
    (VAULT, "메모리 누수를 잡아 줘"),
    (VAULT, "새 노트북을 사려고 해"),
    (VAULT, "키노트 발표가 길었어"),
    (VAULT, "릴리스 노트를 올려 줘"),
    (VAULT, "이 기계는 220볼트야"),
    (VAULT, "육각 볼트 규격이 어떻게 돼?"),
    (VAULT, "볼트와 너트를 사 와"),
    (VAULT, "너트랑 볼트가 안 맞아"),
    (VAULT, "볼트가 풀렸어"),
    (VAULT, "She won the pole vault"),
    (VAULT, "Please note the new address"),
    (VAULT, "Note that the office is closed"),
    (VAULT, "Publish the release notes"),
    (SOURCE, "주요 매출처가 어디야?"),
    (SOURCE, "근거리 통신이 뭐야?"),
    (SOURCE, "당근거래를 처음 해 봤어"),
    (SOURCE, "Is this project open source?"),
    (SOURCE, "Open the source file"),
    (SOURCE, "The power source is broken"),
    (SOURCE, "Wind and sun are clean power sources"),
    (DRAFT, "작성자가 누구야?"),
    (DRAFT, "어제 작성한 글을 보여 줘"),
    (DRAFT, "첫 동작성공 횟수가 몇 번이야?"),
    (DRAFT, "인공지능이 뭐야?"),
    (DRAFT, "기초안전 교육이 언제야?"),
    (DRAFT, "최초안내 시각을 바꿔 줘"),
    (DRAFT, "편집자가 누구야?"),
    (DRAFT, "주말에 남편집에 갔어"),
    (DRAFT, "조금만 더 힘써 줘"),
    (DRAFT, "안전에 신경을 써 주세요"),
    (DRAFT, "마스크 좀 쓰라고, 마스크 써 줄래?"),
    (DRAFT, "번역가가 되고 싶어"),
    (DRAFT, "The disk is read-write"),
    (DRAFT, "I can read and write Korean"),
    (DRAFT, "Who has write access?"),
    (DRAFT, "He was the first draft pick"),
    (DRAFT, "The edit button is missing"),
    (CODE, "바코드가 안 찍혀"),
    (CODE, "QR코드를 만들어 줘"),
    (CODE, "드레스 코드가 뭐야?"),
    (CODE, "색상 코드를 알려 줘"),
    (CODE, "우편 코드가 몇 번이야?"),
    (CODE, "이 노래의 코드 진행이 좋아"),
    (CODE, "레코드 가게가 문을 닫았어"),
    (CODE, "고객 요구현황을 정리해 줘"),
    (CODE, "햄버그 스테이크를 먹었어"),
    (CODE, "노래 콘테스트에 나갔어"),
    (CODE, "심리 테스트를 해 볼래?"),
    (CODE, "상자에 포함수량을 적어 줘"),
    (CODE, "목재의 함수율을 재 줘"),
    (CODE, "What is the dress code?"),
    (CODE, "My ZIP code changed"),
    (CODE, "I found a bed bug in the hotel"),
    (CODE, "How do I treat a bug bite?"),
    (CODE, "Do bed bugs fly?"),
    (CODE, "The doctor ordered a blood test"),
    (CODE, "I booked a test drive"),
    (CODE, "Blood tests came back fine"),
    (CODE, "Kidney function drops with age"),
    (EXPLAIN, "사용 설명서가 어디 있어?"),
    (EXPLAIN, "중요약속이 있어"),
    (EXPLAIN, "인천 차이나타운에 가자"),
    (EXPLAIN, "우리 차는 전기 자동차이고 작아"),
    (EXPLAIN, "You can make a difference"),
    (TAGGING, "HTML 태그가 안 닫힌 곳을 고쳐 줘"),
    (TAGGING, "<div> 태그를 지워 줘"),
    (TAGGING, "git 태그를 달아 줘"),
    (TAGGING, "가격 태그를 떼어 줘"),
    (TAGGING, "태그를 안 닫아서 화면이 깨져"),
    (TAGGING, "스태그플레이션이 뭐야?"),
    (TAGGING, "Push the git tag"),
    (TAGGING, "Close the HTML tags"),
    (RUBRIC, "전국 가맹점수가 몇 개야?"),
    (RUBRIC, "어제 경기 점수가 어떻게 됐어?"),
    (RUBRIC, "What was the final score?"),
    (GREETING, "국민의 안녕과 행복을 바랍니다"),
    (GREETING, "일반가정에서 쓰는 전기야"),
    (GREETING, "오늘은 반가격에 판대"),
    (GREETING, "Print hello world ten times"),
    (GREETING, "I bought a hi-fi system"),
    (GREETING, "This chip is white, they say"),
)

# (sentence, groups that must be off, groups that must be on)
REFUSALS = (
    ("웹에서 찾지 마", {FIND}, set()),
    ("찾지 말고 아는 대로 말해", {FIND}, set()),
    ("굳이 찾아보지 않아도 돼", {FIND}, set()),
    ("찾을 필요 없어", {FIND}, set()),
    ("찾아 주지 마", {FIND}, set()),
    ("찾는 것 말고 정리만 해", {FIND}, set()),
    ("인터넷 검색하지 마", {FIND}, set()),
    ("검색은 하지 말고 답해", {FIND}, set()),
    ("도구 검색 말고 차이점만 요약해 줘", {FIND}, {EXPLAIN}),
    ("공지문은 쓰지 마세요", {DRAFT}, set()),
    ("글은 쓰지 마세요", {DRAFT}, set()),
    ("답장을 써 주지 마", {DRAFT}, set()),
    ("번역하지 말고 요약해 줘", {DRAFT}, {EXPLAIN}),
    ("요약 말고 번역해 줘", {EXPLAIN}, {DRAFT}),
    ("요약은 필요 없어", {EXPLAIN}, set()),
    ("설명할 필요는 없어", {EXPLAIN}, set()),
    ("회의 일정을 잡지 마", {CALENDAR}, set()),
    ("회의 일정은 빼고 알려 줘", {CALENDAR}, set()),
    ("설명은 생략하고 답만 줘", {EXPLAIN}, set()),
    ("코드 짜지 말고 개념만 설명해 줘", {CODE}, {EXPLAIN}),
    ("코드가 아니라 글을 써 줘", {CODE}, {DRAFT}),
    ("'코드' 말고 '글'을 써 줘", {CODE}, {DRAFT}),
    ("테스트는 안 해도 돼", {CODE}, set()),
    ("출처 표시 없이 보내 줘", {SOURCE}, set()),
    ("Answer without searching", {FIND}, set()),
    ("Answer without a search", {FIND}, set()),
    ("Do not search the web", {FIND}, set()),
    ("Don't use any tools", {FIND}, set()),
    ("You don't have to translate the quotes", {DRAFT}, set()),
    ("No need to translate it", {DRAFT}, set()),
    ("Give me bullet points instead of a draft", {DRAFT}, set()),
    ("Don't write code, just explain the difference", {DRAFT, CODE}, {EXPLAIN}),
    ("There is no need to search the web", {FIND}, set()),
    ("No tests, please", {CODE}, set()),
    ("Answer without any further search", {FIND}, set()),
    ("검색하지 않아도 되니까 요약만 해 줘", {FIND}, {EXPLAIN}),
    # The refusal belongs to something else, or is none.
    ("찾지 못했어, 다시 찾아 줘", set(), {FIND}),
    ("코드 말고 글을 써 줘", {CODE}, {DRAFT}),
    ("공지를 써 줘 코드 말고", {CODE}, {DRAFT}),
    ("번역해 줘 요약하지 마", {EXPLAIN}, {DRAFT}),
    ("검색하고 지우지 마", set(), {FIND}),
    ("찾은 파일은 지우지 마", set(), {FIND}),
    ("출처를 빠뜨리지 마", set(), {SOURCE}),
    ("회의를 잊지 마", set(), {CALENDAR}),
    ("테스트가 통과하지 않고 멈춰", set(), {CODE}),
    ("요약만 하지 말고 분석도 해 줘", set(), {EXPLAIN}),
    ("테스트를 빠짐없이 돌려 줘", set(), {CODE}),
    ("회의 일정을 언제까지 말해 줄까?", set(), {CALENDAR}),
    ("테스트를 건너뛰지 말고 돌려 줘", set(), {CODE}),
    ("보고서 작성을 미루지 말고 끝내 줘", set(), {DRAFT}),
    ("테스트를 생략하지 마", set(), {CODE}),
    ("테스트 생략하지 말고 돌려 줘", set(), {CODE}),
    ("테스트를 생략하면 안 돼", set(), {CODE}),
    ("테스트 생략 없이 모두 돌려 줘", set(), {CODE}),
    ("출처를 빼먹지 말고 적어 줘", set(), {SOURCE}),
    ("검색을 멈추지 마", set(), {FIND}),
    ("환불을 받지 않아도 되나요", set(), {BILLING}),
    ("결제하지 않아도 되는지 알려 줘", set(), {BILLING}),
    ("메모지 마지막 장이야", set(), {VAULT}),
    ("코드에서 주석을 제외해 줘", set(), {CODE}),
    ("Don't forget to write the letter", set(), {DRAFT}),
    ("I don't understand the code", set(), {CODE}),
    ("I don't think the test is right", set(), {CODE}),
    ("I don't have the source", set(), {SOURCE}),
    ("The function no longer compiles the code", set(), {CODE}),
    ("No, search again", set(), {FIND}),
    ("there is no order confirmation", set(), {ORDERS}),
    ("There's no refund on my account", set(), {BILLING}),
    ("There were no tests in the folder", set(), {CODE}),
    ("why is there no test", set(), {CODE}),
    ("without delay search it", set(), {FIND}),
    ("Without further ado, or without further delay search it", set(), {FIND}),
    ("Do not delay the delivery", set(), {SHIPPING}),
)

# Requests without any marker word: nothing is known about them locally.
NO_MARKER = (
    "이거 왜 이래?", "계속해", "네", "ok", "고마워", "다음 주에 부산 가는 기차가 몇 시에 있어?", "3.5 곱하기 12는?",
    "화면이 하얗게 나와", "How do I get to the station?", "Continue", "Make it shorter", "비행기표 값이 얼마야?",
)

WRAPPED = ("{}", "{}.", "  {}  ", "({})")


def signals(text):
    return inputs.prepare(text).signals


class MarkerWordTests(unittest.TestCase):
    def test_tables_and_signals_list_the_same_words(self):
        listed = {group: set(words) for group, words in inputs.marker_words().items()}
        self.assertEqual(listed, {group: set(words) for group, words in WORDS.items()})
        self.assertEqual(list(inputs.SIGNALS), list(WORDS))  # names and their order are public
        self.assertEqual(sum(map(len, inputs.marker_words().values())), sum(map(len, WORDS.values())))

    def test_each_word_switches_its_group_on_alone(self):
        for group, words in WORDS.items():
            for word, sentence in words.items():
                with self.subTest(group=group, word=word):
                    for form in WRAPPED:
                        self.assertIn(group, signals(form.format(sentence)))
                    self.assertIn(group, signals(sentence.upper()))
                    others = tuple(entry for entry in inputs.SIGNALS[group]
                                   if word != (entry if isinstance(entry, str) else entry[0]))
                    with patch.dict(inputs.SIGNALS, {group: others}):
                        self.assertNotIn(group, signals(sentence))

    def test_a_korean_particle_may_follow_a_latin_word(self):
        for text, group in (("bug를 고쳐", CODE), ("inbox에 넣어", VAULT), ("meeting은 언제야", CALENDAR),
                            ("refund가 안 돼", BILLING), ("이tool로 해", FIND)):
            self.assertIn(group, signals(text), text)
        for text, group in (("bugle", CODE), ("debug_bug_id", CODE), ("test1", CODE), ("preorders", ORDERS),
                            ("éhi", GREETING)):
            self.assertNotIn(group, signals(text), text)


class EverydaySentenceTests(unittest.TestCase):
    def test_sentences_that_only_look_alike(self):
        self.assertGreaterEqual(len(EVERYDAY), 40)
        for group, sentence in EVERYDAY:
            with self.subTest(sentence=sentence):
                self.assertNotIn(group, signals(sentence))
                self.assertNotIn(group, signals(sentence.upper()))

    def test_every_wrong_reading_has_a_sentence_that_needs_it(self):
        for group, entries in inputs.SIGNALS.items():
            sentences = [sentence for name, sentence in EVERYDAY if name == group]
            for entry in entries:
                for phrase in (() if isinstance(entry, str) else entry[1:]):
                    with self.subTest(group=group, phrase=phrase):
                        shorter = tuple(part for part in entry if part != phrase)
                        kept = tuple(shorter if other is entry else other for other in entries)
                        with patch.dict(inputs.SIGNALS, {group: kept}):
                            self.assertTrue(any(group in signals(sentence) for sentence in sentences))

    def test_a_wrong_reading_does_not_hide_the_word_beside_it(self):
        for text, group in (("바코드를 읽는 코드를 짜", CODE), ("노트북에서 노트를 열어", VAULT),
                            ("메모리 얘기를 메모해", VAULT), ("대회의실을 잡아", CALENDAR),
                            ("교통정보 말고 학교회의", CALENDAR), ("Place the order by Friday", ORDERS),
                            ("공지문을 작성한 뒤 보내", DRAFT), ("오후회의", CALENDAR), ("어제주문", ORDERS),
                            ("큰 치수 재고가 있어?", ORDERS), ("전사회의 준비", CALENDAR),
                            ("공동작성 문서", DRAFT), ("자동작성 기능", DRAFT), ("수동작성 문서", DRAFT)):
            self.assertIn(group, signals(text), text)

    def test_no_marker(self):
        for text in NO_MARKER:
            item = inputs.prepare(text)
            self.assertEqual(item.signals, frozenset(), text)
            self.assertEqual(item.state, "Local intent descriptors: unspecified user request")


class RefusalTests(unittest.TestCase):
    def test_refused_and_wanted(self):
        for sentence, off, on in REFUSALS:
            with self.subTest(sentence=sentence):
                found = signals(sentence)
                self.assertEqual(found & off, set())
                self.assertLessEqual(on, found)


class LeakAndTimeTests(unittest.TestCase):
    def test_only_group_names_leave(self):
        for words in WORDS.values():
            for sentence in words.values():
                state = inputs.prepare(sentence).state
                names = state.removeprefix("Local intent descriptors: ").split(", ")
                self.assertLessEqual(set(names), set(inputs.SIGNALS))

    def test_long_input_stays_fast(self):
        size = 32768
        every = " 줘주줄 " + " ".join(word for words in WORDS.values() for word in words)
        inputs.prepare(every)  # the patterns are compiled once
        for unit in ("가", "a", " ", "찾", "찾지 마 ", "메모리", "바코드 ", "써", "써 ", "볼트 ", "볼트와   ", "주문을 ",
                     "don't search ", "no ", "not to a ", "회의 일정 ", "일정 시간 ", "order ", "in the right ",
                     "테스트 코드 ", "코드 리뷰를 ", "read ", "지 ", "찾아 ", "<", "0", "예 / "):
            # The last form holds every word, so no pattern is skipped.
            for text in ((unit * size)[:size], ("찾" + " " * size)[:size], ("써" + unit * size)[:size],
                         (unit * size)[:size - len(every)] + every):
                start = time.process_time()
                inputs.prepare(text)
                self.assertLess(time.process_time() - start, 1.0, repr(unit))


if __name__ == "__main__":
    unittest.main()
