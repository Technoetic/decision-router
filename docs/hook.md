# 자동 훅 (decision-router-hook)

`decision-router-hook`은 따로 설치하는 선택 플러그인입니다. 요청을 보낼 때마다 저절로 실행되어, `<route-input>`과 `</route-input>`으로 표시한 글이 있는지 봅니다. 표시한 글이 있고 설정에서 보내기를 허락했으면 그 글만 판단 모델에 보내고, 받은 답을 Claude Code, Codex, Antigravity에 참고 의견으로 건넵니다.

표시한 글이 없으면 아무것도 보내지 않고, 조언도 기록도 남기지 않습니다(`ask_without_text`와 `boundaries`를 쓰지 않을 때). 여러 글을 한꺼번에 분류하려면 훅이 아니라 [글 분류 도구](label-many.md)를 쓰세요.

[설치](#설치) · [첫 설정](#첫-설정) · [글 표시하기](#글-표시하기) · [보내는 것과 보내지 않는 것](#보내는-것과-보내지-않는-것) · [알림](#알림) · [끄기와 제거](#끄기와-제거) · [전체 설정](#전체-설정) · [v0.33.0까지의 기본 동작과 그 결과](#v0330까지의-기본-동작과-그-결과)

## 설치

Python 3.10 이상이 필요하고, 터미널에서 `python`이라는 이름으로 실행되어야 합니다. `python3`만 있다면 [설치 안내](installation.md#python3만-있을-때)를 먼저 보세요.

**Claude Code**

```sh
claude plugin marketplace add Technoetic/decision-router
claude plugin install decision-router-hook@decision-router
```

이 훅은 Claude Code 2.1.330과 2.1.358에서 시험했습니다. 이보다 오래된 판이면 먼저 Claude Code를 올리세요.

**Codex**

```sh
codex plugin marketplace add Technoetic/decision-router
codex plugin add decision-router-hook@decision-router
```

Codex에서는 새 세션을 열고 `/hooks`에서 이 훅의 명령을 확인한 뒤 한 번 신뢰해야 합니다. 신뢰하기 전에는 실행되지 않습니다. 플러그인을 갱신한 뒤 다시 확인하라고 나올 수 있습니다.

**Antigravity**

```sh
agy plugin install https://github.com/Technoetic/decision-router
```

세 프로그램 모두 설치한 뒤 새 세션을 열어야 합니다. 판단 모델은 BizRouter라는 유료 서비스에 있으므로 환경 변수 `BIZROUTER_API_KEY`에 키가 있어야 합니다. 키를 만들고 넣는 방법은 [설치 안내](installation.md#bizrouter-키)에 있습니다.

이 플러그인을 설치하면 저장소 전체(약 3MB)가 복사됩니다. 그 안의 평가 프로그램과 시험은 훅이 실행하지 않습니다.

## 첫 설정

설정 파일은 홈 폴더의 `.decision-router/config.json`입니다(Windows에서는 `C:\Users\<이름>\.decision-router\config.json`). 저절로 만들어지지 않으므로 직접 만드세요. 아래처럼 세 가지만 적으면 됩니다.

```json
{
  "allow_selected_text": true,
  "daily_call_cap": 200,
  "catalog": [
    {"name": "calendar.search", "description": "주제나 사람 이름으로 회의를 찾는다"},
    {"name": "orders.status", "description": "주문 번호로 배송 상태를 확인한다"}
  ]
}
```

- `allow_selected_text`: 표시한 글을 BizRouter로 보내도 된다는 허락입니다. 이 줄이 없으면 표시해도 보내지 않습니다.
- `daily_call_cap`: 하루에 보내는 횟수의 한도입니다. 날짜는 UTC 기준이라 한국에서는 오전 9시에 바뀝니다.
- `catalog`: 후보로 삼을 도구 목록입니다. 위의 두 도구는 지어낸 것이니, 쓰고 있는 도구의 이름과 설명으로 바꾸세요. 128개까지 넣을 수 있습니다. 도구를 찾을 일이 없으면 이 항목을 빼세요.

## 글 표시하기

보낼 글을 `<route-input>`과 `</route-input>` 사이에 넣습니다. 한 요청에 한 번만 쓰고, 글은 앞뒤 빈칸을 빼고 1,600자까지입니다.

```text
<route-input>다음 주 화요일 디자인 회의가 몇 시인지 알려 줘</route-input>
```

표시한 글 바깥에 쓴 말로 무엇을 물을지 고릅니다. 바깥에 쓴 말은 보내지 않습니다.

| 바깥에 쓴 말 | 모델에 묻는 것 | 답 |
|---|---|---|
| 없음 | 어떤 종류의 일인가 | `answer`(바로 답하기), `write`(글쓰기), `code`(코드), `needs_tool`(도구 쓰기) |
| `도구 찾아 줘` | `catalog`에서 어떤 도구가 맞는가 | 점수가 높은 순서로 도구 이름과 설명, 최대 5개 |
| `예/아니오` | 표시한 문장이 맞는가 | ‘예’의 확률 |
| `명확도` | 부탁이 얼마나 분명한가 | 0에서 2 사이의 점수 |
| `분류해 줘`(설정에 `labels`가 있을 때) | `labels` 가운데 어느 것인가 | 분류 이름 |

- 모델은 `clarify`(무엇을 할지 알 수 없음)라고 답할 수도 있습니다. 이 답은 도움이 되지 않으므로 조언으로 건네지 않습니다. 알림에는 `알릴 것이 없음`이라고 나옵니다.
- 답이 `needs_tool`이고 `catalog`가 있으면 이어서 도구를 찾습니다.
- 도구의 점수가 모두 0.2보다 낮으면 도구를 알리지 않습니다. 기준은 `rerank_min_score`로 바꿉니다. 점수는 모델이 매긴 관련도이고 확률이 아닙니다.
- 답은 참고 의견입니다. 모델이 틀릴 수 있고, 도구를 실제로 쓸지는 Claude Code, Codex, Antigravity가 정합니다.

**걸리는 시간과 요금.** 한 번에 모델을 부를 수 있는 시간은 모두 합쳐 6초입니다. 훅이 시작되는 시간은 여기에 들지 않습니다. 보내는 횟수는 요청마다 다릅니다. 작업 종류만 물으면 1번이고, 첫 답이 약하면(0.8 미만) 둘째 모델에 한 번 더 묻습니다. 도구를 찾으면 처음에는 도구 설명까지 보내므로 3번 이상, 그다음부터 2번입니다. 2027-01-02에 글을 보내 도구를 찾은 62건에서 서비스가 답에 적은 요금은 한 건 평균 약 0.01원(도구 4개, 32건)과 0.06원(도구 30개, 30건)이었습니다. 단가는 [BizRouter 모델 가격표](https://bizrouter.ai/models)에서 확인하세요.

## 보내는 것과 보내지 않는 것

받는 곳은 `api.bizrouter.ai` 하나입니다.

| 언제 | 보내는 것 |
|---|---|
| 표시한 글이 있고 `allow_selected_text`가 켜져 있을 때 | 표시한 글과 정해진 질문 문장 |
| 도구를 찾을 때 | 위의 것과 `catalog`의 도구 이름, 설명, 예문 |
| 분류할 때 | 위의 것과 `labels`의 이름, 설명 |
| `ask_without_text`를 켰을 때, 표시한 글이 없는 요청에서 | 정해 둔 낱말이 글에 있는지 PC 안에서 찾아 붙인 이름(아래 설명). 글은 보내지 않습니다 |

다음은 보내지 않습니다.

- 표시하지 않은 글, 이전 대화, 파일 내용
- `catalog`의 `body`(PC 안에서 찾을 때만 씁니다)
- 백그라운드 작업이 끝났다는 알림처럼 프로그램이 스스로 시작한 차례. 설정과 관계없이 바로 끝냅니다.
- 비밀번호, 키, 인증번호, 연락처, 주소, 사용자 정보가 든 링크처럼 보이는 부분이 있는 글. 표시한 글 전체를 보내지 않고 알림을 띄웁니다.

> [!CAUTION]
> 비밀 검사는 알려진 모양만 찾습니다. 모양이 다른 비밀번호나 키는 그대로 나갈 수 있고, 이름이나 직무처럼 사람을 짐작하게 하는 글은 막지 않습니다. 밖에 보여도 되는 글만 표시하세요. `catalog`와 `labels`에는 비밀번호나 짧은 키를 적지 마세요. 표시한 글보다 검사가 느슨합니다.

검사하는 모양의 목록은 [훅 상세 동작](hook-details.md#표시한-글의-검사)에 있습니다.

## 알림

알림은 `Decision Router: `로 시작하고, 요청에 한글이 있으면 한국어로, 없으면 영어로 나옵니다. 마지막 줄의 알림만 빼고 같은 알림은 한 세션에 한 번만 나옵니다(프로그램이 세션을 알려 주지 않으면 매번 나옵니다). 어떤 알림이 나와도 원래 요청은 그대로 진행됩니다. Antigravity에서는 AI에게 전달을 부탁하는 방식이라 문구가 달라질 수 있습니다.

| 알림 | 뜻 | 할 일 |
|---|---|---|
| 환경 변수 BIZROUTER_API_KEY가 없어 모델에 묻지 못했습니다. | 키를 찾지 못했습니다. | [키를 만들어 넣고](installation.md#bizrouter-키) 프로그램을 다시 시작합니다. |
| BizRouter가 키를 받아들이지 않았습니다. | 키가 틀렸거나 지워졌습니다. | 키 값을 확인합니다. |
| BizRouter에 남은 금액이 없어 답을 받지 못했습니다. | 충전한 금액이나 한도를 다 썼습니다. | BizRouter의 **관리/설정 > 크레딧/요금**을 확인합니다. |
| 요청이 많아 BizRouter가 지금은 받지 않습니다. | 짧은 시간에 너무 많이 보냈습니다. | 알림에 나온 시간이 지난 뒤 다시 묻습니다. |
| BizRouter에서 쓸 수 있는 답을 받지 못했습니다(…). | 시간이 지났거나, 서비스가 고장 났거나, 답의 형식이 맞지 않습니다. 괄호 안은 오류 이름입니다([목록](hook-details.md#오류-이름)). | 한두 번이면 그대로 두고, 이어지면 잠시 꺼 둡니다. |
| <route-input>으로 표시한 글을 보내지 않았습니다. | `allow_selected_text`가 꺼져 있습니다. | 보내려면 알림에 나온 설정 파일에 `"allow_selected_text": true`를 넣습니다. |
| 표시한 글에 비밀번호, 연락처, 주소, 링크처럼 보이는 부분이 있어 보내지 않았습니다. | 비밀 검사에 걸렸습니다. | 그 부분을 빼고 다시 보냅니다. |
| 표시한 글을 보내지 않았습니다. <route-input>과 </route-input>을 한 번씩만 쓰고, 그 사이에 글을 1,600자까지 넣으세요. | 끝 표시(`</route-input>`)가 없거나, 표시가 둘 이상이거나, 비었거나, 너무 깁니다. | 한 번만 표시하고 끝 표시를 넣습니다. 길면 줄입니다. |
| 정해 둔 하루 한도에 닿아 더 보내지 않았습니다. | `daily_call_cap` 같은 한도만큼 썼습니다. 도구를 찾던 중이었다면 그때까지 찾은 도구는 AI에 건넸습니다. | 다음 날(UTC)까지 기다리거나 알림에 나온 설정을 바꿉니다. |
| 설정 파일의 … 값을 쓸 수 없습니다. | 값이 정해진 범위 밖입니다. 뒤에 ‘고칠 때까지 아무것도 보내지 않습니다’가 붙으면 한도를 지킬 수 없는 상태이고, ‘이 값은 빼고 진행합니다’가 붙으면 그 값만 쓰지 않습니다. | 알림에 나온 범위로 고칩니다. |
| 설정 파일의 …는 없는 이름이라 한도로 쓸 수 없습니다. | `daily_call_limit`처럼 한도로 보이지만 없는 이름을 적었습니다. 고칠 때까지 아무것도 보내지 않습니다. | `daily_call_cap`으로 바꿉니다. |
| 기록 폴더(…)를 쓸 수 없습니다. | 폴더가 깨졌거나, 링크이거나, 쓸 권한이 없습니다. | 환경 변수 `DR_STATE_DIR`에 다른 폴더를 적거나 그 폴더를 지웁니다. 지우면 새로 만듭니다. |
| 표시한 글을 …에 보내 물었습니다. 답: …. | 정상입니다. 답과 서비스가 적어 준 요금이 함께 나옵니다. 물을 때마다 나오며 Claude Code와 Codex에서만 보입니다. | 없음 |

## 끄기와 제거

**잠시 끄기**

| 프로그램 | 끄기 | 다시 켜기 |
|---|---|---|
| Claude Code | `claude plugin disable decision-router-hook@decision-router` | `claude plugin enable decision-router-hook@decision-router` |
| Codex | `/plugins`를 열고 이 플러그인에서 스페이스 키 | 같은 방법 |
| Antigravity | 아래 방법을 쓰거나 제거합니다 | |

어느 프로그램에서든 설정 파일의 `allow_selected_text`를 `false`로 바꾸면 더는 글을 보내지 않습니다. `ask_without_text`를 켰다면 그것도 `false`로 바꾸세요. 아무것도 표시하지 않는 것만으로도 보내는 일은 없습니다.

**제거**

```sh
claude plugin uninstall decision-router-hook@decision-router
codex plugin remove decision-router-hook@decision-router
agy plugin uninstall decision-router-hook
```

**제거해도 남는 것.** 홈 폴더의 `.decision-router` 폴더는 지워지지 않습니다. 설정, 기록, 캐시(다시 계산하지 않으려고 둔 값)가 들어 있습니다. 더 쓰지 않으면 폴더째 지우세요. v0.14.0 이하를 쓴 적이 있으면 예전 이름의 폴더 `.agentic-vault-decision-router`와 `.agentic-vault-prompt-router`도 남아 있을 수 있습니다. 세 폴더를 Claude Code, Codex, Antigravity가 함께 쓰므로, 한 프로그램에서만 제거했다면 지우지 마세요.

기록에는 요청 글, 답 글, 키가 들어가지 않습니다. 오래된 기록은 훅이 다시 실행될 때 지우므로 제거한 뒤에는 그대로 남습니다.

| `state` 폴더의 파일 | 내용 | 언제 생기나 | 보관 |
|---|---|---|---|
| `submissions.sqlite3` | 같은 요청을 두 번 처리하지 않으려는 표시, 이미 보여 준 알림 | 글을 표시했을 때 | 30일 |
| `vectors.sqlite3` | 도구 설명을 숫자로 바꾼 값 | 도구를 찾을 때 | 30일 |
| `daily_usage.sqlite3` | 날짜별 보낸 횟수와 예상 비용, 자주 나온 도구 | 하루 한도나 `usage_boost_cap`을 정했을 때 | 날짜별 집계 40일 |
| `telemetry.jsonl`, `shadow.jsonl` | 걸린 시간, 모델 이름, 판단의 세기 | `telemetry`, `shadow_policy`를 켰을 때 | 각각 256KB까지 |
| `decision_cache.sqlite3`, `circuit.sqlite3` | 받은 답, 잇단 실패 | `decision_cache_ttl`, `circuit_failure_threshold`를 정했을 때 | 답은 512개까지 |
| `bandit.sqlite3` | 모델별 맞고 틀린 횟수 | `bandit`을 켰을 때 | 확인 코드 30일 |
| `intervention.sqlite3`, `sent.sqlite3`, `boundaries.sqlite3` | 되풀이한 요청을 알아보는 표시 | `intervention_guard`, `remindability`, `boundaries`를 켰을 때 | 각각 1,024개까지 |
| `catalog_digest_v2.json`, `score_axes_samples.json` | 도구 목록의 지문, 점수와 글 길이 | `catalog_digest`, `score_axes`를 켰을 때 | 기간 제한 없음 |

## 전체 설정

여기에 적힌 설정은 모두 `config.json`의 가장 바깥에 적습니다. 적지 않으면 기본값을 씁니다. 대부분은 바꿀 필요가 없습니다.

### 처음에 볼 다섯 가지

| 이름 | 기본값 | 쓸 수 있는 값 | 하는 일 |
|---|---|---|---|
| `allow_selected_text` | `false` | `true`, `false` | 표시한 글을 보내도 되는지 정합니다. |
| `daily_call_cap` | `null` | `null`, 1~100000의 정수 | 하루에 보내는 횟수의 한도입니다. `null`이면 한도가 없습니다. |
| `catalog` | 없음 | 도구 목록(최대 128개) 또는 `"agentic-vault"` | 후보로 삼을 도구입니다. `"agentic-vault"`를 적으면 Agentic Vault 플러그인의 명령 네 개를 씁니다. |
| `rerank_min_score` | `0.2` | `null`, -1000000~1000000의 수 | 점수가 이보다 낮은 도구는 알리지 않습니다. `null`이면 거르지 않습니다. |
| `sanitize_selected_text` | `false` | `true`, `false` | 이메일, 전화번호, 주소를 `<EMAIL>` 같은 표시로 바꿔 보냅니다. 비밀번호와 키가 든 글은 켜도 보내지 않습니다. |

`catalog`의 항목 하나에는 다음을 적습니다.

| 이름 | 필요 | 내용 |
|---|---|---|
| `name` | 예 | 1~64자의 영문자, 숫자, 한글, `_` `.` `:` `/` `-`. 첫 글자는 영문자, 숫자, 한글 |
| `description` | 예 | 1~500자의 설명 |
| `examples` | 아니요 | 이 도구가 필요한 부탁의 예. 8개까지, 하나에 160자까지 |
| `body` | 아니요 | 4,000자까지의 긴 설명. PC 안에서 찾을 때만 쓰고 보내지 않습니다 |

잘못 적은 항목은 그 항목만 빼고 진행합니다. 뺀 항목의 순번과 잘못된 부분을 알려 줍니다.

### 언제 무엇을 물을지

| 이름 | 기본값 | 쓸 수 있는 값 | 하는 일 |
|---|---|---|---|
| `ask_without_text` | `false` | `true`, `false` | 표시한 글이 없을 때도 v0.33.0처럼 묻습니다. 낱말로 붙인 이름만 보내므로 [잘 맞지 않습니다](#v0330까지의-기본-동작과-그-결과). |
| `labels` | `{}` | 빈 객체 또는 분류 2~32개(설명은 1~200자) | 부탁에 ‘분류’나 ‘태그’ 같은 말이 있으면 이 가운데 하나를 고르게 합니다. |
| `boundaries` | `null` | `null`, `false`, 객체 | 규칙 파일로 어떤 주제에 나서지 않을지 정합니다. 그 자체로는 아무것도 보내지 않습니다([설명](#boundaries)). |
| `intervention_guard` | `null` | `null`, `false`, 객체 | 같은 세션에서 똑같은 글을 다시 보내면 묻지 않습니다([항목](#묶음-설정의-항목)). |
| `remindability` | `null` | `null`, `false`, 객체 | 아직 끝나지 않은 일인지 함께 묻고, 이미 끝난 일이면 알리지 않습니다([항목](#묶음-설정의-항목)). |
| `require_model_attempt` | `true` | `true`, `false` | 물을 때마다 모델을 한 번은 부릅니다. `false`로 하고 `decision_cache_ttl`이나 `circuit_failure_threshold`를 정하면 생략할 수 있습니다. |

### 하루 한도와 비용

| 이름 | 기본값 | 쓸 수 있는 값 | 하는 일 |
|---|---|---|---|
| `daily_cost_cap_usd` | `null` | `null`, 0보다 크고 1000000 이하인 수 | 하루 예상 비용의 한도(달러)입니다. 모델 다섯 개의 단가를 `cost_prices`에 모두 적어야 쓸 수 있습니다. |
| `daily_bucket_caps` | `null` | `null` 또는 `cheap`, `escalation`, `retrieval`에 1~100000의 정수 | 첫 판단, 다시 묻기, 도구 찾기의 하루 횟수를 따로 제한합니다. |
| `cost_prices` | `{}` | 모델 이름마다 `input`, `output` 단가 | 비용을 어림하는 데 쓰는 단가입니다. 100만 토큰에 몇 달러인지 적습니다. |
| `budget_pacing` | `null` | `null` 또는 객체 | 하루 한도를 빨리 쓰고 있으면 다시 묻는 일을 줄입니다. 하루 한도가 있어야 합니다([항목](#묶음-설정의-항목)). |

처음에는 숫자 하나로 되는 `daily_call_cap`을 권합니다. 한도는 로컬에서 세는 값이고 실제 청구액과 다를 수 있습니다.

### 어느 모델에 묻고 언제 다시 물을지

| 이름 | 기본값 | 쓸 수 있는 값 | 하는 일 |
|---|---|---|---|
| `decision_model` | `null` | `null`, `"typesafe/jev-latest"`, `"perplexity/pplx-decider-v1.3"` | 먼저 물을 모델입니다. `null`이면 Jev입니다. |
| `low_cost_tagging` | `false` | `true`, `false` | `labels`로 분류할 때 더 싼 `bizrouter/wiz`에 묻습니다. |
| `specialty_routing` | `false` | `true`, `false` | 짧은 분류는 Wiz, 예/아니오와 800자 이상의 글은 Perplexity Decider, 나머지는 첫 모델에 묻습니다. |
| `conflict_tiebreaker` | `false` | `true`, `false` | 두 모델의 답이 다르면 셋째 모델에 한 번 더 묻고 많은 쪽을 고릅니다. |
| `calibration` | `null` | `null` 또는 객체 | 첫 답이 얼마나 약할 때 다시 물을지 정합니다([항목](#묶음-설정의-항목)). |
| `bandit` | `null` | `null` 또는 객체 | 맞고 틀림을 알려 준 기록에 따라 첫 모델을 바꿔 가며 고릅니다([항목](#묶음-설정의-항목)). |
| `shadow_policy` | `null` | `null` 또는 객체 | 다시 묻는 기준을 바꿨다면 어땠을지 기록합니다([항목](#묶음-설정의-항목)). |

### 느리거나 실패할 때

| 이름 | 기본값 | 쓸 수 있는 값 | 하는 일 |
|---|---|---|---|
| `first_attempt_seconds` | `3.5` | `null`, 0.5~5.5의 수 | 첫 모델을 기다리는 시간(초)입니다. 그 안에 답이 없으면 둘째 모델에 묻습니다. `null`이면 첫 모델이 6초를 다 쓸 수 있어 둘째 모델에 물을 시간이 남지 않습니다. |
| `fallback_models` | `null` | `null` 또는 모델 이름 1~3개의 목록 | 첫 모델이 실패하면 대신 물을 모델의 순서입니다. `null`이면 Jev와 Gemini가 서로 대신합니다. |
| `circuit_failure_threshold` | `0` | 0~20의 정수 | 이만큼 잇달아 실패하면 잠시 부르지 않습니다. 0이면 쓰지 않습니다. |
| `circuit_cooldown_seconds` | `20` | 1~300의 수 | 위에서 부르지 않는 시간(초)입니다. |
| `circuit_allowed_fails` | `null` | `null`, 0~20의 정수 | 이 수를 넘게 실패해야 멈춥니다. `circuit_failure_threshold`가 0보다 클 때만 쓰고, `null`이면 그 값을 따릅니다. |
| `decision_cache_ttl` | `0` | 0~86400의 수 | 같은 질문의 답을 다시 쓰는 시간(초)입니다. 표시한 글에 대한 답은 저장하지 않으므로, `ask_without_text`를 켜고 `require_model_attempt`를 `false`로 했을 때만 호출이 줄어듭니다. |
| `decision_cache_delta` | `0.05` | 0보다 크고 0.5 이하인 수 | 저장한 답을 얼마나 까다롭게 다시 쓸지 정합니다. 작을수록 드물게 씁니다. |

### 도구 찾기

`catalog`가 있을 때만 씁니다.

| 이름 | 기본값 | 쓸 수 있는 값 | 하는 일 |
|---|---|---|---|
| `rerank_max_results` | `5` | 1~10의 정수 | 알려 줄 도구의 최대 수입니다. |
| `rerank_min_gap_ratio` | `null` | `null`, 0보다 크고 1 이하인 수 | 1위 점수에 이 수를 곱한 값보다 낮은 도구를 뺍니다. |
| `tool_need_check` | `false` | `true`, `false` | 후보마다 “이 요청에 필요한가?”를 Jev에 묻고, 필요하다고 한 것만 최대 4개 알립니다. 표시한 글이 있을 때만 씁니다([비교](measurements.md#도구를-고르는-두-방법)). |
| `hybrid_search` | `true` | `true`, `false` | 뜻이 비슷한 도구와 낱말이 같은 도구를 함께 찾습니다. |
| `fusion` | `"rrf"` | `"rrf"`, `"convex"`, `"peak"` | 두 가지로 찾은 순서를 합치는 방법입니다. |
| `fusion_alpha` | `0.5` | 0~1의 수 | `"convex"`에서 뜻이 비슷한 쪽에 두는 무게입니다. |
| `rrf_k` | `60` | 1~1000의 정수 | `"rrf"`에서 순위 차이를 얼마나 완만하게 볼지 정합니다. |
| `hubness_norm` | `"off"` | `"off"`, `"csls"`, `"qbnorm"` | 어떤 요청에나 자꾸 올라오는 도구의 점수를 낮춥니다. |
| `exact_name_fast_path` | `false` | `true`, `false` | 등록한 도구 이름을 그대로 적으면 찾지 않고 그 도구만 알립니다. |
| `usage_boost_cap` | `0` | 0~1의 수 | 자주 나온 도구를 이 비율까지만 앞으로 당깁니다. |
| `tool_adjust` | `null` | `null`, `false`, 객체 | 서로 비슷한 도구를 보고 후보의 순서를 조금 고칩니다([항목](#묶음-설정의-항목)). |
| `content_key_order` | `false` | `true`, `false` | 점수가 같을 때 적은 순서 대신 내용으로 순서를 정합니다. |
| `familiarity` | `null` | `null` 또는 객체 | 요청이 등록한 도구와 얼마나 가까운지 세 단계로 나누는 기준입니다([항목](#묶음-설정의-항목)). |
| `ood_escalate` | `false` | `true`, `false` | 등록한 도구와 너무 먼 요청에는 도구를 알리지 않습니다. |
| `catalog_lint` | `"off"` | `"off"`, `"flag"`, `"drop"` | “항상 이 도구를 쓰세요”처럼 선택을 부추기는 설명을 찾아 표시하거나(`flag`) 뺍니다(`drop`). |
| `catalog_digest` | `false` | `true`, `false` | 도구 목록이 지난번과 달라졌으면 알립니다. |
| `score_axes` | `false` | `true`, `false` | 점수 옆에 설명 길이의 영향을 뺀 점수를 함께 적습니다. |
| `score_bands` | `null` | `null` 또는 `high`와 `medium`(각각 -1000000~1000000의 수, `high`가 `medium` 이상) | 위 점수를 높음, 중간, 낮음으로 나누는 기준입니다. |
| `code_search` | `false` | `false` 또는 객체 | 함수의 정의나 호출한 곳을 찾는 부탁에 쓸 도구를 정합니다. 표시한 글에는 쓰지 않으므로 `ask_without_text`를 켰을 때만 효과가 있습니다([사용법](evaluation.md#3-코드-탐색-도구-연결하기)). |

### 결과 표시와 기록

| 이름 | 기본값 | 쓸 수 있는 값 | 하는 일 |
|---|---|---|---|
| `report_detail` | `false` | `true`, `false` | 답이 얼마나 센지와 다시 묻는 기준, 도구 후보를 추린 과정을 적습니다. |
| `report_egress` | `false` | `true`, `false` | 무엇을 몇 글자, 몇 번 보냈는지 한 줄로 적습니다. 글 자체는 적지 않습니다. |
| `report_verification` | `false` | `true`, `false` | 형식 검사를 통과한 답의 수를 적습니다. |
| `tool_provenance` | `false` | `true`, `false` | 도구마다 무엇으로 찾았는지 적습니다. |
| `telemetry` | `false` | `true`, `false` | 걸린 시간, 모델, 사용량을 PC 안의 파일에 기록합니다. |

위의 네 가지 `report_…`와 `tool_provenance`는 AI가 받는 글에 들어가고 화면에는 나오지 않습니다.

### 묶음 설정의 항목

값이 객체인 설정의 안쪽 항목입니다. `enabled`가 있는 것은 `true`로 적어야 켜집니다.

<details>
<summary><code>calibration</code>: 언제 다시 물을지</summary>

`calibration`에 적은 모델 이름은 `typesafe/jev-latest`, `bizrouter/wiz`, `google/gemini-decision-1`, `perplexity/pplx-decider-v1.3` 가운데 하나여야 쓰입니다.

| 이름 | 기본값 | 쓸 수 있는 값 | 하는 일 |
|---|---|---|---|
| `quality_dial` | `"balanced"` | `"cost"`, `"balanced"`, `"quality"` | 다시 묻는 기준과 횟수를 한꺼번에 정합니다. 차례로 0.6과 0번, 0.8과 1번, 0.9와 2번입니다. |
| `threshold` | `0.8` | 0보다 크고 1 이하인 수 | 답의 세기가 이보다 낮으면 다시 묻습니다. `quality_dial`보다 먼저입니다. |
| `max_escalations` | `1` | 0~4의 정수 | 한 요청에서 다시 묻는 최대 횟수입니다. `quality_dial`보다 먼저입니다. |
| `cost_budget` | `null` | `null`, 0 이상의 수 | 한 요청의 예상 비용(달러)이 이보다 커지면 다시 묻지 않습니다. `cost_prices`가 필요합니다. |
| `escalation_thresholds` | `{}` | 모델 이름마다 0보다 크고 1 이하인 수(8개까지) | 모델마다 기준을 따로 정합니다. |
| `group_thresholds` | `{}` | 묶음 이름마다 0보다 크고 1 이하인 수(16개까지) | 한글, 영문 같은 글자 종류마다 기준을 따로 정합니다. |
| `min_margin` | `null` | `null`, 0~1의 수 | 1위와 2위 답의 차이가 이보다 작으면 다시 묻습니다. |
| `models` | `{}` | 모델 이름마다 구간 1~64개(8개까지) | 모델이 말한 세기를 실제로 맞은 비율로 바꾸는 표입니다. |
| `venn_abers` | `{}` | 모델 이름마다 구간 1~64개(8개까지) | 맞을 확률의 아래값과 위값을 적은 표입니다. |
| `arbitrage_gate` | 꺼짐 | `enabled`, `max_width`(0~1, 기본 0.25), `min_p0`(0~1, 기본 0.8) | `venn_abers` 구간이 넓거나 아래값이 낮으면 다시 묻습니다. |
| `failure_dependence` | `{}` | 모델 이름마다 다른 모델과 함께 틀릴 비율(0~1) | 첫 모델과 함께 틀리는 일이 적은 모델에 다시 묻습니다. |
| `profile_meta` | `{}` | 모델 이름마다 `fitted_at`, `samples` | `models` 표를 언제 몇 건으로 만들었는지 적습니다. |
| `profile_max_age_days` | `null` | `null`, 0보다 크고 3650 이하인 수 | 표가 이보다 오래됐으면 `doctor`가 알립니다. |

이 표를 만드는 명령은 [평가 명령](evaluation.md#다시-묻는-기준-정하기)에 있습니다.

</details>

<details>
<summary><code>bandit</code>, <code>shadow_policy</code>: 모델과 기준을 바꿔 가며 견주기</summary>

`bandit`

| 이름 | 기본값 | 쓸 수 있는 값 | 하는 일 |
|---|---|---|---|
| `enabled` | `false` | `true`, `false` | 켭니다. |
| `arms` | Jev, Gemini | Jev, Gemini, Perplexity Decider 가운데 2~3개 | 바꿔 가며 물을 모델입니다. |
| `discount` | `1` | 0.5~1의 수 | 1보다 작으면 최근 결과를 더 크게 봅니다. |
| `cost_weight` | `0.1` | 0~1의 수 | 비싼 모델의 점수를 얼마나 깎을지 정합니다. |
| `prior_alpha`, `prior_beta` | `1` | 0보다 크고 1e100 이하인 수 | 기록이 없을 때의 출발값입니다. |
| `reward_model` | `"legacy"` | `"legacy"`, `"relative_usd_latency"`, `"barp_decoupled"` | 맞고 틀림에 비용과 시간을 어떻게 섞을지 정합니다. |
| `lambda_cost`, `lambda_latency` | `0.1` | 0~1의 수 | 비용과 시간에 두는 무게입니다. |
| `group_window_seconds` | `86400` | 60~86400의 수 | 서로 견줄 요청을 모으는 시간(초)입니다. |
| `min_group` | `2` | 2~16의 정수 | 견주는 데 필요한 최소 건수입니다. |

`shadow_policy`

| 이름 | 기본값 | 쓸 수 있는 값 | 하는 일 |
|---|---|---|---|
| `enabled` | `false` | `true`, `false` | 켭니다. |
| `threshold` | `0.7` | 0보다 크고 1 이하인 수 | 견줘 볼 기준입니다. |
| `epsilon` | `0` | 0~0.5의 수 | 0보다 크면 이 확률로 견줘 볼 기준을 실제로 씁니다. |
| `band` | `0.1` | 0~0.5의 수 | 지금 기준에서 이만큼 안쪽일 때만 `epsilon`을 씁니다. |

맞고 틀림을 알려 주는 방법은 [훅 상세 동작](hook-details.md#맞고-틀림-알려-주기)에 있습니다.

</details>

<details>
<summary><code>budget_pacing</code>, <code>intervention_guard</code>, <code>remindability</code>, <code>tool_adjust</code>, <code>familiarity</code></summary>

| 이름 | 기본값 | 쓸 수 있는 값 | 하는 일 |
|---|---|---|---|
| `budget_pacing.enabled` | `false` | `true`, `false` | 켭니다. |
| `budget_pacing.step_size` | `0.25` | 0보다 크고 5 이하인 수 | 한 번에 얼마나 조절할지 정합니다. |
| `budget_pacing.max_threshold_drop` | `0.15` | 0~0.4의 수 | 다시 묻는 기준을 최대 이만큼 낮춥니다. |
| `budget_pacing.tail_quantile` | `0.9` | 0.5~0.99의 수 | 비싼 재질문의 비용을 어느 수준으로 볼지 정합니다. |
| `budget_pacing.tail_cost_guard` | `true` | `true`, `false` | 남은 금액이 그 비용보다 적으면 다시 묻지 않습니다. |
| `intervention_guard.enabled` | `false` | `true`, `false` | 켭니다. |
| `intervention_guard.cooldown_seconds` | `900` | 0보다 크고 86400 이하인 수 | 같은 글을 이 시간(초) 안에 다시 보내면 묻지 않습니다. |
| `intervention_guard.resolved_ttl_seconds` | `86400` | 0보다 크고 604800 이하인 수 | 두 모델의 답이 같았던 글은 이 시간(초) 동안 묻지 않습니다. |
| `remindability.enabled` | `false` | `true`, `false` | 켭니다. |
| `remindability.sent_ttl_seconds` | `86400` | 0보다 크고 604800 이하인 수 | 같은 의견을 이 시간(초) 동안 다시 알리지 않습니다. |
| `tool_adjust.enabled` | `false` | `true`, `false` | 켭니다. |
| `tool_adjust.max_neighbors` | `16` | 1~64의 정수 | 함께 볼 비슷한 도구의 수입니다. |
| `tool_adjust.max_rank_drop` | `1` | 0~10의 정수 | 순위가 내려갈 수 있는 최대 칸입니다. |
| `tool_adjust.max_score_drop_ratio` | `0.1` | 0~1의 수 | 점수가 내려갈 수 있는 최대 비율입니다. |
| `tool_adjust.vote_weight` | `0.2` | 0~1의 수 | 비슷한 도구를 얼마나 크게 볼지 정합니다. |
| `familiarity.k` | `5` | 1~25의 정수 | 가장 가까운 도구 몇 개로 잴지 정합니다. |
| `familiarity.familiar_max` | `0.25` | 0~2의 수 | 거리가 이 이하이면 익숙한 요청입니다. |
| `familiarity.related_max` | `0.5` | 0~2의 수(`familiar_max` 이상) | 거리가 이 이하이면 관련 있는 요청, 넘으면 먼 요청입니다. |

</details>

#### boundaries

`boundaries`는 어떤 주제에서 훅이 나서지 않을지를 TOML 파일로 정합니다. 주제는 글에 정해 둔 낱말이 있는지로 PC 안에서 알아봅니다. 항목은 `enabled`(기본 `false`), `path`(규칙 파일의 절대 경로, 켤 때 필요), `default`(맞는 규칙이 없을 때. `"allow"`, `"ask"`, `"deny"` 가운데 하나, 기본 `"deny"`)입니다.

```json
{
  "boundaries": {"enabled": true, "path": "C:/Users/me/.decision-router/boundaries.toml", "default": "allow"}
}
```

- `deny`: 묻지 않고 조용히 있습니다. `ask`: 승인을 먼저 받으라는 말을 붙입니다. `allow`: 평소대로 합니다. 여럿이 맞으면 `deny`, `ask`, `allow` 순서로 먼저입니다.
- 표시한 글이 없어도 규칙을 봅니다. 이때 `deny`는 조용히 있고 `ask`는 PC 안에서 만든 말만 붙입니다. 아무것도 보내지 않습니다.
- `default`를 적지 않으면 규칙에 없는 주제는 모두 `deny`입니다.
- 파일이 없거나, 잘못됐거나, 256KiB를 넘으면 모두 `deny`로 봅니다.
- 이 훅은 도구의 실행을 막지 못합니다. 되돌리기 어려운 일의 승인은 Claude Code, Codex, Antigravity에서 받으세요.

[규칙 파일의 예](boundaries.example.toml)에 적을 수 있는 주제 이름은 다음과 같습니다. `ask_without_text`를 켰을 때 글 대신 보내는 이름도 이것입니다.

`find tools or information`, `compare or rank candidates`, `calendar or meetings`, `tomorrow`, `morning`, `orders or stock`, `shipping or delivery`, `billing or payment`, `vault notes or inbox`, `source or evidence`, `draft or rewrite`, `code or tests`, `explain or summarize`, `classification or tagging`, `binary judgment`, `rubric score`, `greeting or conversation`

### 기본값을 모두 적은 예

<details>
<summary>53개 설정을 기본값으로 적은 파일</summary>

그대로 복사해도 설정 파일이 없을 때와 똑같이 동작합니다. 바꿀 것만 남기고 지우는 편이 읽기 쉽습니다.

```json
{
  "allow_selected_text": false,
  "daily_call_cap": null,
  "catalog": [],
  "rerank_min_score": 0.2,
  "sanitize_selected_text": false,
  "ask_without_text": false,
  "labels": {},
  "boundaries": null,
  "intervention_guard": null,
  "remindability": null,
  "require_model_attempt": true,
  "daily_cost_cap_usd": null,
  "daily_bucket_caps": null,
  "cost_prices": {},
  "budget_pacing": null,
  "decision_model": null,
  "low_cost_tagging": false,
  "specialty_routing": false,
  "conflict_tiebreaker": false,
  "calibration": null,
  "bandit": null,
  "shadow_policy": null,
  "first_attempt_seconds": 3.5,
  "fallback_models": null,
  "circuit_failure_threshold": 0,
  "circuit_cooldown_seconds": 20,
  "circuit_allowed_fails": null,
  "decision_cache_ttl": 0,
  "decision_cache_delta": 0.05,
  "rerank_max_results": 5,
  "rerank_min_gap_ratio": null,
  "tool_need_check": false,
  "hybrid_search": true,
  "fusion": "rrf",
  "fusion_alpha": 0.5,
  "rrf_k": 60,
  "hubness_norm": "off",
  "exact_name_fast_path": false,
  "usage_boost_cap": 0,
  "tool_adjust": null,
  "content_key_order": false,
  "familiarity": null,
  "ood_escalate": false,
  "catalog_lint": "off",
  "catalog_digest": false,
  "score_axes": false,
  "score_bands": null,
  "code_search": false,
  "report_detail": false,
  "report_egress": false,
  "report_verification": false,
  "tool_provenance": false,
  "telemetry": false
}
```

</details>

설정을 잘못 적었을 때의 동작, 설정 파일을 찾는 순서, 도구를 찾는 과정처럼 더 자세한 내용은 [훅 상세 동작](hook-details.md)에 있습니다.

## v0.33.0까지의 기본 동작과 그 결과

v0.33.0까지는 설치만 하면 요청마다 모델을 불렀습니다. 글은 보내지 않고, 정해 둔 낱말이 글에 있으면 붙는 이름만 보냈습니다. 예를 들어 “회의 공지문을 써 줘”에서는 `calendar or meetings`와 `draft or rewrite`만 나갔습니다. 그래서 모델은 요청을 보지 못한 채 답했습니다.

2027-01-02에 v0.33.0의 기본 설정으로 실제 서비스에 물은 결과입니다. 요청 64건은 시험용으로 지어낸 것이고, PC 한 대에서 한 번만 쟀습니다.

| 요청 | 건수 | 모델이 작업 종류를 맞힌 수 | 낱말만 보는 로컬 규칙이 맞힌 수 |
|---|---:|---:|---:|
| 이름이 하나라도 붙은 요청 | 22 | 12 | 13 |
| 이름이 하나도 붙지 않은 요청 | 42 | 8 | 8 |

이름이 붙지 않은 42건에는 모두 `clarify`(무엇을 할지 알 수 없음)가 돌아왔습니다. 8건은 그것이 마침 정답이었던 경우입니다. 돈을 내고 물은 답이 PC 안의 간단한 규칙보다 낫지 않았습니다. 같은 모델(Jev)에 같은 64건을 글 전체로 물었을 때는 58건을 맞혔습니다.

그래서 v0.34.0부터는 표시한 글이 있을 때만 묻습니다. 예전 동작은 `"ask_without_text": true`로 되살릴 수 있지만, 위와 같은 결과를 얻게 됩니다. 이때도 이름이 하나도 붙지 않으면 보내지 않고, `clarify`는 건네지 않습니다.

이 훅이 Claude Code, Codex, Antigravity의 일을 더 낫게 만든다는 증거는 없습니다. v0.33.0에서는 Claude Code에 맡긴 작은 일의 결과가 훅이 있을 때와 없을 때 같았습니다. v0.34.0의 기본 동작으로는 아직 견주지 않았습니다. 다른 측정과 조건은 [측정 기록](measurements.md)에 있습니다.
