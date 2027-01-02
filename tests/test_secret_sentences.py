"""Sentences that give a password or a code, and sentences that only talk about one.

The label tool keeps back every text in which has_secret_value finds something, so a wrong find costs as much as a
missed one. "|" stands inside values that look like a key and is taken out when the test runs.
"""

from pathlib import Path
import re
import time
import unittest

from decision_router import bulk, inputs, notices
from tests.test_hook_gate import HookCase


GUIDE = Path(__file__).resolve().parents[1] / "docs" / "hook-details.md"

TALKS = (
    # questions
    "비밀번호는 어디서 바꾸나요", "비밀번호를 잊어버렸는데 어떻게 하나요?", "비번이 뭐예요?", "와이파이 비번 아시는 분?",
    "비밀번호가 무엇인가요?", "비밀번호는 몇 자리예요?", "비번은 공용이에요?", "비밀번호는 누가 정한 거예요?",
    "비번이 생일이에요?", "인증번호는 언제 오나요", "보안 코드는 카드 뒷면에 있나요?", "핀번호를 바꾸려면 어디로 가요?",
    "OTP 기기를 잃어버리면 어떻게 하나요?", "API 키를 어디서 만드나요?", "토큰은 얼마나 오래 쓸 수 있어요?",
    "비밀번호를 SHA256으로 저장해도 되나요?", "아이디와 비밀번호를 둘 다 바꿔도 되나요?", "확인 코드가 2024년부터 바뀌었나요",
    "How do I reset my password?", "What is my password?",
    "Is the password the same for both sites?", "Do I need a passcode for the meeting?", "Where do I enter the verification code?",
    "Can I use the same password to log in on my phone?", "비밀번호는 전화번호 뒷자리예요?", "비번 뭐야?", "비밀번호를 생일로 바꿨는데 안전한가요",
    "CVC 3자리와 유효기간만 넣으면 결제되는 게 맞나요", "Where is the security code on an Amex? 4 digits on the front?",
    # complaints
    "비밀번호가 틀렸다고 나와요", "비밀번호를 맞게 넣었는데 틀렸대요", "인증번호가 안 와요", "인증번호를 3번 보냈는데 하나도 안 왔어요",
    "인증번호 6자리를 입력하라는데 칸이 안 보여요", "비밀번호가 invalid라고 떠요", "비밀번호 5회 오류로 잠겼어요", "비밀번호가 문제예요",
    "아이디 비번 둘 다 까먹었어요", "비번이 계속 틀리대요", "인증번호가 안 와서 주문 48213을 취소했어요", "비번 까먹음",
    "주문번호 20261231 인증번호가 안 와요", "인증번호가 1588-1234에서 오는데 스팸함으로 들어가요", "비번은 그대로예요",
    "비밀번호를 PC로 바꿨는데 앱에서는 안 돼요", "비밀번호를 앱으로 바꿨어요", "OTP가 30초마다 바뀌어서 못 넣겠어요",
    "공용 계정 admin / 개인 계정 kim 둘 다 잠겼어요", "인증 코드를 1234번째로 받음", "인증번호를 눌러도 반응이 없어요 1시간째예요",
    "비밀번호 3~4번 틀리면 잠겨요", "관리자 비밀번호가 아니에요", "the password is wrong", "My password is wrong!",
    "my password is not working", "It says the passcode is incorrect.", "I never got the verification code",
    "The verification code expired after 10 minutes", "the pin is broken", "Password (8-16 characters) is not accepted",
    "We sent the verification code to the number ending in 4821", "my password is too long for this field",
    "비밀번호가 바뀌었어요", "비밀번호가 유출되었습니다", "비번이 안보였어요", "비밀번호가 안보임", "비밀번호가 안보이고 별표만 나와요", "비밀번호가 왜이래요",
    "비번은 까먹었어요. 아이디는 kim1234예요", "아이디가 kim1234인데 비밀번호를 잊어버렸어요", "비밀번호 오류로 1588-1234에 전화했어요", "비번 오류로 1시간 잠김",
    "비밀번호가 원인이에요", "비번 안 바꾼 지 1000일 됐어요", "인증번호가 안 와요. 사번은 48291이에요", "인증번호가 안 와요. 금액은 48000입니다",
    "48000원 결제했는데 인증번호가 안 왔어요", "주문번호 482913 인증번호 문의입니다", "1544-1234 인증번호 문자가 안 와요", "로그인: 정상, 결제: 실패",
    "Google/Apple로 로그인하면 튕겨요", "접속 속도 300Mbps/500Mbps로 나옵니다", "The password is ugly to type on a phone", "My password was fine yesterday",
    "I had to reset my password to continue", "I ordered item 48213 and never got a verification code",
    "Order 48213 is missing the verification code",
    "Your verification code will arrive within 5 minutes", "Your zip code is 94103", "my password is weird",
    # requests and rules
    "비번 바꿔 주세요", "비밀번호는 필수입니다", "비밀번호는 8자 이상입니다", "비밀번호는 안전합니다", "비밀번호는 바꿔야 안전해요",
    "비밀번호는 90일마다 바꿔야 합니다", "비밀번호 8~16자로 바꿔 주세요", "비밀번호 보기 단추를 넣어 주세요",
    "비밀번호 최소 길이를 12자로 늘려 주세요", "비밀번호 대신 지문으로 들어가게 해 주세요", "비밀번호를 SMS로 보내지 말아 주세요",
    "비밀번호는 영문과 숫자 조합입니다", "비밀번호는 개인정보예요", "인증번호 유효 시간은 180초입니다", "인증번호 자동 입력이 되면 좋겠어요",
    "비밀번호는 1Password에 넣어 두었어요", "비밀번호: 8자 이상, 특수문자 1개 포함", "비밀번호: 필수 입력", "토큰 한도를 4096개로 늘려 주세요",
    "2단계 인증 코드를 꺼 주세요", "비밀번호 1,000개를 한 번에 바꾸는 기능이 필요해요", "token limit 4096", "Raise the token limit to 8192",
    "Please add a show password button", "Allow passwords longer than 16 characters", "The password is required.",
    "the password is case-sensitive", "Change your password to continue.", "access token v2.0 is out",
    "security code review for release 2026", "pin the message", "Connect the LED to pin 13", "pass the ball",
    "the passcode is on the back of the card", "password reset", "비밀번호는 서로 달라야 합니다", "비밀번호는 꼭 바꿔야.", "비밀번호는 바꾸래요",
    "설정 > 비밀번호 > 변경을 눌러 주세요", "비밀번호: 잊어버림", "비밀번호 : 영문, 숫자 포함 10자 이상", "비밀번호 변경일: 2026-12-31", "비번은 내일이에요 오늘은 근무입니다",
    "비밀번호는 SHA-256으로 저장합니다", "Password must be 8-64 characters", "Password: must be at least 8 characters", "PIN: 4 digits",
    # headlines
    "암호화폐 2000만원 돌파", "암호화폐 거래소 5곳 압수수색", "비밀번호 160억개 유출…당장 바꿔야", "은행권, OTP 없이 1000만원까지 이체",
    "비밀번호 없는 시대 온다", "양자컴퓨터 나오면 암호는 무너진다", "130년 된 암호, 마침내 풀렸다", "암호는 풀렸다",
    "카드 CVC 3자리까지 요구하면 사기입니다", "인증번호 알려 달라는 전화 90%는 사기", "최악의 비밀번호 TOP10 공개",
    "보안 코드 2026 공모전 개막", "패스워드는 이제 옛말이다", "Password manager raises 120 million dollars",
    "Passwords of 2026 are no better", "The password is dead", "최악의 비밀번호는 올해도 123456", "가장 많이 쓰는 비밀번호 123456",
    "Most common password of 2026 is still 123456",
    # reviews
    "암호를 푸는 장면이 이 영화의 전부다", "비밀번호를 맞히는 마지막 10분이 압권", "주인공이 암호 4개를 차례로 푼다",
    "이 영화의 암호는 사랑이다", "비밀번호가 뭔지 끝까지 안 알려 줘서 답답했다", "윤하 비밀번호 486 다시 들어도 좋네요",
    "The password scene was the best part of the film",
    # log lines and code
    "Failed password for root from 10.0.0.5 port 22 ssh2", 'FATAL: password authentication failed for user "postgres"',
    "ERROR 1045 (28000): Access denied for user 'root'@'localhost' (using password: YES)", "PASS: test_login (0.02s)",
    "--- PASS: TestLogin2 (0.02s)", "pass: 120, fail: 3", "prompt token: 512, completion token: 128", "token: null",
    "password: ********", "비밀번호: ****", "비밀번호는 ****입니다", "Your password is ********", "password is xxxx",
    "password: incorrect", "WARN password expires in 3 days",
    "2026-12-31 23:59:59 password reset requested", "invalid token at line 1204", "otp attempts=3 max=5",
    "password: str | None = None", '"password": ""', 'password = input("Password: ")', "password: process.env.DB_PASSWORD",
    "password=${DB_PASSWORD}",
    "if password == confirm_password:", "self.user, self.password = user, password", "password VARCHAR(255) NOT NULL",
    "API_KEY=your_api_key_here",
    '"password": "비밀번호를 입력해 주세요"', "token_ttl: 3600", "max_tokens=4096", "name = token[0].value.strip()",
    "secret: ${{ secrets.DEPLOY_KEY }}", "user=kim action=login status=401",
    # words about the state of a password that end like a name or another common password
    "Password: expired", "password: encrypted", "password: unchanged", "My password is blocked", "password is useless", "the password is missing",
    "password is randomly generated", "the password is ridiculously long", "my password was compromised", "password is visible on the screen",
    "my password is complicated", "the password is deactivated", "Password is autofilled",
    # a remark in brackets
    "비밀번호(8~16)를 입력하세요", "비밀번호(4자리)가 뭔가요", "비밀번호(영문+숫자)를 넣어도 안 돼요", "비밀번호(SHA256)로 저장하나요",
    "password (min. 8) is too short", "비밀번호( 8~16 )를 넣으세요", "Wi-Fi 비밀번호(WPA2)를 어떻게 바꾸나요", "비밀번호(최대20자)가 너무 짧아요",
    # "로" and "에" behind the word
    "비밀번호 1234 같은 쉬운 건 막아 주세요", "생일을 비밀번호로 쓰고 있어요", "1234를 비밀번호로 쓰지 마세요", "I use my birthday as my password",
    "1234를 비밀번호로 쓰면 안 되나요", "1234를 비밀번호로 설정할 수 있나요", "1234를 비밀번호로 쓰는 사람이 많아요", "never use 1234 as your password",
    "비밀번호에 1234 같은 연속 숫자는 안 된대요", "You should not use 1234 as the admin password", "never ever use 1234 as your password",
    "kim1234 비밀번호 까먹었어요", "인증번호 보내 주세요", "OTP 번호 입력이 안 돼요", "This is your one-time password", "비밀번호 404 오류", "비밀번호를 기존 것에서 바꾸고 싶어요",
    "비밀번호로 로그인했어요", "비밀번호에 8자 넣었어요", "인증번호로 3번 시도했어요", "OTP로 1000만원까지 이체돼요", "인증번호에 30초 걸려요",
    "비밀번호에는 대문자가 들어가야 하나요", "비밀번호에는 8자 이상 필요해요", "비밀번호만 3번 틀렸어요", "비밀번호란에 아무것도 안 써져요", "비밀번호로는 2026년부터 못 들어가요",
)

