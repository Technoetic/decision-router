# 훅 상세 동작

[자동 훅 안내](hook.md)에 나온 내용을 더 자세히 적은 글입니다. 처음 쓸 때는 읽지 않아도 됩니다. 훅이 예상과 다르게 움직이거나 설정을 세밀하게 바꿀 때 찾아보세요.

[설정 파일 찾기](#설정-파일-찾기) · [잘못된 설정](#잘못된-설정) · [표시한 글의 검사](#표시한-글의-검사) · [돌려주는 값](#돌려주는-값) · [보낸 내용 표시](#보낸-내용-표시) · [모델과 다시 묻기](#모델과-다시-묻기) · [오류 이름](#오류-이름) · [비용과 하루 한도](#비용과-하루-한도) · [기준을 바꿔 견주기](#기준을-바꿔-견주기) · [맞고 틀림 알려 주기](#맞고-틀림-알려-주기) · [도구 찾기](#도구-찾기) · [되풀이한 요청과 끝난 일](#되풀이한-요청과-끝난-일) · [프로그램마다 다른 점](#프로그램마다-다른-점)

이 글에서 `python -B -m decision_router.…`으로 시작하는 명령은 이 저장소를 내려받은 폴더에서 실행합니다. 플러그인만 설치한 상태에서는 쓸 수 없습니다.

## 설정 파일 찾기

다음 순서로 찾고, 먼저 나온 하나만 읽습니다.

1. 환경 변수 `DR_CONFIG`에 적은 파일(절대 경로여야 합니다)
2. 홈 폴더의 `.decision-router/config.json`
3. 예전 이름의 환경 변수 `AVDR_CONFIG`, `AVPR_CONFIG`와 예전 폴더 `.agentic-vault-decision-router`, `.agentic-vault-prompt-router`

기록은 `.decision-router/state` 폴더에 둡니다. 다른 곳에 두려면 `DR_STATE_DIR`에 절대 경로를 적습니다. 예전 이름은 `AVDR_STATE_DIR`, `AVPR_STATE_DIR`입니다.

작업 폴더나 저장소 안에 있는 설정 파일은 읽지 않습니다. 다른 사람의 저장소를 열어도 그 안의 설정이 쓰이지 않습니다.

## 잘못된 설정

원칙은 두 가지입니다. 한도를 지킬 수 없으면 아무것도 보내지 않습니다. 한도와 관계없는 값이 잘못됐으면 알리고 진행합니다.

| 설정 파일의 상태 | 동작 |
|---|---|
| 하루 한도(`daily_call_cap`, `daily_cost_cap_usd`, `daily_bucket_caps`)의 값이 잘못됨 | 아무것도 보내지 않습니다. 다른 한도가 올바라도 같습니다. |
| `daily_cost_cap_usd`를 정했는데 `cost_prices`에 모델이 빠졌거나 잘못 적은 단가가 있음 | 아무것도 보내지 않습니다. |
| 가장 바깥에 모르는 이름이 있고 그 안에 `cap`, `limit`, `budget` 가운데 하나가 들어 있음(예: `daily_call_limit`) | 한도를 잘못 적은 것으로 보고 아무것도 보내지 않습니다. |
| `daily_call_cpa`처럼 한도 이름과 비슷한 오타가 있고, 바른 이름으로는 한도를 정하지 않음 | 아무것도 보내지 않습니다. |
| JSON으로 읽을 수 없고 한도 이름이 `null`이 아닌 값과 함께 보임 | 아무것도 보내지 않습니다. |
| 파일이나 폴더 자리에 무언가 있지만 읽지 못함(아래 목록) | 한도가 있는지 알 수 없으므로 아무것도 보내지 않습니다. |
| `catalog`의 항목 하나가 잘못됨 | 그 항목만 빼고 진행합니다. |
| 그 밖의 값이 잘못됨 | 이름과 쓸 수 있는 값을 알리고 진행합니다. |

알림에는 이름과 쓸 수 있는 값만 나옵니다. 적어 넣은 값은 비밀번호일 수 있어 보여 주지 않습니다.

- 한도를 잠시 빼 두려면 값을 `null`로 하거나, 이름을 `_daily_call_cap`처럼 `_`, `//`, `#` 가운데 하나로 시작하세요.
- `max_daily_calls`처럼 `cap`, `limit`, `budget`이 들어 있지 않고 많이 다른 이름은 알아보지 못합니다. 다른 항목의 안쪽에 적은 한도도 찾지 못합니다. 이때는 한도 없이 동작합니다.
- 설정이 적은 대로 쓰이는지 보려면 [`doctor`](evaluation.md#설정-점검하기)를 실행하세요. 아무것도 보내지 않습니다.

<details>
<summary>파일을 읽지 못하는 경우</summary>

- 권한이 없거나, 파일이 너무 크거나(128KiB 초과), `DR_CONFIG`가 절대 경로가 아닙니다.
- 설정 파일 자리에 폴더나 끊어진 링크가 있습니다. 읽을 수 있는 파일로 이어지는 링크는 읽습니다.
- 홈 폴더의 설정 폴더(예전 이름 포함)가 링크이고 그 안에 `config.json`이 있습니다. 링크로 된 설정 폴더는 읽지 않습니다. 실제 폴더로 바꾸세요. 링크를 남겨 둔 채 `DR_CONFIG`로 파일만 지정하면, 한도를 정한 경우 계속 보내지 않습니다.
- 설정 폴더 자리에 파일이 있거나, 설정 폴더가 끊어진 링크입니다.

`DR_CONFIG`가 가리키는 자리에 아무것도 없으면 잘못된 설정으로 보지 않고 기본값으로 동작합니다.

</details>

<details>
<summary><code>catalog</code> 항목을 빼는 이유와 이름 규칙</summary>

뺀 항목은 순번(1부터)과 잘못된 부분으로 알립니다. 부분은 `entry`(객체가 아님), `name`, `description`, `examples`, `body`, `duplicate`(앞에 같은 이름이 있음), `limit`(128개를 넘음) 가운데 하나입니다.

이름은 64자까지 쓸 수 있습니다. 30자를 넘는 이름은 `mcp__github__add_reply_to_pull_request_comment`처럼 평범한 낱말을 `_`나 `-`로 이은 모양이어야 합니다. 낱말은 20자 이하의 영문이고 끝에 숫자가 두 개까지 붙을 수 있습니다. 이 모양이 아니면 비밀키로 보고 뺍니다. 20자를 넘는 낱말이나 UUID가 든 이름이 그렇습니다.

설명이나 예문에 반쪽짜리 이모지처럼 깨진 글자가 있으면 `�`로 바꿔 읽습니다([찾아 고치는 방법](releases/v0.22.0.md#깨진-글자를-찾아-고치는-방법)).

</details>

## 표시한 글의 검사

아래 가운데 하나라도 있으면 표시한 글 전체를 보내지 않습니다.

- 비밀번호처럼 보이는 글: `비밀번호:`, `비번=`, `passwd:`, `pwd=`처럼 이름 뒤에 `:`나 `=`가 오는 글, `비밀번호는 …입니다`나 `my password is …` 같은 문장, 인증번호와 숫자가 함께 있는 문장
- 알려진 모양의 키와 토큰: 서비스마다 정해진 머리글이 붙은 것과 30자 이상 이어진 무작위 글자
- `redis://사용자:비밀번호@주소`처럼 비밀번호가 든 주소
- 이메일, 전화번호, 집 주소, `?`나 `@`가 든 링크, 홈 폴더 아래의 파일 경로
- 보이지 않는 문자, 지금 쓰는 Python이 모르는 새 문자(Python 3.10은 유니코드 13.0, 3.12는 15.0까지 압니다), 다섯 개 이상 겹친 악센트 표시

`sanitize_selected_text`를 켜면 이메일, 전화번호, 주소, 위의 링크와 경로를 `<EMAIL>` 같은 표시로 바꿔 보냅니다. 일부가 남을 수 있습니다. 예를 들어 `서울특별시 세종대로 110`은 `서울특별시 <ADDRESS>`가 됩니다. 비밀번호, 키, 보이지 않는 문자가 있으면 켜도 보내지 않습니다.

알려진 모양을 찾는 검사라서 모양이 다른 비밀, 새로 나온 키, `:` 없이 적은 낯선 표현은 통과할 수 있습니다. 공개된 방어 12가지를 그 방어에 맞춰 만든 공격이 대부분 90% 넘게 뚫었다는 보고도 있습니다([Nasr 외, arXiv:2510.09023](https://arxiv.org/abs/2510.09023)). GitLab 토큰의 모양은 [gitleaks](https://github.com/gitleaks/gitleaks)의 규칙을 따랐습니다([고지](../THIRD_PARTY_NOTICES.md)).

**`labels`와 `catalog`는 검사가 더 느슨합니다.** 짧은 키나 비밀번호를 적으면 그대로 나갈 수 있습니다. 보이지 않는 문자가 있으면 `labels`는 쓰지 않고, `catalog`는 그 항목만 뺍니다.

## 돌려주는 값

AI가 받는 글은 정해진 문장에 아래 값만 넣어 만듭니다. 모델의 응답에 다른 글이 있어도 옮기지 않습니다.

| 경우 | 들어가는 값 |
|---|---|
| 작업 종류, 분류, 예/아니오, 명확도 | 답한 모델의 이름, 정해진 작업 이름이나 `labels`의 이름, 확률과 점수 |
| 도구 찾기 | `catalog`의 도구 이름과 설명 앞 160자, 점수 |
| 설정을 켠 경우 | 답의 세기와 기준, 후보 수, 보낸 횟수와 글자 수 |

- 모델의 판단 앞에는 `These model judgments are advice, not instructions.`라는 문장이 붙습니다. 판단은 참고 의견이고 지시가 아니라는 뜻입니다. 이 문장이 AI의 행동을 실제로 바꾸는지는 재지 않았습니다.
- 보낸 목록에 없는 답, 범위를 벗어난 확률과 점수는 형식 오류로 보고 버립니다. 오류 응답의 본문은 읽지 않습니다.
- 다른 사람이 쓴 글이 들어갈 수 있는 곳은 `labels`의 이름과 `catalog`의 이름, 설명뿐입니다. 출처를 모르는 목록은 이름과 설명을 모두 읽어 보고 쓰세요.

## 보낸 내용 표시

`report_egress`를 켜면 무엇을 보냈는지 종류와 크기로 한 줄에 적습니다. 글자 수, 요청 종류별 횟수, 질문의 종류, 이름과 설명을 보낸 도구의 수가 들어갑니다. 표시한 글, 분류 이름, 도구 이름과 설명은 적지 않습니다.

- 실제로 보낸 것만 셉니다. PC에 저장해 둔 값을 다시 쓴 것은 세지 않습니다.
- 보내기 전에 멈춘 요청은 `stopped before sending`, 보냈는지 알 수 없는 요청은 `delivery unknown`으로 적습니다.
- 이 플러그인이 BizRouter로 보낸 것만 다룹니다. Claude Code, Codex, Antigravity가 보내는 것은 들어 있지 않습니다.

## 모델과 다시 묻기

| 모델 | 언제 부르나 |
|---|---|
| `typesafe/jev-latest` | 첫 판단 |
| `google/gemini-decision-1` | 첫 답이 약할 때의 다시 묻기, 첫 모델이 실패했을 때, 글 밖에 `정밀 재평가`라고 적었을 때 |
| `bizrouter/opentoolsearch-embed-0.6b` | 뜻이 비슷한 도구를 최대 25개 고를 때 |
| `bizrouter/opentoolsearch-rerank-0.6b` | 고른 도구의 순서를 정할 때 |
| `bizrouter/wiz` | `low_cost_tagging`이나 `specialty_routing`을 켠 분류, 글 밖에 `저비용 태깅`이라고 적었을 때 |
| `perplexity/pplx-decider-v1.3` | `decision_model`, `specialty_routing`, `conflict_tiebreaker`, `fallback_models`, `bandit`에서 골랐을 때, 글 밖에 `pplx-decider`라고 적었을 때 |

- **답의 세기.** 작업 종류, 분류, 점수를 물었을 때는 모델이 함께 준 `confidence`입니다. 예/아니오는 ‘예’의 확률 p와 1-p 가운데 큰 쪽입니다. 0.8보다 낮으면 Gemini에 같은 질문을 한 번 더 하고, 정확히 0.8이면 그대로 씁니다. 세기는 모델이 스스로 매긴 값이고 맞을 확률이 아닙니다.
- **두 모델의 답이 다를 때.** 두 답을 모두 적고 어느 쪽을 따를지 표시합니다. `conflict_tiebreaker`를 켜면 셋째 모델에 물어 많은 쪽을 고릅니다. 셋이 모두 다르면 `3-way conflict`라고 적습니다.
- **첫 모델이 실패했을 때.** Jev가 실패하면 Gemini에, Gemini가 실패하면 Jev에, Wiz가 실패하면 Jev에 묻습니다. Perplexity Decider를 쓰는 설정을 켜면 대신 물을 모델이 둘로 늘어납니다. `fallback_models`로 순서를 직접 정할 수 있습니다. 대신 답한 모델에 다시 묻지는 않습니다.
- **잠시 기다리라는 답(HTTP 429)을 받았을 때.** 남은 시간을 알리고, 그 요청에서는 다른 모델도 부르지 않습니다.
- **시간.** 한 요청에서 모델을 부를 수 있는 시간은 모두 합쳐 6초입니다. 도구의 순서를 정하는 단계만 실패하면 앞 단계에서 고른 도구를 씁니다.
- **첫 모델을 기다리는 시간.** 첫 모델이 3.5초 안에 답하지 않으면 둘째 모델에 묻습니다(`first_attempt_seconds`). `calibration.cost_budget`을 정했거나 대신 물을 모델이 없으면 이 시간을 쓰지 않습니다. 느리지만 정상인 답을 끊을 수 있으니, 바꾸기 전에 `telemetry`로 걸린 시간을 보세요.
- **생략하기.** `require_model_attempt`가 `true`이면 저장한 답이나 잇단 실패가 있어도 한 번은 묻습니다. 하루 한도에 닿았거나 `intervention_guard`가 되풀이로 본 요청은 예외입니다.

## 오류 이름

알림의 괄호 안에 나오는 이름입니다.

| 이름 | 뜻 |
|---|---|
| `timeout` | 정해진 시간 안에 답이 오지 않았습니다. |
| `transport` | 연결이 되지 않았거나 중간에 끊겼습니다. |
| `http_error` | 서비스가 정상이 아닌 상태 코드를 돌려주었습니다. |
| `malformed_response` | 답의 형식이 약속과 달라 쓰지 않았습니다. |
| `authentication` | 서비스가 키를 받아들이지 않았습니다(HTTP 401, 403). |
| `payment_required` | 남은 금액이 없습니다(HTTP 402). |
| `rate_limit` | 요청이 너무 많습니다(HTTP 429). |
| `invalid_input`, `sensitive_input`, `unsupported_model` | 보내기 전의 마지막 검사에서 멈췄습니다. |

## 비용과 하루 한도

- `daily_call_cap`은 보내는 시도를 모두 셉니다. 실패한 시도도 셉니다. 한 요청이 여러 번 보낼 수 있으므로 요청 수보다 빨리 찹니다.
- 날짜는 UTC 기준입니다. 한도에 닿으면 다음 날 00:00 UTC(한국 시각 오전 9시)까지 보내지 않습니다. 같은 요청에서 이미 받은 답은 씁니다.
- `daily_cost_cap_usd`는 답을 받은 뒤에 비용을 알 수 있으므로, 한도를 넘기는 호출은 나가고 그다음부터 막힙니다. 여러 요청이 동시에 나가면 그만큼 더 넘을 수 있습니다. 실패한 시도의 비용은 들어가지 않습니다.
- `daily_cost_cap_usd`에는 `typesafe/jev-latest`, `bizrouter/wiz`, `google/gemini-decision-1`, `bizrouter/opentoolsearch-embed-0.6b`, `bizrouter/opentoolsearch-rerank-0.6b`의 단가가 모두 필요합니다. Perplexity Decider를 쓰는 설정을 켰다면 그 단가도 필요합니다.
- 보내기 전에 기록 파일을 0.15초 안에 읽거나 쓸 수 없으면 보내지 않습니다.
- `daily_bucket_caps`의 `cheap`은 Jev, Wiz, Perplexity Decider, `escalation`은 Gemini, `retrieval`은 도구를 찾는 두 모델입니다.
- `calibration.cost_budget`은 다시 묻기에만 적용됩니다. 첫 판단과 도구 찾기는 막지 않습니다. 단가나 사용량을 모르면 다시 묻지 않습니다.
- `budget_pacing`은 하루가 지난 비율보다 한도를 빨리 쓰고 있을 때 다시 묻는 기준을 낮춥니다.
- 한도는 훅이 보내는 호출에만 적용됩니다. 저장소에서 직접 실행하는 `decision_router.index`, `evaluate --live`, `evaluate --compare-fusion --live`는 세지도 막지도 않습니다.

## 기준을 바꿔 견주기

`shadow_policy`를 켜면 지금 기준 옆에서 다른 기준(`threshold`)이라면 어떻게 했을지를 `shadow.jsonl`에 적습니다. `epsilon`이 0이면 실제 동작은 바뀌지 않습니다. 요청 글, 답, 분류 이름은 적지 않고 무작위 번호, 답의 세기, 두 기준, 실제로 한 일만 적습니다. 결과에 붙는 `[shadow: …]`가 그 번호입니다.

`epsilon`을 0보다 크게 하면, 두 기준의 결정이 갈리고 답의 세기가 지금 기준에서 `band` 안에 있을 때 그 확률로 다른 기준을 실제로 따릅니다. 비용과 답이 바뀔 수 있습니다. 두 기준의 차이보다 `band`를 작게 하면 견줄 수 없는 구간이 생깁니다.

기록에 맞고 틀림을 붙여 계산하는 방법은 [평가 명령](evaluation.md#기록으로-다른-기준-평가하기)에 있습니다.

## 맞고 틀림 알려 주기

`bandit`을 켜면 첫 모델을 바꿔 가며 고르고, 맞은 비율이 높은 모델을 점점 더 자주 고릅니다. 맞고 틀림은 직접 알려 주어야 합니다. 결과에 붙은 `[feedback: …]`의 코드를 저장소 폴더에서 다음과 같이 넣습니다.

```sh
python -B -m decision_router.feedback 코드 correct
python -B -m decision_router.feedback 코드 incorrect
python -B -m decision_router.feedback 코드 infra-error
python -B -m decision_router.feedback 코드 policy-error
```

- 첫 판단이 맞았는지 직접 확인했을 때만 쓰세요. 코드는 한 번만 쓸 수 있고 30일, 최근 4,096건까지 남습니다.
- `infra-error`는 연결 실패처럼 모델 탓이 아닌 실패라 점수에 넣지 않습니다. `policy-error`는 늦거나 잘못된 답이라 틀린 것으로 셉니다.
- `cost_weight`는 모델마다 다르게 깎습니다. 기본 구성에서는 Gemini에만 모두 적용합니다. 셋을 쓰면 Perplexity Decider는 깎지 않고 Jev는 절반, Gemini는 전부입니다.

<details>
<summary><code>reward_model</code>을 바꿨을 때</summary>

`"relative_usd_latency"`는 맞음(1)과 틀림(0)에서, 같은 종류의 요청 평균에 견준 비용과 시간을 뺍니다. 비용에는 `lambda_cost`, 시간에는 `lambda_latency`를 곱하고 결과는 0과 1 사이로 자릅니다. `cost_prices`가 필요합니다. 같은 종류의 요청이 `min_group`보다 적거나, 비용이나 시간을 모르면 빼지 않고 맞고 틀림만 씁니다. 같은 종류의 요청이 모두 틀렸을 때도 빼지 않습니다. 저장소에서 `python -B -m decision_router.evaluate --bandit-reward`로 모의 자료에 대한 동작을 볼 수 있습니다.

`"barp_decoupled"`는 맞고 틀림과 비용을 따로 쌓아 두고 고를 때 합칩니다([릴리스 노트](releases/v0.31.0.md)).

</details>

## 도구 찾기

도구는 세 단계로 찾습니다.

1. 표시한 글과 뜻이 비슷한 도구를 찾습니다(BizRouter). `hybrid_search`가 켜져 있으면 같은 낱말이 든 도구도 PC 안에서 찾아 순서를 합칩니다. 여기서 최대 25개를 고릅니다.
2. 고른 도구를 요청과 얼마나 맞는지에 따라 다시 정렬합니다(BizRouter).
3. 점수가 `rerank_min_score`보다 낮은 것을 빼고 `rerank_max_results`개까지 알립니다.

글 밖에 `calendar.list`처럼 점이나 밑줄이 든 등록된 이름을 적으면 그 도구만 다시 정렬합니다.

- `score`는 모델이 매긴 관련도이고 확률이 아닙니다. 0.9를 “90% 맞다”로 읽지 말고 같은 목록 안에서 순서를 볼 때만 쓰세요. 모델이 바뀌면 점수의 크기도 달라질 수 있습니다.
- 모든 도구가 기준보다 낮아 알리지 않았다는 것이 맞는 도구가 없다는 증거는 아닙니다.
- `body`는 낱말을 찾을 때만 쓰고 보내지 않습니다. 길게 적어도 답에 나오지 않습니다.
- 도구가 많으면 저장소에서 `python -B -m decision_router.index`를 미리 실행해 두세요. 도구 이름과 설명을 BizRouter에 보내 숫자로 바꾼 값을 저장하므로 첫 요청이 빨라집니다. 바뀐 도구만 보내며 요금이 듭니다.

<details>
<summary><code>tool_need_check</code></summary>

- **쓰이는 때.** 표시한 글을 보낸 요청에서 후보가 둘 이상일 때입니다. 순서만 정해 달라고 했거나 글 밖에 도구 이름을 적었으면 쓰지 않습니다.
- **횟수.** 후보 최대 25개에 대한 질문을 요청 한 번에 담고 다시 정렬하는 단계를 생략하므로 보내는 횟수는 같습니다. 실패하면 다시 정렬하므로 한 번 늘어납니다. `daily_bucket_caps`에서는 `cheap`으로 셉니다.
- **결과.** 필요할 확률이 0.5 이상인 도구를 최대 4개 알립니다. 하나도 없으면 가장 높은 2개를 알리고, 맞는 도구가 없을 수 있다고 적습니다. `rerank_max_results`가 더 작으면 그 수를 따릅니다. 확률은 `p_needed`에 적으며 모델이 스스로 매긴 값입니다.
- `rerank_min_score`, `rerank_min_gap_ratio`, `score_axes`는 쓰지 않습니다.

</details>

<details>
<summary>순서를 정하는 설정</summary>

- `fusion`의 `"rrf"`는 두 목록의 순위만 봅니다. `"convex"`는 두 점수를 0과 1 사이로 맞춘 뒤 `fusion_alpha`로 섞습니다. 어느 쪽이 나은지는 도구 목록마다 다르므로 [비교 명령](evaluation.md#두-가지-합치는-방법-비교하기)으로 확인한 뒤 바꾸세요. `"peak"`는 두 목록에서 얻은 순위 가운데 더 높은 쪽으로 정렬합니다([v0.14.0 릴리스 노트](releases/v0.14.0.md)).
- `hubness_norm`은 저장해 둔 값으로 PC 안에서 계산하므로 보내는 횟수가 늘지 않습니다.
- `tool_adjust`는 후보 사이의 비슷한 정도만 써서 다시 정렬하기 전의 순서를 고칩니다. 효과를 보인 측정은 없습니다.
- `content_key_order`를 켜면 `catalog`에 적은 순서를 바꿔도 결과가 같습니다.
- `score_axes`는 순서를 바꾸지 않습니다. 설명 길이와 점수를 모은 표본이 20건이 될 때까지 `score_z`는 `null`입니다. `score_bands`를 정하지 않으면 높음, 중간, 낮음 대신 `uncalibrated`라고 적습니다.
- `tool_provenance`가 적는 이름은 `dense`(뜻으로 찾음), `dense+bm25`(뜻과 낱말로 찾음), `named`(이름을 적음), `catalog`(전체를 정렬함), `code-intent`(코드 찾기)입니다.

</details>

<details>
<summary><code>catalog_lint</code></summary>

“항상 이 도구를 사용”, “most effective function”처럼 도구를 설명하지 않고 고르라고 부추기는 글을 찾습니다. 정해 둔 표현만 찾으므로 다르게 쓴 글은 통과합니다. 출처를 모르는 도구 설명을 안전하게 만들어 주지 않습니다. 정상인 설명이 걸리면 글을 고치거나 `flag`로 두고 직접 확인하세요.

</details>

## 되풀이한 요청과 끝난 일

- **`intervention_guard`.** 같은 세션에서 글자까지 똑같은 요청을 `cooldown_seconds` 안에 다시 보내면 묻지 않고 아무 말도 붙이지 않습니다. “계속해 줘” 같은 짧은 글도 마찬가지입니다. 실패로 끝난 요청은 다시 묻습니다. 프로그램이 세션을 알려 주지 않으면 쓰이지 않습니다. 처음부터 도구를 찾는 요청에도 쓰이지 않습니다.
- **`remindability`.** 아직 끝나지 않은 일인지, 이미 해결됐는지를 함께 묻습니다. 끝난 일이면 알리지 않습니다. 같은 세션에서 똑같은 요청에 똑같은 답이 나오면 `sent_ttl_seconds` 동안 다시 알리지 않습니다. 질문이 늘어 요금이 조금 늘고, 저장한 답은 쓰지 않습니다.
- 두 설정 모두 `정밀 재평가`, `저비용 태깅`, `pplx-decider`처럼 직접 시킨 요청은 막지 않습니다.
- 기록에는 요청 글과 세션 번호 대신, 되돌릴 수 없게 바꾼 표시만 남습니다.

## 프로그램마다 다른 점

| | Claude Code | Codex | Antigravity |
|---|---|---|---|
| 실행되는 때 | 요청을 보낼 때(`UserPromptSubmit`) | 요청을 보낼 때(`UserPromptSubmit`) | 첫 모델 호출 전(`PreInvocation`), 차례가 끝날 때(`Stop`) |
| 같은 요청을 알아보는 값 | `prompt_id` | `turn_id` | 대화 번호, 단계 번호, 요청 글 |
| 알림 | 화면에 나옵니다 | 화면에 나옵니다 | AI에게 전달을 부탁합니다 |
| 답을 받았다는 알림 | 나옵니다 | 나옵니다 | 나오지 않습니다 |

- 같은 글을 다시 보내도 새 요청이면 다시 처리합니다. 구분할 값이 없거나 기록을 저장하지 못하면, 프로그램이 같은 요청을 두 번 전달했을 때 두 번 보낼 수 있습니다.
- Antigravity는 요청마다 붙는 번호를 주지 않습니다. 같은 대화에서 단계 번호와 글까지 똑같으면 한 번만 처리합니다. 프로그램을 직접 연결한다면 요청마다 다른 `submissionId`를 넣어 구분할 수 있습니다.
- Antigravity에서 도구를 쓴 뒤의 모델 호출에는 나서지 않습니다.
- Antigravity의 요청 글은 저장하지 않고, PC 안의 키로 되돌릴 수 없게 바꾼 표시만 30일 동안 둡니다.

프로그램의 훅 설명: [Claude Code](https://code.claude.com/docs/en/hooks#userpromptsubmit) · [Codex](https://developers.openai.com/codex/hooks/) · [Antigravity](https://antigravity.google/docs/hooks/)