GIVES = (
    # a sentence with the value
    "비밀번호는 사랑해요10|04입니다", "비밀번호는 우리집12|34 입니다", "비밀번호는 무지개떡입니다", "비밀번호는 abc입니다",
    "비번은 abc예요", "비밀번호가 sunshine입니다", "와이파이 비번은 무지개떡이에요", "비번은 무지개야", "비밀번호는 '무지개떡'입니다",
    "비밀번호는 “qwer|1234”입니다", "비번은 qwer|1234에요", "비번이 kimchi인데 안 들어가져요", "비번은 그냥 admin이에요",
    "비밀번호는 04|12예요", "현관 비번은 12|34번이에요", "핀번호는 48|21이에요", "패스워드는 Korea|2026! 임",
    "비밀번호는 Abc|123! 입니다", "비번이 qwer|1234라고 했잖아요", "비밀번호 알려 드리면 qwer|1234입니다",
    "새 비밀번호는 내일부터 qwer|1234입니다", "비밀번호 admin입니다", "암호는 swordfish",
    "현관 비번은 *12|34#이에요", "카드 비밀번호 앞 두 자리는 48입니다", "비번은 영어로 rainbow예요", "my password is hunter|2", "my passcode is sunshine",
    "my pw is sunshine",
    "The Wi-Fi password is sunshine.", "the pwd is rainbow, thanks", "My PIN is 48|21", "the old password was rainbow|123",
    'the password is "correct horse battery"', "API 키는 zz-91|-aa-33 입니다", "인증키 48|2913", "my password's hunter|2",
    "The password for the guest Wi-Fi is latte|2027", "Your password has been reset to aX9|kQ2", "비번 20|26입니다",
    # the value behind a sign
    "비밀번호: 무지개", "비번 : 12|34", "암호: 무지개", "PW) qwer|1234", "비밀번호 - qwer|1234", "비밀번호 → qwer|1234",
    "비밀번호는 다음과 같습니다: qwer|1234", "비밀번호(임시): qwer", "password: hunter|2", "Password = correct horse",
    '{"user": "kim", "password": "hunter|2"}', "pass: hunter|2", "token: ab12|cd34ef56", "토큰: zz91|aa33bb55", "api key: abc",
    "mysql -u root --password=hunter|2", "ID/PW : kim/banana", "비밀번호>> qwer|1234", "The password is: hunter|2",
    "<password>hunter|2</password>",
    "db.password=tiger|77", "client_secret: zx81|ab77", "API 키 값: ab12|cd34ef", "passphrase: correct horse battery staple",
    # changed to, or only written behind the word
    "비밀번호는 sunshine으로 바꿨어요", "비밀번호를 qwer|1234로 변경해 주세요", "비번 00|00으로 초기화했어요",
    "비밀번호를 hunter|2로 설정했는데 로그인이 안 돼요", "I changed my password to hunter|2", "I changed my password to sunshine.",
    "Please reset the password to Welcome|1", "비번 1q2w|3e4r", "비밀번호 qwer|1234 안 먹혀요", "비번 우리집12|34",
    "password hunter|2 does not work", "비번qwer|1234",
    # the value before the word
    "qwer|1234가 비밀번호예요", "hunter|2 is my password",
    # codes
    "48|2913 인증번호입니다", "[48|2913] 은(는) 회원님의 인증번호입니다", "인증번호는 다음과 같습니다: 48|2913",
    "인증번호 [카카오톡 로그인] 48|2913", "[국민은행] 인증번호 [48|2913]을 입력해 주세요", "인증번호는 48|2913입니다", "인증번호 48|2913",
    "인증번호 6자리: 48|2913", "인증번호 왔어요! 48|2913", "48|2913이 인증번호예요", "인증 코드 48|2913을 입력하세요", "확인 코드: 48|29",
    "보안 코드는 48|2913이에요", "OTP 48|2913", "OTP 번호 48|2913 넣었는데 안 돼요", "인증번호 482|-913", "[카카오] 48|2913 인증번호",
    "인증번호가 도착했습니다.\n48|2913", "일회용 비밀번호 48|2913", "Your OTP is 48|2913", "Use 48|2913 as your verification code",
    "48|2913 is your verification code", "Your verification code for the shop is 48|2913", "G-48|2913 is your Google verification code",
    "Your one-time code is 482| 913", "one-time passcode: 48|29", "인증 코드: K7X|2PQ", "인증번호가 48|2913으로 왔어요",
    "[Web발신]\n인증번호 48|2913\n타인에게 알려 주지 마세요", "48|2913 is your shop OTP. Do not share it with anyone.", "Your WhatsApp code: 482|-913",
    # whatever word stands behind a value, it stays one
    "비번 rainbow|7 오류 나요", "인증번호 48|2913 에러", "비번 rainbow|7에서 안 넘어가요", "비번 rainbow|7 계정 확인 부탁해요", "my pw rainbow|7 error",
    "비번을 love|1004에서 love|2004로 바꿨어요", "비밀번호 12|34까지 넣었는데 안 돼요", "인증번호는 48|2913 같은데 안 돼요", "비밀번호를 기존 12|34에서 바꿨어요",
    "비번 rainbow|7 같이 너무 많이 썼나 봐요", "비밀번호는 rainbow|7 같이 쉬운 걸로 했더니 해킹당했어요", "인증번호 48|2913 같이 너무 길어요",
    # in front of the word, or behind a promise to send it
    "rainbow|7 비번입니다", "48|21 비번이에요", "12|34를 비밀번호로 쓰고 있어요", "12|34를 비밀번호로 설정해 주세요", "rainbow|7을 비밀번호로 쓰는데 안 돼요", "I use rainbow|7 as my password", "48|2913 is your one-time password",
    "I can not use rainbow|7 is my password", "I can't use rainbow|7 as my password", "인증번호 48|2913 시간 초과래요",
    "48|2913 OTP 번호입니다", "48|2913 was my verification code", "인증번호 문자 48|2913", "인증번호 알려드릴게요 48|2913", "인증 코드: K7X2PQ|9R3T",
    # an account together with its password
    "아이디 admin 비번 admin", "공용 계정 admin / Welcome|123 으로 로그인", "ID: kim / PW: 12|34", "아이디/비번 admin/admin",
    "테스트 계정 test01 / test|1234 입니다", "admin/Welcome|123으로 접속하세요", "user: admin pass: admin", "login admin / hunter|2",
    "로그인 정보: hong / tiger|77", "Login: admin / admin|123", "user=kim;password=banana",
    "id admin pw admin", "아이디는 kim이고 비밀번호는 apple입니다", "관리자 계정 root / toor|1234", "계정 admin / 12|34 로 로그인하세요",
    # the number on a card
    # words that end like "updated", "missing" or "probably"
    "Password: butterfly 로그인이 안 돼요", "비밀번호는 lovely입니다", "My password is beautiful", "ID: kim / PW: emily", "비번은 darling이에요",
    "I changed my password to firefly",
    # in brackets, and behind "로" or "에"
    "비밀번호(12|34)로 로그인이 안 돼요", "비번(tiger|99)으로 들어가세요", "my PIN (77|19) was rejected", "비밀번호로 tiger|99를 썼어요",
    "비밀번호에 tiger|99를 넣었어요", "인증번호로 71|9204가 왔는데 안 돼요", "비번(우리집10|04)로 안 돼요", "비번( tiger|99 )이 안 먹어요",
    "비밀번호에는 tiger|99를 넣었어요", "비번으로는 12|34", "비번에다 tiger|99 넣었어요", "비밀번호만 tiger|99로 바꿨어요", "비밀번호란에 tiger|99를 넣었어요",
    "인증번호로는 71|9204",
    "cvc 1|23", "CVC: 1|23", "카드 CVC는 1|23이에요", "cvv is 1|23", "카드 뒷면 보안 코드는 1|23입니다",
)

# The forms of the review that found the gap. Nothing of them may be sent.
FOUND = ("비밀번호는 사랑해요10|04입니다", "비밀번호는 우리집12|34 입니다", "비밀번호는 무지개떡입니다", "비밀번호는 abc입니다",
         "48|2913 인증번호입니다", "[48|2913] 은(는) 회원님의 인증번호입니다", "인증번호는 다음과 같습니다: 48|2913",
         "인증번호 [카카오톡 로그인] 48|2913", "비밀번호는 sunshine으로 바꿨어요", "비밀번호가 sunshine입니다", "my passcode is sunshine",
         "my pw is sunshine", "Use 48|2913 as your verification code", "48|2913 is your verification code", "아이디 admin 비번 admin",
         "pass: hunter|2", "token: ab12|cd34ef56", "cvc 1|23")


def whole(sentence):
    return sentence.replace("|", "")


def given(sentence):
    return inputs.has_secret_value(inputs.normalize_for_scan(sentence))


def marked(sentence):
    """Whether the hook would send the sentence as marked text."""
    return inputs.prepare(f"<route-input>{sentence}</route-input>", allow_excerpt=True).selected


class SentenceTests(unittest.TestCase):
    def test_the_lists_are_long_enough(self):
        for sentences in (TALKS, GIVES):
            self.assertGreaterEqual(len(set(sentences)), 60)
        self.assertLessEqual(set(FOUND), set(GIVES))

    def test_talking_about_a_password_gives_none(self):
        for sentence in TALKS:
            for form in ("{}", "{}.", "  {}", "[문의] {}"):
                with self.subTest(sentence=form.format(sentence)):
                    self.assertFalse(given(form.format(sentence)))
            self.assertEqual(bulk.screen(sentence)[1], "", sentence)

    def test_a_password_that_is_given_is_found(self):
        for sentence in map(whole, GIVES):
            for form in ("{}", "{}.", "안녕하세요. {}", "{}\n감사합니다"):
                with self.subTest(sentence=form.format(sentence)):
                    self.assertTrue(given(form.format(sentence)))
            self.assertEqual(bulk.screen(sentence, mask=True)[0], "", sentence)
            for sanitize in (False, True):
                item = inputs.prepare(f"<route-input>{sentence}</route-input>", allow_excerpt=True, sanitize_excerpt=sanitize)
                self.assertFalse(item.selected, sentence)
                self.assertNotIn(sentence, item.state)

    def test_a_value_counts_whatever_word_stands_behind_it(self):
        ends = (" 오류 나요", " 에러", "에서 안 넘어가요", "까지 넣었는데 안 돼요", "부터 안 돼요", " 계정 확인해 주세요", " 아이디 hong", " 같은데 안 돼요", "처럼 넣었는데 틀렸대요",
                " 버전이 바뀐 뒤로 안 돼요", "의 철자가 맞나요", "에 문제가 있어요", " 말고 다른 걸로 해 주세요", " error", " 지렁이가 나와요")
        for words, values in ((("비밀번호", "비번", "암호", "password", "pw", "비번이", "비밀번호를"), ("rainbow" + "7", "ab!" + "cd3", "12" + "34", "우리집10" + "04")),
                              (("인증번호", "인증 코드", "OTP", "verification code", "인증번호:"), ("48" + "29", "48" + "2913"))):
            for text in (f"{word} {value}{end}" for word in words for value in values for end in ends):
                self.assertTrue(given(text), text)

    def test_a_code_is_found_before_and_behind_every_word(self):
        korean = ("인증번호", "인증 번호", "인증 코드", "확인 코드", "보안 코드", "일회용 번호", "OTP")
        english = ("verification code", "one-time code", "security code", "login code", "OTP")
        for words, forms in (
            (korean, ("{w} {c}", "{w}: {c}", "{w}는 {c}입니다", "{w} [{c}]", "{w}({c})", "{w} {c}을 입력하세요", "{w} {c} 안 돼요", "{w}\n{c}",
                      "{w}는 다음과 같습니다: {c}", "{w} [카카오 로그인] {c}", "{w}가 도착했습니다.\n{c}", "{c} {w}입니다", "{c}이 {w}예요",
                      "[{c}] {w}입니다", "[{c}] 은(는) 회원님의 {w}입니다", "{c}은 네이버 {w}입니다.", "{c} {w}를 입력하세요")),
            (english, ("{w} {c}", "{w}: {c}", "Your {w} is {c}.", "Your {w} for the shop is {c}", "{w} {c} does not work",
                       "{c} is your {w}", "{c} is the {w} for your order", "Use {c} as your {w}.", "{c} is your shop {w}")),
        ):
            for word in words:
                for form in forms:
                    for code in ("48" + "29", "48" + "2913", "482" + "-913", "482" + " 913"):
                        with self.subTest(text=form.format(w=word, c=code)):
                            self.assertTrue(given(form.format(w=word, c=code)))

    def test_what_is_said_about_a_password_with_a_verb_is_no_value(self):
        pasts = ("바뀌었", "틀렸", "맞았", "길었", "만료됐", "유출되었", "잠겼", "풀렸", "보였", "안보였", "나왔", "안먹혔", "없었", "꼬였", "깜빡였", "까먹었", "몰랐", "늦었")
        ends = ("어요", "습니다", "는데", "네요", "대요", "다고 해요", "음", "죠", "나요", "거든요", "으면 좋겠어요", "어야 해요")
        stems = ("바뀌", "틀리", "보이", "안보이", "꼬이", "쌓이", "깜빡이", "다르", "길", "없", "안먹히", "만료되")
        links = ("고", "며", "지", "거든요", "던데", "네요", "는데", "나요", "니까")
        for subject in ("비밀번호가", "비번은", "암호도", "패스워드가", "인증번호가", "OTP가", "API 키가"):
            for form in [past + end for past in pasts for end in ends] + [stem + link for stem in stems for link in links]:
                for text in (f"{subject} {form}", f"{subject} {form}, 그래서 문의드려요"):
                    self.assertFalse(given(text), text)

    def test_a_link_is_judged_by_its_own_rule(self):
        link = "https://example.org/hook?token=" + "ab12" + "cd34"
        self.assertFalse(given(f"classify {link} failed"))
        self.assertEqual(bulk.screen(f"classify {link} failed"), ("", "personal data: link"))
        self.assertEqual(bulk.screen(f"classify {link} failed", mask=True), ("classify <URL> failed", ""))
        self.assertTrue(given(f"classify {link} password: " + "hunter" + "2"))

    def test_the_guide_names_the_forms_that_are_held_and_those_that_are_sent(self):
        text = GUIDE.read_text(encoding="utf-8")
        for title, held in (("막는 모양", True), ("막지 못하는 모양", False)):
            table = text.split(f"| {title} |", 1)[1].split("\n\n", 1)[0]
            examples = [example for row in table.splitlines()[2:] for example in re.findall("`([^`]+)`", row.split("|")[2])]
            self.assertGreater(len(examples), 10)
            for example in examples:
                with self.subTest(example=example):
                    self.assertIs(given(example), held)
                    self.assertIs(marked(example), not held)
                    self.assertEqual(bulk.screen(example)[0], "" if held else example)

    def test_the_guide_names_the_words_that_are_looked_for(self):
        section = GUIDE.read_text(encoding="utf-8").split("### 비밀번호와 인증번호를 알아보는 모양", 1)[1].split("| 막는 모양 |", 1)[0]
        for group, value in (("비밀번호", ": rainbow" + "7"), ("인증번호", " 48" + "2913"), ("키", ": a1" + "b2c3"), ("토큰", ": a1" + "b2c3"),
                             ("카드", " 1" + "23"), ("계정", " kim / rainbow" + "7")):
            words = re.findall("`([^`]+)`", re.search(f"^- {group}: (.+)$", section, re.M)[1])
            self.assertGreater(len(words), 1, group)
            for word in words:
                self.assertTrue(given(word + value), word)
                self.assertFalse(given(word), word)

    def test_the_guide_names_what_is_no_value(self):
        text = GUIDE.read_text(encoding="utf-8")
        never, behind_a_sign = (re.findall("`([^`]+)`", re.search(f"^- {start}: (.+)$", text, re.M)[1])
                                for start in ("값으로 보지 않는 말", "`:`나 `=` 뒤에 있을 때만 값으로 보는 말"))
        self.assertGreater(len(never), 10)
        for word in never + behind_a_sign:
            self.assertFalse(given(f"비번은 {word}"), word)
            self.assertFalse(given(f"비번 {word}"), word)
            self.assertIs(given(f"비밀번호: {word}"), word in behind_a_sign, word)
        self.assertTrue(given("비밀번호는 지평선입니다"))
        self.assertTrue(given("비번 바꿔 주세요 " * 501))
        self.assertFalse(given("비번 바꿔 주세요 " * 500))

    def test_marked_text_is_also_held_for_some_words_without_a_value(self):
        line = re.search("^- (`비밀번호`, `주민등록`, .+)$", GUIDE.read_text(encoding="utf-8"), re.M)[1]
        space, sign, last = line.split(". ", 2)
        for words, behind in ((space, (" 이야기", ":", "=")), (sign, (":", "="))):
            for word in set(re.findall("`([^`]+)`", words)) - {":", "="}:
                for end in behind:
                    self.assertFalse(marked(word + end), word + end)
        for text in (re.findall("`([^`]+)`", last)[0], "비밀번호: 열려라 참깨", "비밀번호: ****", "비번: null"):
            self.assertFalse(marked(text), text)
            self.assertEqual(bulk.screen(text), (text, ""))
        self.assertTrue(marked("비번 바꾸는 방법"))

    def test_long_and_repeated_text_stays_quick(self):
        size = 20000
        for unit in ("비번", "비번 ", "비번 '", "비번은", "비번은 ", "비번은 필수입니다 ", "비번은 8자 ", "비번은 qwer", "비번(", "비번 1", "비번 1년 ",
                     "pw ", "pw:", "pw: ", "pw=x:", "pw is ", "my pw is wrong ", "set pw to ", "password", "인증번호", "인증번호 ", "인증번호입니다",
                     "1234 인증번호 ", "인증번호 1234년 ", "주문 1234 인증번호입니다 ", "otp 1-", "1234 is your otps ", "code ", "cvc ", "cvc 1년 ",
                     "아이디 ", "아이디 a ", "아이디 a 비번 ", "id a/", "id a / b ", "a/", "a/b로 로그인 ", "로그인", "token:", "pass: ", "pass:1 ",
                     "암호화폐 2000만원 ", "a", "1", "1 ", "a1", "가", "가1", " ", "\n", "'", "(", "[", ":", "=", "/", "!", "는 "):
            for text in ((unit * size)[:size], ("비번" + unit * size)[:size], ("인증번호" + unit * size)[:size], ("id " + unit * size)[:size]):
                spent = []
                for _ in range(3):
                    start = time.process_time()
                    inputs.has_secret_value(text)
                    spent.append(time.process_time() - start)
                self.assertLess(min(spent), 0.1, repr(text[:16]))


class NothingIsSent(HookCase):
    def test_marked_text_with_a_password_or_code_stays_here(self):
        self.settings(allow_selected_text=True)
        for sentence in map(whole, FOUND):
            with self.subTest(sentence=sentence):
                result = self.hook(f"예/아니오 <route-input>{sentence}</route-input>", session=sentence)
                self.assertEqual(result, {"systemMessage": notices.text("text_held", "가")})
        self.assertEqual(self.opened, 0)


if __name__ == "__main__":
    unittest.main()
