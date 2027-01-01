# Decision Router

<a href="https://github.com/Technoetic/decision-router/releases/tag/v0.33.0"><img src="docs/art/release.svg" alt="v0.33.0 릴리스"></a> <a href="docs/installation.md"><img src="docs/art/python.svg" alt="Python 3.10 이상 설치 안내"></a> <a href="https://github.com/Technoetic/decision-router/actions/workflows/test.yml"><img src="docs/art/checks.svg" alt="GitHub Actions 테스트 결과"></a>

평소처럼 프롬프트를 입력하면 로컬 훅이 원문은 남기고 의도 표지만 추출해 **문서 작성에는 Jev가 작업 유형을 판단하고, 일정 조회에는 OpenToolSearch가 쓸 만한 도구를 찾습니다.** 결과를 받은 Claude Code, Codex 또는 Antigravity CLI(`agy`)가 원래 작업을 이어갑니다. 단독으로 설치하거나 [Agentic Vault](https://github.com/Technoetic/agentic-vault)와 함께 설치해 쓸 수 있으며, 별도 슬래시 명령 없이 작동합니다.

> [!IMPORTANT]
> v0.2.0부터 여섯 모델에 필요한 키는 **`BIZROUTER_API_KEY` 하나**입니다. Python 3.10 이상과 표준 라이브러리를 사용하며, 플러그인을 활성화하면 새 제출마다 외부 요청을 시도해 과금될 수 있습니다. 검색 뒤 재정렬이나 Jev 뒤 재평가가 이어지면 한 제출에서 모델을 여러 번 호출합니다. 하루 호출 수나 예상 비용에 상한이 필요하면 `daily_call_cap` 또는 `daily_cost_cap_usd`를 설정하세요. 호스트를 시작할 환경에 키를 설정하고, Codex는 <kbd>/hooks</kbd>에서 설치한 훅을 확인하세요. [설치 및 활성화 안내](docs/installation.md)

<!-- md-viz:start:main-example -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/art/routing-example-dark.svg">
  <img src="docs/art/routing-example.svg" width="640" alt="Decision Router가 세 가지 실제 프롬프트를 로컬에서 최소화해 모델로 연결하는 예시. 회의 공지문 작성 요청은 원문 대신 calendar or meetings, draft or rewrite 표지 2종만 Jev에 보내 task: write를 받습니다. 내일 오전 회의 일정 검색은 calendar or meetings, find tools or information, morning, tomorrow 표지 4종으로 Embed와 Rerank를 거쳐 calendar.list를 제안합니다. sk-live 비밀키가 든 선택 구간은 로컬에서 차단되어 classification or tagging 표지로만 판정합니다">
</picture>
<!-- md-viz:end:main-example -->

[빠른 시작](#빠른-시작) · [어떤 모델이 호출되나](#어떤-모델이-호출되나) · [어떤 데이터가 전송되나](#어떤-데이터가-전송되나) · [선택 설정](#선택-설정) · [검증](#검증) · [라이선스](#라이선스)

## 빠른 시작

1. 호스트를 시작할 터미널 환경에 `BIZROUTER_API_KEY`를 설정하고 값 노출 없이 확인합니다.

```sh
python -c "import os; print('configured' if os.getenv('BIZROUTER_API_KEY', '').strip() else 'missing')"
```

2. 사용하는 호스트 CLI에 플러그인을 설치합니다.

| 호스트 | 설치 명령 | 상세 안내 |
|---|---|---|
| Claude Code | `claude plugin marketplace add Technoetic/decision-router` 실행 후 `claude plugin install decision-router@decision-router` | [Claude Code](docs/installation.md#claude-code) |
| Codex CLI | `codex plugin marketplace add Technoetic/decision-router` 실행 후 `codex plugin add decision-router@decision-router` | [Codex CLI](docs/installation.md#codex-cli) |
| Antigravity CLI | `agy plugin install https://github.com/Technoetic/decision-router` | [Antigravity CLI](docs/installation.md#antigravity-cli) |

3. 새 세션을 열고 “회의 공지문을 써 줘”나 “내일 오전 회의 일정을 찾아 줘”처럼 평소대로 프롬프트를 제출합니다.
4. 선택 설정을 점검하거나 도구 벡터를 미리 준비하려면 체크아웃한 저장소에서 아래 명령을 실행합니다.

```sh
python -B -m decision_router.doctor
python -B -m decision_router.index
```

### 기능 빠른 찾기

| 원하는 작업 | 사용할 명령·기능 | 안내 |
|---|---|---|
| 6개 모델 분기·재검토·폴백 구조 확인 | 기본 자동 라우팅 (`s < 0.8` Gemini 재평가, 6초 제한) | [어떤 모델이 호출되나](#어떤-모델이-호출되나) |
| 원문 차단·`<route-input>`·전송 내역 점검 | `allow_selected_text`, `sanitize_selected_text`, `report_egress` | [어떤 데이터가 전송되나](#어떤-데이터가-전송되나) |
| 하루 호출·비용 상한과 버킷·페이싱 제한 | `daily_call_cap`, `daily_cost_cap_usd`, `daily_bucket_caps`, `budget_pacing` | [하루 상한과 잘못된 설정](#하루-상한과-잘못된-설정) |
| 도구 검색 튜닝·필요 여부 판정·설명 점검 | `fusion`, `hubness_norm`, `tool_need_check`, `catalog_lint`, `code_search` | [도구 검색과 카탈로그 점검](#도구-검색과-카탈로그-점검) |
| 보정 프로필 적합·기준 인증·섀도 OPE 평가 | `fit_profile`, `certify`, `evaluate --ope`, `evaluate --monitor` | [선택 설정](#선택-설정) · [검증](#검증) |
| 분포 변화에 따른 강도별 오류 위험 진단 | `decision_router.score_shift` (오프라인, 인증 아님) | [진단 안내](docs/score-shift.md) |
| 오프라인 회귀·예산·호스트 설치 검증 | `decision_router.evaluate`, `decision_router.gate`, `scripts/verify_hosts.py` | [검증](#검증) |

## 어떤 모델이 호출되나

<!-- md-viz:start:architecture -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/art/architecture-dark.svg">
  <img src="docs/art/architecture.svg" width="640" alt="호스트 3종을 로컬 훅이 여섯 모델에 연결한다. API 키는 BIZROUTER_API_KEY 하나 · Python 3.10+ 표준 라이브러리. Claude Code, Codex CLI, Antigravity (agy) → 로컬 라우터 (hook.py · 6초 제한): 판단 · 예산, 입력 최소화, 도구 검색 → BizRouter API (api.bizrouter.ai): 판단 모델 4종, 검색 모델 2종">
</picture>
<!-- md-viz:end:architecture -->

| 입력 예시 | 호출 모델 | 호스트에 돌아오는 결과 |
|---|---|---|
| “회의 공지문을 써 줘” | `typesafe/jev-latest` | 작성·코딩·일반 대화의 작업 유형. 공지문은 호스트가 작성합니다. |
| “내일 오전 회의 일정을 찾아 줘” | `bizrouter/opentoolsearch-embed-0.6b` | 카탈로그에서 찾은 도구 후보. 후보가 여럿이면 재정렬합니다. 캘린더 도구는 개인 카탈로그에 등록하세요. |
| “도구 후보 재정렬 calendar.list calendar.search” | `bizrouter/opentoolsearch-rerank-0.6b` | 등록된 두 후보를 요청과의 관련도 순으로 정렬한 목록. |
| “저비용 태깅 …” | `bizrouter/wiz` | 짧은 입력을 지정한 분류표의 태그로 분류합니다. `low_cost_tagging`을 켜면 분류·태깅 요청에서 자동으로 선택합니다. |
| “정밀 재평가 …” | `google/gemini-decision-1` | 명시적으로 요청한 문항의 판정. 1차 판단 강도가 0.8 미만인 경우에도 같은 문항을 한 번 재평가합니다. |
| “pplx-decider …” 또는 `decision_model`·`specialty_routing`·`conflict_tiebreaker` | `perplexity/pplx-decider-v1.3` | 262K 문맥과 낮은 단가로 `noul`(예·아니오)·긴 선택 구간(800자 이상) 1차 판단, 또는 Jev↔Gemini 의견 충돌 시 2-of-3 타이브레이커를 수행합니다. |

일반 검색은 최대 25개 후보를 고른 뒤 후보가 둘 이상이면 재정렬하며, `calendar.list`처럼 구분자가 있는 등록 도구를 직접 지정하면 해당 후보만 재정렬합니다. 한 제출에서 모델을 호출할 수 있는 시간은 총 **6초**이며, 2단계 재정렬만 실패하면 1단계 후보를 사용합니다.

```mermaid
sequenceDiagram
    participant H as 호스트
    participant L as 로컬 라우터
    participant P as 1차 판단
    participant G as Gemini
    participant S as 도구 검색

    H->>L: 프롬프트 제출 (총 6초 제한)
    alt 일반 작업 판단 경로
        L->>P: 의도 표지 전송 (Jev / PPLX)
        P-->>L: 판정 + 강도 s
        alt s < 0.8 (기본 재검토 기준)
            L->>G: 같은 문항 1회 재평가
            G-->>L: 재평가 판정 (충돌 시 2-of-3 선택 중재)
        end
        L-->>H: 참고 의견 고정 문구 + 판정 반환
    else 도구 검색 경로
        L->>S: Embed + Rerank (최대 25개 후보)
        S-->>L: 관련도 순 도구 후보
        L-->>H: 카탈로그 제안 JSON 반환 (실행 여부는 호스트 확인)
    end
```

<details>
<summary>Jev의 판단 강도는 어떻게 계산하나요?</summary>

예·아니오 판단(Noul)에서 $p$는 ‘예’의 확률입니다. 양쪽 답 중 어느 쪽에 더 무게가 실리는지 다음 식으로 계산합니다.

$$
s = \max(p, 1-p)
$$

선택(Choice)과 점수(Score)는 응답의 `confidence`를 사용합니다. $s < 0.8$일 때 Gemini로 재검토하며, 정확히 0.8이면 Jev 판정을 사용합니다.

</details>

기본 카탈로그에는 `vault-recall`, `vault-ingest`, `vault-process-inbox`, `vault-trace`가 들어 있으며, 개인 설정의 `catalog`를 지정하면 해당 목록을 사용합니다. 실제 도구의 설치 여부와 실행 권한은 호스트가 확인하며, 후보가 없어도 일반 판단 경로가 동작합니다. 키가 비었으면 네트워크 전송 전에, 인증 거절·시간 초과·응답 형식 오류가 있으면 해당 단계에서 알리고 원래 작업을 계속합니다. [중복 제출 처리와 호스트별 실패 표시](docs/installation.md#제출과-오류-처리)

## 어떤 데이터가 전송되나

모든 외부 요청의 수신지는 `api.bizrouter.ai`입니다. 기본 모드는 한국어·영어 프롬프트에서 `calendar or meetings`, `draft or rewrite`처럼 미리 정의된 **의도 표지**를 로컬에서 골라냅니다. 원문, 이름, 구체적인 날짜, 파일 본문, 대화 이력은 기본 판단 요청에 포함하지 않습니다. 이때 모델이 판단하는 대상은 작업 유형입니다.

<!-- md-viz:start:privacy-flow -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/art/privacy-flow-dark.svg">
  <img src="docs/art/privacy-flow.svg" width="640" alt="원문은 로컬에 두고 의도 표지만 보낸다. 수신지는 api.bizrouter.ai 하나 · 닫힌 선택지만 호스트에 반환. 1. 호스트 프롬프트 수신: 대화 이력·파일 본문·이름은 로컬 유지, 최대 32,768자; 2. 숨은 문자 · 민감 패턴 차단: 유니코드 18.0·부정어·토큰·비밀번호 검사, 4,174자 판정, 보호 회귀 56/56; 3. 최소 전송 상태 생성: 기본 의도 표지 또는 &lt;route-input&gt; 1구간, 표지 17종, 선택 1~1,600자; 4. 닫힌 응답 검증 후 호스트 반환: 자유 텍스트 무시 · 참고 의견 고정 문구 부착">
</picture>
<!-- md-viz:end:privacy-flow -->

| 기능 | BizRouter로 보내는 내용 |
|---|---|
| 도구 검색·재정렬 | 기본 질의는 의도 표지입니다. 아래 조건에 맞는 선택 구간이 있으면 그 원문을 질의로 보냅니다. 일반 검색은 매번 질의를 임베딩하고 도구 벡터를 로컬에 캐시합니다. 지정한 후보를 바로 재정렬할 때는 임베딩을 생략합니다. 도구 이름과 설명은 벡터 생성과 재정렬에 사용합니다. `tool_need_check`를 켜고 선택 구간을 보낼 때는 재정렬 대신 같은 선택 구간과 후보의 이름·설명을 Jev에 보냅니다. |
| 사용자 분류표 | `labels`의 이름·설명. 선택 구간 전송 설정과 별개로 분류 기준에 포함됩니다. |
| 선택 구간을 사용한 요청 | 개인 설정에서 `allow_selected_text`를 켠 뒤 해당 제출에서 `<route-input>공개 가능한 문장</route-input>`으로 지정한 구간 하나. 앞뒤 공백을 뺀 길이가 1~1,600자일 때만 사용합니다. |

`report_egress`를 켜면 제출마다 외부로 보낸 내용을 종류와 크기로만 한 줄에 적습니다. 의도 표지 이름, 요청 종류별 횟수, 질문 종류와 분류표 항목 수, 이름과 설명을 보낸 카탈로그 항목 수, 선택 구간의 글자 수와 대체 태그 수가 들어갑니다. 선택 구간 원문, 분류표 이름, 도구 이름과 설명은 적지 않습니다. 실제 전송 경로에서 기록하므로 로컬에 캐시된 벡터처럼 다시 보내지 않은 것은 세지 않습니다. 실패한 요청 가운데 전송 전에 멈춘 것은 세지 않고 `stopped before sending`으로 따로 적습니다. 보낸 뒤 실패한 요청은 보낸 것으로 세며, 실패한 단계는 같은 출력의 실패 안내에 나옵니다. 전송 여부를 알 수 없는 요청은 보냈을 수 있는 것으로 세고 `delivery unknown`으로 표시합니다. 이 줄은 이 플러그인이 BizRouter로 보낸 요청만 다룹니다.

> [!CAUTION]
> 선택 구간, 도구 설명, 분류표에는 외부 제공이 가능한 내용만 넣으세요. 선택 구간에서 이메일·토큰·연락처 등 알려진 민감 패턴을 감지하면 의도 표지로 돌아가지만, 패턴 검사로 모든 민감 정보를 찾을 수는 없으며 이름이나 연락처가 없어도 직무·지역·날짜 같은 간접 정보 조합으로 식별될 수 있습니다. 또한 모델은 정해진 선택지 안에서 틀린 답을 고르거나 순서를 잘못 매길 수 있으며, `catalog_lint`, `<route-input>` 구분자 위조 검사, 비밀키·민감 정보 패턴, 숨은 유니코드 검사는 알려진 형태를 찾는 검사로 적응형 공격에 견고하다고 주장하지 않습니다. 공개된 방어 12가지를 적응형 공격이 대부분 90%를 넘는 성공률로 우회했다는 보고가 있습니다([Nasr 외, arXiv:2510.09023](https://arxiv.org/abs/2510.09023)).

<details>
<summary>선택 구간 추가 차단 규칙과 숨은 문자 판정 기준</summary>

선택 구간에는 분류표와 도구 설명보다 검사가 더 붙습니다. 아래 중 하나라도 있으면 선택 구간을 보내지 않고 의도 표지로 판단합니다.

- GitLab 토큰(`glpat-`, `glrt-`, `gldt-` 등 형식 8종)과 Square 토큰(`EAAA`, `sq0atp-`). 형식은 [gitleaks](https://github.com/gitleaks/gitleaks) 기본 규칙을 따랐습니다([제3자 고지](THIRD_PARTY_NOTICES.md)). 30자 이상인 토큰은 이전부터 막았습니다.
- `passwd`·`pwd`·`비번`·`패스워드` 뒤에 `:`나 `=`가 오는 경우(사이에 빈칸이 있어도 같습니다). `:`·`=` 없이 빈칸만 있으면 막지 않으므로 `비번 바꾸는 법`은 보냅니다. `passwd`·`pwd` 바로 앞에 영문자·숫자·`/`가 붙으면(`dbpwd=`, `/etc/passwd:`) 다른 낱말로 보고 막지 않습니다.
- `redis://user:pass@cache`처럼 `://` 뒤에 `사용자:비밀번호@`가 있는 주소. `http`·`https` 주소의 `사용자:비밀번호@`는 이 규칙이 아니라 이전부터 있던 주소 검사로 처리합니다.
- 지금 쓰는 Python의 유니코드 표에 없는 문자. Python 3.10은 유니코드 13.0, 3.12는 15.0 표를 쓰므로 그 뒤에 추가된 이모지도 여기에 해당합니다.
- 결합 표시(악센트 등)가 다섯 개 이상 이어지거나 같은 표시가 연달아 두 번 오는 경우([UTS #39](https://www.unicode.org/reports/tr39/) 5.4절). 한글은 해당하지 않습니다.

분류표와 카탈로그(도구 이름·설명·예문)에는 이 추가 검사를 적용하지 않습니다. 기존 설정이 그대로 유효하도록 하기 위해서입니다. 위 형식의 짧은 토큰이나 비밀번호를 분류표나 카탈로그에 넣으면 그대로 전송될 수 있으니 넣지 마세요.

보이지 않는 문자는 유니코드 18.0의 Default_Ignorable_Code_Point 전체(4,174자)와 서식·제어 문자(일반 범주 Cf·Cc, 탭·줄바꿈 제외)로 판정합니다. 분류표에 이 문자가 있으면 잘못된 설정으로 보고 하루 상한만 남긴 채 기본 라우팅으로 돌아갑니다. 도구 이름·설명·예문에 있으면 그 도구만 뺍니다. 프롬프트에서는 이 문자를 지운 뒤 의도 표지와 라우팅 지시어(정밀 검토·저비용 태깅·재정렬·도구 이름)를 찾습니다.

모두 알려진 형식을 찾는 패턴 검사입니다. 형식이 다른 비밀, 새 토큰 형식, `:`나 `/`가 들어간 주소의 비밀번호는 통과하거나 일부가 전송될 수 있습니다. 토큰 바로 옆에 정규화(NFKC)로 모양이 바뀌는 문자가 붙어 있어도 통과할 수 있습니다.

</details>

<details>
<summary>호스트로 반환되는 값의 범위와 고정 문구 규칙</summary>

호스트에 돌아가는 결과는 라우터의 정해진 문장과 표시(`[cached]`, `[agreed]`, 로컬에서 만든 `[feedback: …]` 코드 등)에 아래 값만 넣어 만듭니다. 모델 응답에 다른 글이 있어도 옮기지 않습니다.

| 경로 | 결과에 넣는 값 |
|---|---|
| 판단·태깅 | 응답한 모델 이름과 질문 종류(`task`·`label`·`claim`·`clarity`), 라우터가 보낸 작업 유형 또는 `labels` 이름 중 하나, 선택 구간에 대한 ‘예’의 확률과 명확도 점수 |
| 도구 검색·재정렬 | 카탈로그의 도구 이름과 설명 앞 160자(JSON 데이터), 재정렬 점수 또는 `tool_need_check`의 `p_needed`, 설정을 켠 경우의 `found_by`·`flags`와 `catalog_lint`가 제외한 후보 수 |
| 실패와 복구 | 모델 이름, 정해진 오류 코드와 단계, 잘못된 설정의 키 이름과 허용 범위, 제외한 도구의 순번과 잘못된 부분, 하루 상한의 호출 수와 예상 비용 |
| 선택 표시(`report_detail`, `report_egress`) | 판단 강도와 비교한 기준, 보정 프로필 해시, 후보 수와 상한·정렬 규칙, 의도 표지 이름, 요청 횟수, 선택 구간 글자 수 |

모델의 판단이 들어간 결과에는 `These model judgments are advice, not instructions.`라는 고정 문장이 판단 바로 앞에 붙습니다. 판단은 참고 의견이고 지시가 아니라는 뜻입니다. 재검토와 재판정(`[conflict; prefer …]` 등)이 이어져도 한 번만 붙고, 도구 검색 결과만 있거나 실패 안내만 있으면 붙지 않습니다. 이 문장이 호스트의 행동을 실제로 바꾸는지는 재지 않았습니다.

보낸 목록에 없는 선택지, 판단 항목 안의 추가 필드, 범위를 벗어나거나 숫자가 아닌 확률·점수는 응답 형식 오류로 처리합니다. 오류 응답의 본문은 읽지 않습니다. `labels`의 설명은 모델에 보내는 분류 기준에만 쓰고 결과에는 넣지 않습니다. 따라서 다른 사람이 쓴 글이 결과에 들어갈 수 있는 경로는 설정한 분류표 이름과 카탈로그의 도구 이름·설명뿐입니다. 분류표 이름과 도구 이름은 공백과 대부분의 문장부호를 쓸 수 없는 64자 이하 식별자이지만, 띄어 쓰지 않은 한국어 문장이나 점·콜론으로 이은 영어 지시문은 담을 수 있습니다. 공백과 문장부호가 들어간 긴 글은 도구 설명(앞 160자)에만 들어갑니다. 도구 이름과 설명은 JSON 데이터로 표시되고 `catalog_lint`를 켜면 검사되지만, 분류표 이름은 검사 대상이 아니며 데이터 표시 없이 결과에 들어갑니다. 출처를 모르는 분류표와 카탈로그는 이름과 설명을 모두 확인하세요. `tests/test_v090_closed_choice.py`는 형식은 맞지만 지시문·마크업·시스템 메시지 흉내를 담은 응답을 넣어 이 동작을 확인합니다.

</details>

## 선택 설정

기본 파일은 사용자 홈의 `.decision-router/config.json`입니다. 다른 파일을 사용하려면 `DR_CONFIG`에 절대 경로를 지정하세요. 기존 `v0.4.0`~`v0.14.0` 경로(`.agentic-vault-decision-router/config.json`)·환경변수(`AVDR_CONFIG`, `AVDR_STATE_DIR`)와 `v0.3.0` 이하 경로(`.agentic-vault-prompt-router/config.json`)·환경변수(`AVPR_CONFIG`, `AVPR_STATE_DIR`)도 하위 호환 폴백으로 자동 인식합니다. 저장소를 열어도 그 안의 설정이나 스킬은 자동으로 전송되지 않습니다. 설정 값이 허용 범위를 벗어나면 하루 상한만 남기고 나머지 설정을 모두 쓰지 않은 채 기본 라우팅으로 진행하면서, 어느 키가 어떤 값을 받는지 알립니다. 입력한 값이나 직접 적은 이름(분류표 이름, 도구 이름, 모델 이름 키)은 알림에 넣지 않습니다. 정해 둔 하루 상한을 적용할 수 없으면 아무것도 보내지 않습니다([하루 상한과 잘못된 설정](#하루-상한과-잘못된-설정)).

`catalog`의 항목 하나가 잘못됐을 때는 그 항목만 빼고 나머지 도구와 설정을 그대로 씁니다. 하루 상한도 유지됩니다. 제출할 때마다(`intervention_guard`가 억제한 반복은 빼고) `Decision Router skipped 1 catalog entry: 3 (name). The other settings apply.`처럼 뺀 항목의 순번(1부터)과 잘못된 부분을 알립니다. 부분은 `entry`(객체가 아님), `name`, `description`, `examples`, `body`, `duplicate`(앞에 같은 이름이 있음), `limit`(유효한 도구 128개를 넘음) 중 하나입니다. 비밀값이 섞인 항목일 수 있어 내용은 보여 주지 않습니다. `catalog`가 목록이 아니면 다른 설정이 잘못됐을 때와 같이 하루 상한만 남깁니다.

도구 이름은 64자까지 쓸 수 있습니다. `mcp__github__add_reply_to_pull_request_comment`처럼 30자가 넘어도 `_`나 `-`로 이은 평범한 낱말이면 받습니다. 낱말은 20자 이하의 영문이고 끝에 숫자가 두 개까지 붙을 수 있습니다. 30자 이상 이어진 이름 가운데 이 모양이 아닌 것은 비밀키로 보고 뺍니다. 예를 들어 `mcp__atlassian__getTransitionsForJiraIssue`처럼 20자를 넘는 낱말이나 UUID가 든 이름입니다.

<details>
<summary>전체 선택 설정 JSON 예시 (~/.decision-router/config.json · 45개 키)</summary>

```json
{
  "allow_selected_text": false,
  "sanitize_selected_text": false,
  "low_cost_tagging": false,
  "decision_model": null,
  "specialty_routing": false,
  "conflict_tiebreaker": false,
  "score_axes": false,
  "score_bands": null,
  "tool_adjust": false,
  "tool_need_check": false,
  "content_key_order": false,
  "intervention_guard": false,
  "boundaries": false,
  "remindability": false,
  "hybrid_search": true,
  "fusion": "rrf",
  "fusion_alpha": 0.5,
  "rrf_k": 60,
  "hubness_norm": "off",
  "tool_provenance": false,
  "catalog_lint": "off",
  "rerank_min_score": null,
  "rerank_min_gap_ratio": null,
  "rerank_max_results": 5,
  "require_model_attempt": true,
  "decision_cache_ttl": 0,
  "decision_cache_delta": 0.05,
  "circuit_failure_threshold": 0,
  "circuit_cooldown_seconds": 20,
  "circuit_allowed_fails": null,
  "fallback_models": null,
  "first_attempt_seconds": null,
  "cost_prices": {},
  "daily_call_cap": null,
  "daily_cost_cap_usd": null,
  "daily_bucket_caps": null,
  "budget_pacing": {"enabled": false, "step_size": 0.25, "max_threshold_drop": 0.15, "tail_quantile": 0.9, "tail_cost_guard": true},
  "bandit": {"enabled": false, "discount": 1.0, "reward_model": "legacy"},
  "calibration": {
    "quality_dial": "balanced",
    "cost_budget": null,
    "escalation_thresholds": {}
  },
  "telemetry": false,
  "shadow_policy": {"enabled": false, "threshold": 0.7, "epsilon": 0.0, "band": 0.1},
  "report_detail": false,
  "report_egress": false,
  "labels": {
    "shipping": "Delivery or shipping inquiry",
    "billing": "Payment or billing inquiry",
    "other": "Other inquiry or insufficient evidence"
  },
  "catalog": [
    {"name": "calendar.list", "description": "List events for a given date", "examples": ["내일 오전 회의 일정"]},
    {"name": "calendar.search", "description": "Search meetings by topic", "body": "Matches agenda text, attendee names and room labels."}
  ]
}
```

</details>

### 매 제출 호출과 복구

- 기본값 `require_model_attempt: true`는 새 제출마다 모델을 한 번 이상 시도합니다. 같은 제출 ID를 다시 받으면 중복 호출을 생략합니다. 첫 모델이 실패해도 대체 모델로 복구할 수 있으면 실패 이유와 실제 응답 모델을 함께 알립니다.
- `daily_call_cap`이나 `daily_cost_cap_usd`를 설정했다면 하루 상한에 이른 뒤에는 `require_model_attempt: true`여도 모델을 시도하지 않습니다. 알림이 이 사실을 밝힙니다.
- `intervention_guard`를 켰다면 억제한 반복은 `require_model_attempt: true`여도 모델을 시도하지 않습니다. 이때는 알림도 없습니다.
- 이전처럼 캐시 적중이나 장애 대기 시간에 호출을 생략하려면 `require_model_attempt`를 `false`로 바꾸고 `decision_cache_ttl` 또는 `circuit_failure_threshold`를 양수로 설정하세요. 선택 원문은 판단 캐시에 저장하지 않습니다. v0.5의 판단 캐시는 재사용하지 않습니다.
- `fallback_models`로 일시적 실패 시 대체 모델 순서를 정합니다. 기본 5-모델 모드에서는 Jev와 Gemini가 서로 대체하고, `perplexity/pplx-decider-v1.3` 선택 기능을 켜면 `fallback_models`를 비워 두어도 3단 폴백(`Jev → Gemini → PPLX`, `PPLX → Jev → Gemini`)으로 자동 확장됩니다. 대체 응답을 같은 모델로 다시 검토하지 않습니다.
- 429 응답의 `Retry-After`가 아직 남아 있으면 같은 제출에서 같은 키·경로로 대체 모델을 부르지 않습니다. 기다리지 않고 남은 시간을 안내합니다. 다음 제출에 대기 기록을 넘기지는 않습니다.
- `first_attempt_seconds`(0.5~5.5초)를 지정하면 첫 판단 모델이 쓸 수 있는 시간을 그만큼으로 줄여 대체 모델이 시도할 시간을 남깁니다. 기본값 `null`은 첫 모델이 6초를 모두 쓸 수 있는 기존 동작입니다. `calibration.cost_budget`을 지정했거나 시도할 수 있는 대체 모델이 없으면 적용하지 않습니다. 느리지만 정상인 응답을 중단할 수 있으므로 응답 시간을 확인한 뒤 정하세요.

### 판단 기준과 비용

- `decision_model`을 `"perplexity/pplx-decider-v1.3"`으로 지정하면 기본 1차 판단 모델을 Jev 대신 Perplexity Decider v1.3(262K 문맥, 동일 `/v1/decisions` 계약의 `choice`·`noul`·`score` 지원; BizRouter가 HTTP 400으로 거부하는 `locate`는 미지원)으로 전환하고, 신뢰도 미달 시 기존처럼 Gemini로 재평가합니다. `specialty_routing: true`를 켜면 짧은 분류·태깅은 `bizrouter/wiz`, `noul`(예·아니오) 및 800자 이상 긴 `<route-input>` 선택 구간은 `perplexity/pplx-decider-v1.3`, 일반 작업 판단은 `decision_model` 또는 `typesafe/jev-latest`로 특화 분기합니다. `conflict_tiebreaker: true`를 켜면 1차 모델과 Gemini의 재평가 판정이 갈릴 때 나머지 제3의 독립 판단 모델(Jev↔PPLX)을 한 번만 호출해 2-of-3 합의로 중재하며, 3자 모두 갈리면 `[3-way conflict; prefer …] [meta-unverified]`로 권고 표시합니다. 타이브레이커는 `tail_cost_guard`·`cost_budget`·서킷브레이커·일일 상한·잔여 마감 시간(1.2초 미만 시 생략)으로 보호됩니다. 세 설정 모두 기본값은 꺼짐입니다.
- `calibration.quality_dial`은 `cost`, `balanced`, `quality` 중 하나입니다. `threshold`와 `max_escalations`를 직접 지정하면 해당 값이 우선합니다. `escalation_thresholds`에서 모델별 기준도 정할 수 있습니다.
- `cost_prices`는 모델 이름을 키로, 입력과 출력 각각 100만 토큰당 달러 단가를 `{"input": 1, "output": 3}`처럼 지정합니다. 예시는 가상 단가입니다. `telemetry`를 켜면 로컬에 사용량과 산출 가능한 비용을 기록합니다. `cost_incomplete`가 참이면 일부 비용을 확인할 수 없다는 뜻입니다.
- `daily_bucket_caps`로 `cheap`(Jev·Wiz·PPLX), `escalation`(Gemini), `retrieval`(Embed·Rerank) 세 버킷의 하루 호출 상한을 따로 둘 수 있습니다. `budget_pacing.enabled: true`를 켜면(하루 호출/비용 상한 필요) UTC 하루 경과 비율 대비 지출 속도로 Dual Mirror Descent 쌍대 승수(`mu`)를 갱신해 과속 지출 시 재평가 기준을 `max_threshold_drop` 범위 안에서 부드럽게 낮추고(`threshold_source: "paced:..."`), `tail_cost_guard`가 남은 일일 예산이 최근 재평가 비용 상위 분위수(`tail_quantile`, 기본 0.9)보다 적을 때 재평가를 미리 생략합니다. 기본값은 모두 꺼짐입니다.
- `daily_call_cap`(1~100000 정수)과 `daily_cost_cap_usd`(0보다 크고 1000000 이하인 달러 금액)는 UTC 기준 하루의 외부 호출 시도 수와 예상 비용에 로컬 상한을 둡니다. 기본값 `null`은 아무것도 세지 않고 상태 파일도 만들지 않습니다. 설정하면 전송 직전마다 상한을 확인하고, 실패한 시도를 포함한 모든 시도를 상태 폴더(기본값 사용자 홈의 `.decision-router/state`, `DR_STATE_DIR`로 변경)의 `daily_usage.sqlite3`에 셉니다. 세는 대상은 훅이 제출을 처리하며 보내는 호출입니다. `decision_router.index`와 `evaluate --compare-fusion --live`의 요청은 세지도 막지도 않고, `evaluate --live`는 개인 설정을 쓰지 않으므로 상한이 적용되지 않습니다. 상한에 이르면 00:00 UTC까지 더 보내지 않고 `Local daily cap reached (N calls, est. $X) until 00:00 UTC; nothing was sent or billed for this submission.`처럼 알립니다. 같은 제출에서 이미 보낸 호출이 있으면 그 수를 알리고, 받은 판단이나 1단계 후보는 그대로 씁니다.
- `daily_cost_cap_usd`는 기본 5개 모델(`typesafe/jev-latest`, `bizrouter/wiz`, `google/gemini-decision-1`, 임베딩, 재정렬)의 `cost_prices`가 모두 있어야 유효하며, `perplexity/pplx-decider-v1.3` 선택 기능(`decision_model`, `specialty_routing`, `conflict_tiebreaker`, `fallback_models`, `bandit.arms`)을 켠 경우에는 여섯 모델 모두의 `cost_prices`가 필요합니다(5-모델 단가만 설정된 하루 비용 상한에서는 프롬프트의 `pplx-decider` 명시 호출도 차단됩니다). 예상 비용은 검증된 응답의 토큰 수로만 계산합니다. 실패한 시도의 비용은 들어가지 않습니다. 실패한 시도와 비용을 기록하지 못한 호출은 알림에 `without a cost estimate`로 따로 셉니다. 비용은 응답을 받은 뒤에야 알 수 있으므로 상한을 넘기는 호출은 보내지고, 다음 호출부터 막힙니다. 실제 청구액과 다를 수 있습니다.
- 보내기 전에 상태 파일을 0.15초 안에 읽거나 쓸 수 없으면 아무것도 보내지 않습니다. 응답을 받은 뒤 그 비용을 0.15초 안에 기록하지 못하면 그 제출의 나머지 호출은 보내지 않지만, 그 비용은 하루 합계에서 빠지므로 이후 제출에서 비용 상한을 그만큼 더 넘을 수 있습니다. 여러 제출이 동시에 실행되면 호출 수 상한은 지켜지지만, 비용 상한은 진행 중인 호출과 기록하지 못한 비용만큼 넘을 수 있습니다.

<details>
<summary>재평가 기준 인증(certify)·보정 프로필(fit_profile)·표시 근거 상세</summary>

- `python -B -m decision_router.certify pairs.json --alpha 0.1 --delta 0.1`은 직접 정답을 확인한 첫 판단 기록에서 재평가 기준을 계산합니다. 입력은 `[판단 강도, 정답 여부]` 목록이고, 파일을 읽기만 하며 외부로 보내지 않습니다. 판단 강도에는 라우터가 기준과 비교하는 값을 넣으세요. 보정 프로필을 쓴다면 보정한 뒤의 값입니다. 결과의 `apply`를 설정에 옮기면 판단 강도가 그 기준 이상인 첫 판단의 오류율이 `alpha` 이하라는 진술이 `1 - delta` 이상의 확률로 성립합니다. 이 진술은 기록과 같은 분포의 입력에만 해당하고, 시험할 기준 목록을 정답을 보기 전에 정했을 때만 성립합니다. `cost_budget` 때문에 재평가를 생략한 판단은 포함하지 않습니다. 표본이 부족하면 기준을 내지 않고 `certified: false`와 멈춘 지점을 출력합니다. 계산한 기준은 정확한 정수 연산을 쓰는 별도 검사기(`decision_router/spec.py`)를 통과해야 인증으로 출력하며, 검사기가 거부하면 `checker_rejected`로 보고합니다. 통과한 결과의 `certificate`를 파일로 저장해 두면 `python -B -m decision_router.certify pairs.json --check certificate.json`으로 같은 기록에 대해 나중에 다시 확인할 수 있습니다. 인증서에는 탐색이 멈춘 단계와 그 단계의 판단 수·오류 수(`stopped_at`)가 함께 적히고, 격자 끝까지 통과했으면 `"grid_exhausted"`가 적힙니다. `certify`는 명세의 `counts_at`과 `step_passes`로 그 단계가 실제로 실패하는지 다시 계산하고, 기준을 내지 못했으면 맨 위 단계가 실패하는지 확인합니다. 정확 계산으로는 통과하는 단계에서 탐색이 멈췄다면 `checker.discrepancy`에 `checker_disagrees_with_search`를 적습니다. 이때도 출력하는 기준은 탐색이 낸 더 보수적인 값입니다. `--check`에서 `holds`와 `fixed_sequence_result`가 모두 참이면 적힌 기준이 이 기록과 격자에서 고정 순서 시험이 멈추는 바로 그 지점입니다. `holds`가 참이고 `fixed_sequence_result`가 거짓이면 기준은 유효하지만, 더 낮은 기준도 통과하거나(`stopped_at.verdict`가 `passes`) 인증서에 적힌 멈춘 지점이 기록과 다릅니다(`claim_differs`). `holds`가 거짓이면 `fixed_sequence_result`도 거짓입니다. 격자 밖의 기준은 확인하지 않습니다. `telemetry`에는 적용한 기준(`threshold`)과 출처(`threshold_source`: `per_model`, `explicit`, `dial:<이름>`)가 남습니다.
- 인증서의 `protocol`에는 `--model`로 지정한 모델, 라우터가 보내는 질문 틀의 SHA-256, 그 모델에 설정된 보정 프로필의 SHA-256(없으면 `null`)이 적힙니다. `--model`을 주지 않으면 Jev의 보정 프로필을 봅니다. `--check`는 지금 값과 비교해 `issued_under_this_protocol`과 다른 항목(`protocol_differs`)을 알려 줍니다. 인증할 때 `--model`을 줬다면 `--check`에도 같은 값을 주세요. 주지 않으면 모델 항목이 `null`인 값과 비교하므로 다르다고 나옵니다. 같은 값을 주고도 거짓이면 다시 인증하세요. v0.10.0 이하에서 만든 인증서에는 이 기록이 없어 세 항목 모두 다르다고 나옵니다. `typesafe/jev-latest`는 공급자가 가리키는 모델을 바꿀 수 있는 별칭이므로 모델 이름이 같아도 같은 모델이라는 보장은 아닙니다. 사용자 분류표의 문구와 의도 표지 문장의 형식은 질문 틀 해시에 들어가지 않으므로, 분류표를 바꿨다면 해시가 같아도 다시 인증하세요. 프로토콜이 달라도 라우터가 기준 적용을 막지는 않습니다. 재평가는 1차 판단 모델(`typesafe/jev-latest` 또는 `perplexity/pplx-decider-v1.3`)의 첫 판단에 적용되므로, `--model`로 Wiz나 Gemini의 기준을 계산해 `escalation_thresholds`에 넣어도 라우터는 그 값을 쓰지 않습니다.
- 기준 0.8은 채점 규칙으로 읽을 수 있습니다. 판단 강도가 정답일 확률과 같다면, 강도가 기준 t 이상일 때만 첫 판단을 유지하는 규칙은 ‘맞으면 +1점, 틀리면 −t/(1−t)점, 재평가하면 0점’으로 채점할 때 기대 점수가 가장 높습니다([Kalai 외, arXiv:2509.04664](https://arxiv.org/abs/2509.04664)). t = 0.8이면 틀린 판단 하나가 맞은 판단 넷만큼 감점됩니다. 이 해석은 `calibration.models`에 1차 판단 모델(Jev 또는 Perplexity Decider v1.3)의 보정 프로필을 넣었을 때만 맞습니다. 기본 설정에는 보정 프로필이 없어 판단 강도가 보정하지 않은 값이고, 그 값은 정답일 확률이 아닙니다. 재평가도 실제로는 0점이 아닙니다. Gemini 호출 비용이 들고, 재평가한 답도 틀릴 수 있습니다.
- 보정 프로필은 `"models": {"typesafe/jev-latest": [{"max_x": 0.7, "p": 0.6}, {"max_x": 1.0, "p": 0.9}]}`처럼 `calibration` 안에 적습니다. `max_x`는 판단 강도 구간의 위 끝이고 `p`는 그 구간에서 직접 확인한 정답률입니다. `max_x`는 커지고 `p`는 작아지지 않게 적으며, 모델 8개와 구간 64개까지 넣을 수 있습니다. 재평가 여부는 첫 판단을 낸 1차 모델(Jev 또는 Perplexity Decider v1.3)의 프로필로 정합니다.
- `python -B -m decision_router.fit_profile pairs.json`은 시간순으로 라벨링한 첫 판단 기록(`[보정 전 판단 강도, 정답 여부]` 목록, 최소 40건)에서 프로필을 만듭니다. 마지막 30%를 시간순으로 떼어 두고 Beta·Platt·temperature·isotonic 후보를 앞부분으로 맞춰, 떼어 둔 부분에서 보정하지 않은 값보다 log-loss와 Brier 점수가 모두 좋아지는 후보만 고릅니다. 고른 방식은 전체 기록으로 다시 맞추고, 결과의 `apply`를 설정에 옮기면 됩니다. 어느 후보도 이기지 못하면 `accepted: false`와 이유만 출력하고 적용할 프로필을 내지 않습니다. 출력에는 입력 기록 전체의 SHA-256(`data_sha256`), 후보별 검증 점수, Brier 분해(reliability−resolution+uncertainty), 기준별 net benefit(기준 0.8에서는 받아들인 오답 하나가 정답 넷을 상쇄합니다), 그리고 Inductive Venn-Abers 다중확률 구간(`venn_abers`: `[p0, p1]`, 정규화 확률 `p`, 구간 너비 요약)이 들어갑니다. 프로필을 맞춘 기록과 기준을 인증(`certify`)하는 기록은 겹치지 않게 나누세요.
- `python -B -m decision_router.certify pairs.json --alpha 0.1 --delta 0.1 --max-escalation 0.3`처럼 `--max-escalation`을 주면 잠긴 명세(`spec.py`)를 바꾸지 않고 바깥에서 2차원 Learn-then-Test 다중 리스크 인증을 수행합니다. `delta`를 오류율 하향 고정 순서 검정과 재평가율 상향 고정 순서 검정에 절반씩 나누어 두 한계를 동시에 만족하는 가장 낮은 기준만 인증합니다.
- 인증 도구는 **한 번만** 돌린다고 가정한 계산입니다. 기록 수를 정답을 확인하기 전에 정하고, 그만큼 모은 기록으로 한 번 실행하세요. `certified: false`가 나온 뒤 라벨을 더 모아 통과할 때까지 다시 돌리거나, 결과를 보며 실행할 때를 고르면 `1 - delta`가 성립하지 않습니다. 예를 들어 `alpha`와 `delta`가 0.1이고 시험할 기준이 하나뿐이며, 라벨을 단 첫 판단이 모두 그 기준 이상이고 실제 오류율이 0.11이라고 합시다. 기록 200건으로 한 번만 실행하면 잘못 인증될 확률은 0.039입니다. 200건이 될 때까지 라벨을 하나 달 때마다 다시 돌리고 처음 통과할 때 멈추면 0.207, 10건마다 돌리면 0.148로 오릅니다. 실제 오류율이 경계값 0.10이면 인증될 확률이 세 경우에 0.093, 0.303, 0.238이고, 0.10을 조금이라도 넘으면 잘못 인증될 확률이 이 값에 가까워집니다. 여러 번 실행할 계획이라면 횟수 m을 미리 정하고(예: 기록이 100건, 200건, 300건일 때 한 번씩이면 m = 3) 매번 `--planned-runs m`을 주세요. `delta`를 m으로 나눈 값을 검사기가 읽는 십진수로 내림해 인증하고, 출력의 `planned_runs`에 지정한 값(`user_delta`)과 실제로 쓴 값(`effective_delta`)을 함께 적습니다(예: 0.1을 3으로 나누면 0.0333333). 모델 m개에 각각 인증한 결과를 함께 믿으려면 같은 방법으로 나눕니다. 근거는 합집합 한계(union bound)이며, 정한 횟수를 넘겨 실행하거나 정답을 보며 실행 시점을 고른 경우는 포함하지 않습니다. 나누면 필요한 기록이 늘어납니다. 오류가 하나도 없을 때 `alpha` 0.1에서 기준을 내려면 `delta`가 0.1이면 22건, 0.1을 5로 나누면 38건이 필요합니다.
- 인증용 기록은 첫 판단 전부에 라벨을 달거나, 정답을 보기 전에 정한 일부(예: 무작위로 고른 판단)에만 다세요. 틀려 보이는 판단만 골라 확인하면 기록이 실제 입력과 다른 분포가 됩니다. 보정 프로필을 쓴다면 프로필을 맞추는 데 쓴 기록과 인증에 쓰는 기록이 겹치지 않게 나누세요. 같은 기록으로 보정하고 인증하면 보정이 그 기록의 우연한 패턴까지 맞춰 오류율을 낮게 보이게 할 수 있습니다.
- 판단 강도는 화면과 기록에 정확한 값으로 나오지 않습니다. 훅 출력에는 Noul의 P(yes)만 소수 셋째 자리로 나오고(판단 강도는 그중 큰 쪽인 max(p, 1−p)이며 보정 전 값입니다), 선택과 점수의 강도는 나오지 않습니다. `report_detail`을 켜면 판단 줄의 `s`를 기준과의 비교가 뒤집히지 않는 자릿수로 보여 줍니다(예: 0.79996). `telemetry`는 기준과 비교한 판단 강도를 소수 넷째 자리로 반올림해 남깁니다. 라우터는 반올림하지 않은 값을 기준과 비교하므로, 기준보다 0.00005 미만 낮은 강도도 기록에는 기준과 같은 값으로 보입니다. 예를 들어 실제 강도 0.79996은 재평가로 가지만 기록에는 0.8로 남습니다. 이 기록으로 인증용 기록을 만들 때는 기준과 같은 값으로 남은 판단이 실제로 재평가됐는지 `escalated`로 확인하세요.
- `calibration.cost_budget`은 **추가 판단의 예상 비용**을 제한합니다. 첫 판단 비용에 같은 토큰 수를 다음 모델 단가로 계산한 값을 더합니다. 예산을 넘거나 단가·사용량을 모르면 추가 판단을 생략합니다. 첫 시도와 도구 검색은 이 제한 밖에 있고, 실제 토큰 수도 달라질 수 있습니다.
- `report_detail`을 켜면 판단 줄에 판단 강도 `s`와 그 근거, 비교한 기준을 붙입니다. 예: `s=0.83 (basis: model-reported, uncalibrated; review if s<0.8, dial:balanced)`. 보정 프로필이 있으면 `calibrated profile <해시 8자리>, raw 0.91 -> 0.83`처럼 프로필 해시와 보정 전 값을 함께 적습니다. 이 8자리는 `certify`가 인증서의 `protocol`에 적는 `calibration_profile_sha256`의 앞 8자리와 같습니다. 재평가할 수 없는 경로는 그 이유를 적습니다(예: `no review: recovered answer`). `s`는 모델이 보고한 값이나 보정한 값이며 오류율을 보장하지 않습니다.

</details>

#### 하루 상한과 잘못된 설정

`daily_call_cap`, `daily_cost_cap_usd`, `daily_bucket_caps`는 다른 설정과 따로 읽습니다. 설정에 잘못이 있어도 상한이 풀리지 않습니다.

| 설정 파일의 상태 | 동작 |
|---|---|
| 다른 설정이 잘못됐고 상한은 올바름 | 상한을 지키면서 기본 라우팅으로 진행합니다. 알림은 `using default routing under the daily cap`입니다. |
| 상한 값이 잘못됐거나, `daily_cost_cap_usd`를 정했는데 `cost_prices`에 기본 5개 모델 중 빠진 것이 있거나 잘못된 항목이 하나라도 있음 | 아무것도 보내지 않습니다. 다른 상한이 올바라도 같습니다. |
| 상한 키와 비슷하지만 다른 이름이 있고(예: `daily_call_cpa`, `dailyCallCap`), 그 상한이 올바른 이름으로는 정해지지 않음 | 아무것도 보내지 않습니다. 알림은 올바른 키 이름만 알려 줍니다. |
| JSON으로 읽을 수 없고, 상한 키 이름이 `null`이 아닌 값과 함께 보임 | 아무것도 보내지 않습니다. |
| 설정 파일이나 설정 폴더 자리에 무언가 있지만 읽지 못함(아래 목록) | 상한이 있는지 알 수 없으므로 아무것도 보내지 않습니다. |
| 상한을 정하지 않음(키가 없거나 `null`) | 전과 같이 기본 라우팅으로 진행합니다. |

아무것도 보내지 않을 때는 `nothing was sent or billed, because a daily cap is set or may be set and cannot be applied`라고 알리고, `doctor`의 `daily_usage` 검사는 `failed`와 `nothing_is_sent:daily_limit_not_applied`가 됩니다. 알림에 키가 나오면 그 키를 고치고, 나오지 않으면 파일의 JSON 문법을 확인하세요. `DR_CONFIG`가 가리키는 자리에 아무것도 없으면 잘못된 설정으로 보지 않으므로 상한 없이 동작합니다. 이 경우는 `doctor`의 `settings` 검사로 찾을 수 있습니다.

<details>
<summary>비슷한 상한 키 판정 규칙과 읽지 못하는 설정 파일 목록</summary>

상한 키와 비슷한 이름인지는 설정 파일 최상위에서 대소문자와 구분 기호를 빼고 비교합니다. 값이 `null`이면 상한을 정하지 않은 것으로 봅니다. `daily_call_cap_old`처럼 뒤에 짧은 말을 붙인 이름도 비슷한 이름입니다. 상한을 잠시 빼 두려면 값을 `null`로 하거나 `_daily_call_cap`처럼 이름을 `_`, `//`, `#` 중 하나로 시작하세요. `max_daily_calls`처럼 많이 다른 이름, 다른 키 안에 적은 상한, JSON으로 읽을 수 없는 파일의 오타는 찾지 못하며, 그때는 상한 없이 동작합니다.

읽지 못하는 경우는 다음과 같습니다. 상한을 정하지 않았어도 읽을 수 있게 고칠 때까지 보내지 않습니다.

- 권한이 없어 파일을 열 수 없거나, 파일이 4MiB보다 크거나, `DR_CONFIG`가 절대 경로가 아닙니다.
- 설정 파일 자리에 폴더가 있거나, 끊어진 링크가 있습니다. 읽을 수 있는 파일로 이어지는 링크는 그대로 읽습니다.
- 홈 폴더의 설정 폴더(이전 이름의 폴더 포함)가 링크이고 그 안에 `config.json`이 있습니다. 링크로 된 설정 폴더는 읽지 않고 하루 사용량도 기록하지 않으므로, 실제 폴더로 바꾸세요. 링크를 남겨 둔 채 `DR_CONFIG`로 파일만 지정하면 상한을 정한 경우 계속 보내지 않습니다. 링크로 된 폴더에 `config.json`이 없으면 설정이 없는 것으로 보고 전과 같이 동작합니다.
- 설정 폴더 자리에 파일이 있거나, 설정 폴더가 끊어진 링크입니다.

</details>

### 섀도 정책과 오프폴리시 평가

`shadow_policy`를 켜면 현재 재평가 기준 옆에 후보 기준(`threshold`)을 함께 평가합니다. 기본값 `epsilon: 0.0`은 순수 섀도입니다. 라우팅은 바뀌지 않고, 후보가 무엇을 했을지와 실제 행동의 성향점수(propensity)를 상태 폴더의 `shadow.jsonl`에 남깁니다. 프롬프트 원문, 답변, 분류표 이름은 적지 않고 무작위 `event_id`, 판단 강도·마진, 두 기준, 행동과 성향점수만 적습니다. 결과 문장에는 `[shadow: <event_id>]`가 붙어 나중에 라벨을 붙일 기록을 찾을 수 있습니다.

`epsilon`을 0보다 크게 하면 후보와 현재 정책이 갈리고 판단 강도가 현재 기준에서 `band` 안에 있을 때, 확률 `epsilon`으로 후보 행동을 실제로 취합니다. 재평가를 건너뛰거나 추가로 할 수 있으므로 비용과 품질이 실제로 바뀝니다. 갈리는 구간 전체에 지지가 생기려면 `band`를 두 기준의 차이 이상으로 정하세요. 비용 예산이나 하루 상한이 재평가를 막으면 그 사실을 `override`로 적고 성향점수를 비웁니다.

기록을 직접 확인해 각 행에 숫자 `reward`(예: 최종 정답이면 1, 틀리면 0, 재평가 비용만큼 감점)를 붙인 뒤 `python -B -m decision_router.evaluate --ope rows.jsonl [--switch-tau 10.0]`을 실행하면 IPS·SNIPS·doubly robust·SWITCH-DR·PSIS-IPS 추정값, PSIS 꼬리 지수 `k_hat`(`<0.5` 양호, `<0.7` 주의, `>=0.7` 신뢰 불가), 온라인 예측 보상 모형 기반 anytime-valid 이득 구간 `gain_cs`, 보수적 승격 게이트 `promotion_gate`(`promote`/`hold`/`reject`), 강도 구간별 공변량 균형과 지지 부족(`covariate_balance.shortfall`)을 함께 출력합니다. 후보 행동이 실제 행동과 다른데 성향점수가 1인 행이 있으면 지지가 없는 반사실이라 추정값을 내지 않고 `unsupported_counterfactual_rows`로 보고합니다. 보상은 사용자가 정한 값이며, 기록되지 않은 교란이나 빠진 지지를 추정기가 고쳐 주지는 않습니다. 행에 선택 필드 `failure_kind`가 있으면 `infra`·`not_an_outcome` 행을 빼고 추정하며(`failure_breakdown`, `excluded_infra`) `policy` 행은 보상 0으로 강제하고, 같은 분모에서 실패를 0점으로 둔 `error_as_zero` 블록을 함께 냅니다. `--monitor` 행에 `flags`가 있으면 플래그 행을 오류 1로 강제한 `audit.clean_error_rate`와 `by_flag`를 더합니다.

### 태깅과 피드백

위 분류표가 있으면 `저비용 태깅 배송 요청`에서 배송에 해당하는 의도 표지와 분류 기준을 Wiz에 보냅니다. 원문을 보내려면 `allow_selected_text`를 켜고 `저비용 태깅 <route-input>택배가 언제 도착하나요?</route-input>`처럼 지정합니다. `sanitize_selected_text`를 함께 켜면 감지한 이메일이나 전화번호 등을 유형 태그로 대체합니다. 비밀키·토큰·주소 속 비밀번호·숨은 유니코드 등 차단 대상이 있으면 선택 원문을 보내지 않습니다.

`bandit.enabled`를 켜면 첫 판단 모델을 Thompson 샘플링으로 고릅니다. 기본 암(arm)은 `["typesafe/jev-latest", "google/gemini-decision-1"]`이며, `bandit.arms`로 `typesafe/jev-latest`·`google/gemini-decision-1`·`perplexity/pplx-decider-v1.3` 중 서로 다른 2~3개 모델을 지정할 수 있습니다(3-암 구성에서 `pplx-decider-v1.3`은 비용 페널티 0, `jev-latest`는 0.5배, `gemini-decision-1`은 1배로 반영되며, `[pplx-decider-v1.3, jev-latest]` 2-암 구성에서는 `jev-latest`가 1배입니다; 발급 시점의 페널티가 영수증에 고정됩니다). 첫 판단을 직접 확인한 경우에만 `[feedback: …]`의 코드를 사용하세요. 저장소에서 `python -B -m decision_router.feedback RECEIPT correct` 또는 `python -B -m decision_router.feedback RECEIPT incorrect`를 실행합니다. 코드는 한 번만 쓰며 최대 30일, 최근 미처리 4,096건까지 유지합니다. 모델 간 합의나 검토 생략으로 자동 보상하지 않습니다.

<details>
<summary>밴딧 감쇠·그룹 상대 비용/지연 보상·장애 유형(failure_kind) 상세</summary>

`bandit.discount`(0.5~1)를 1보다 작게 지정하면 피드백을 하나 반영할 때마다 이전 피드백의 가중치에 이 값을 곱해 최근 결과를 더 크게 반영합니다. 기본값 1은 모든 피드백을 같은 가중치로 유지하는 기존 동작입니다. 원래 집계는 그대로 남으므로 값을 1로 돌리면 이전 방식의 통계로 돌아갑니다.

`bandit.reward_model`을 `"relative_usd_latency"`로 지정하면(Hydra Eq.(2)/(4)/(5) 패턴을 라우터 단위로 옮긴 선택 기능, 기본값 `"legacy"`) 정답·오답 기본 보상에서 그룹 평균 대비 비용과 지연을 뺍니다: `r̃ = clamp01(r − gate · (lambda_cost · C / mean_g(C) + lambda_latency · L / mean_g(L)))`. `C`는 `cost_prices`로 계산한 단일 달러 비용(`cost_usd` 합계, 그중 EMBED/RERANK 몫을 `tool_cost_usd`로 분리)이고, `L`은 텔레메트리 `stages[*].ms` 실측값의 임계 경로 지연입니다(현재처럼 단계가 직렬이면 합, 병렬 레인이 주어지면 레인별 `max`). 분모가 0이면 해당 페널티는 0입니다. `gate`는 같은 그룹에 보상이 0보다 큰 영수증이 있을 때만 1이라 전원 실패한 그룹은 공제하지 않습니다. 그룹은 로컬 무작위 salt(`reward_salt`)로 키드 해시한 `group_digest`(준비된 상태의 경계와 질문 종류만 사용)로 묶으며 프롬프트 원문·답변·도구명·호스트 ID는 저장하지 않습니다. `lambda_cost`·`lambda_latency`(0\~1, 기본 0.1), `group_window_seconds`(60\~86400, 기본 86400), `min_group`(2\~16, 기본 2)을 정합니다. 그룹 크기가 `min_group` 미만(`singleton`), 가격이 없거나 비용이 불완전(`cost_incomplete`), 지연 측정값이 없음(`latency_missing`)이면 추정하지 않고 정형을 건너뛰어(`reward_shaping: "not_applied"`) 기본 보상을 씁니다. 오프라인 확인은 `python -B -m decision_router.evaluate --bandit-reward`(스키마 `avdr.bandit-reward/1`, 외부 전송 없음)입니다.

장애를 `failure_kind`(`none`·`infra`·`policy`·`not_an_outcome`)로 나눕니다. `infra`(전송 실패·속도 제한·HTTP 오류·인증 실패·보내기 전 타임아웃)는 밴딧 학습에서 제외하고, `policy`(보낸 뒤 타임아웃·`send_unknown`·잘못된 응답)는 보상 0으로 학습하며, `not_an_outcome`(로컬 상한·예산 생략·설정 오류)은 결과도 실패도 아닙니다. `python -B -m decision_router.feedback RECEIPT infra-error`는 영수증을 소비하되 학습에 반영하지 않고 `excluded_feedback`에만 세며, `policy-error`는 보상 0을 적용합니다(기존 `correct`·`incorrect` 유지). `shadow_policy` 기록에는 실패 시 선택 필드 `failure_kind`·`failure_code`가 붙고, `evaluate --ope`에서는 `infra`·`not_an_outcome` 행을 추정에서 빼 `failure_breakdown`·`excluded_infra`로 보고하며 `policy` 행은 보상 0으로 강제합니다. `error_as_zero` 블록은 같은 분모를 유지한 채 실패 행을 0점으로 둔 추정치입니다. `--monitor` 행에 `failure_kind`나 `flags`가 있으면 `failure_breakdown`·`error_as_zero`, `audit` 블록이 더해집니다.

</details>

### 도구 검색과 카탈로그 점검

**코드 탐색**은 `code_search.tools`에 등록 도구를 연결해야 켜집니다. 정의·호출자·피호출자·변경 영향·의존성을 로컬에서 구분하고 후보 안에 해당 도구 한 자리를 확보합니다. 기본 질의 표지는 그대로이며 후보의 순서와 구성이 달라질 수 있습니다. 최종 추천은 기존 재정렬과 기권 기준(`tool_need_check`를 적용한 제출은 그 기준)을 따릅니다. [설정 예제](eval/code-search.example.json)에는 가상의 도구명이 들어 있습니다.

**검증 표시**는 `report_verification: true`로 켭니다. 모델명이 일치하고 응답 검사를 통과한 건수와 중재 결과를 표시합니다. 추론 실행 증명과 실제 업무 완료는 확인하지 않았다고 표시합니다. 두 기능의 기본값은 꺼짐입니다.

카탈로그가 크면 체크아웃한 저장소에서 `python -B -m decision_router.index`를 실행해 벡터를 미리 준비하세요. 바뀐 정의만 전송하며, 사전 준비를 생략하면 첫 검색에 이 작업의 비용과 지연이 포함됩니다.

#### `tool_need_check` 실측 비교 (1회 비교)

`tool_need_check: true`(기본 false)는 도구를 찾을 때 재정렬 대신 Jev에 후보마다 “이 요청에 필요한가?”를 예·아니요로 묻습니다. 공개 MCP 도구 105개와 AI가 지어낸 요청 30건(한국어 15건, 영어 15건)으로 실제 모델에서 한 번 비교한 결과는 아래와 같으며, 찾지 못한 3건은 모두 1단계 후보에 맞는 도구가 없었습니다. 정확도가 나아진다고 말하기에는 요청이 너무 적으므로 자신의 요청 몇 건에서 끈 결과와 비교한 뒤 쓰세요.

<!-- md-viz:start:tool-need-check -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/art/tool-need-check-dark.svg">
  <img src="docs/art/tool-need-check.svg" width="640" alt="tool_need_check 1회 실측 비교(재정렬 기본 vs tool_need_check): 결과 포함 25/30 vs 27/30, 전체 1위 20/30 vs 23/30, 한국어 1위 7/15 vs 11/15, 영어 1위 13/15 vs 12/15, 평균 노출 5개 vs 2.4개, 요청 1건 응답 시간 중앙값 297 ms vs 391 ms">
</picture>
<!-- md-viz:end:tool-need-check -->

<details>
<summary>전체 비교 수치 (공개 MCP 105개·생성 요청 30건 1회 실측)</summary>

| 지표 | 재정렬 (기본) | `tool_need_check` |
|---|--:|--:|
| 맞는 도구가 결과에 포함 (30건) | 25 | 27 |
| 맞는 도구가 1위 (전체 30건) | 20 | 23 |
| 맞는 도구가 1위 (한국어 15건) | 7 | 11 |
| 맞는 도구가 1위 (영어 15건) | 13 | 12 |
| 보여 준 도구 수 평균 | 5개 | 2.4개 |
| 요청 1건 응답 시간 중앙값 | 297 ms | 391 ms |

</details>

<details>
<summary>도구 검색·융합·tool_need_check·경계·개입 억제 옵션 상세</summary>

- `fusion`은 임베딩 순위와 BM25를 합치는 방식입니다. 기본값 `rrf`는 순위만 사용하고 `rrf_k`(1\~1000)로 조정합니다. `convex`는 두 점수를 각각 최소·최대로 정규화한 뒤 `fusion_alpha`(임베딩 쪽 가중치, 0\~1)로 가중 합산합니다. 어느 쪽이 나은지는 카탈로그마다 다릅니다. 바꾸기 전에 아래 `--compare-fusion`으로 자신의 질의에서 비교하세요.
- `hubness_norm`은 고차원 임베딩에서 특정 도구가 모든 질의 상위에 몰리는 허브니스(hubness)를 완화하는 선택 설정입니다(`"off"` 기본값, `"csls"` Cross-domain Similarity Local Scaling, `"qbnorm"` Querybank Normalization / Dynamic Inverted Softmax). 추가 임베딩 API 호출 없이 로컬 카탈로그 벡터로 계산합니다. `python -B -m decision_router.evaluate --hubness`로 로컬 캐시 벡터의 k-occurrence 왜도와 Robin Hood 지수를 오프라인 진단할 수 있습니다.
- 체크아웃한 저장소에서 `python -B -m decision_router.evaluate --compare-fusion labels.json`을 실행하면 라벨을 단 질의와 현재 카탈로그로 `rrf`와 `convex`를 비교합니다. 파일은 `[{"query": "질의", "gold": "카탈로그의 도구 이름"}, ...]` 형식의 UTF-8 JSON이며 1~2,000건, 4 MiB까지 받습니다. 결과는 보고만 하고 설정은 바꾸지 않습니다.
- 질의마다 훅과 같은 코드로 보낼 상태와 경로를 정합니다. 기본 모드에서는 서로 다른 질의도 의도 표지가 같으면 같은 상태가 되어 같은 후보를 받으므로, 같은 (상태, 정답) 쌍은 한 번만 세고 상태를 검정 단위로 씁니다. 도구 이름을 부르거나 재정렬을 요청한 질의는 융합을 거치지 않으므로 빼고, 정답이 카탈로그에 없거나 도구 검색으로 가지 않는 질의와 함께 그 수를 알립니다. 판단 모델에 먼저 묻는 질의는 모델이 `needs_tool`로 답했다고 가정하고 비교합니다.
- 정답이 재정렬 후보에 들었는지는 정확 부호 검정으로, 재정렬 전 순서에서 정답의 역순위는 부호 뒤집기 검정으로 비교합니다. 차이가 나는 상태가 20개 이하이면 모든 부호 조합을 세고, 그보다 많으면 시드를 고정해 20,000번 뽑습니다. 비교할 `fusion_alpha`는 결과를 보기 전에 `--alphas 0.3,0.7`처럼 3개까지 정할 수 있고, 유의수준 0.05를 그 수로 나눕니다. 지정하지 않으면 설정된 `fusion_alpha` 하나를 비교합니다.
- 차이가 나는 상태가 6개(가중치 2~3개면 7개)보다 적거나 차이가 유의하지 않으면 `undecidable`입니다. 이 라벨로는 두 방식을 가를 수 없다는 뜻이며 같다는 증거는 아닙니다. 카탈로그가 25개 이하이면 모든 항목이 재정렬 후보에 들어가므로 후보 포함 여부에서는 차이가 나지 않습니다.
- 벡터는 로컬 캐시에서 읽습니다. 빠진 벡터가 있으면 아무것도 보내지 않고, `--live`로 보낼 도구 항목과 상태, 요청 수를 출력한 뒤 종료 코드 1로 끝납니다. `--live`를 붙이면 그 목록만 임베딩합니다. 도구 항목은 훅과 같은 방식으로 보내고, 질의는 원문 대신 훅이 보낼 상태(기본은 의도 표지, 조건에 맞는 선택 구간이 있으면 그 구간)를 상태마다 1회, 한 번 실행에 최대 100회 보냅니다. 모두 과금 요청이며 하루 상한에는 세지 않습니다.
- `--live`로 받은 질의 벡터는 상태 폴더의 `vectors.sqlite3`에 질의 원문 없이 저장합니다. 저장한 지 30일이 지난 질의 벡터는 그 뒤 처음 캐시에 새 벡터를 쓸 때 지웁니다. 출력에서 선택 구간은 길이와 해시로만 표시합니다. 라벨 파일이나 설정이 잘못되면 질의를 인용하지 않는 오류를 내고 종료 코드 2로 끝납니다.
- 기본 모드의 BM25는 고른 의도 표지의 핵심어만 봅니다. 고정 머리말 `Local intent descriptors:`, 검색을 시작한 표지 `find tools or information`, 연결어 `or`는 BM25 질의에 넣지 않습니다. 그래서 이름·설명·예문·`body`에 `find`·`tools`·`or` 같은 낱말이 있다는 이유만으로 BM25 점수를 받는 도구는 없습니다. 임베딩과 재정렬에는 전과 같이 의도 표지 문장 전체를 보냅니다. 선택 구간을 보냈다면 BM25도 그 원문으로 계산합니다. BM25는 로컬에서만 계산합니다.
- 카탈로그 항목의 `body`(최대 4,000자)는 로컬 BM25 색인에만 사용합니다. 임베딩·재정렬 요청과 호스트에 돌아가는 결과에는 포함하지 않습니다.
- 재정렬한 후보에 붙는 `score`는 재정렬 모델이 매긴 관련도 점수이고 확률이 아닙니다. 0.9를 ‘90% 맞는다’로 읽지 말고, 같은 목록 안에서 순서를 비교하는 데 쓰세요. `rerank_min_score`는 이 점수와 같은 척도로 비교하므로 자신의 질의 몇 건에서 점수를 확인한 뒤 정하세요. 재정렬 모델이 바뀌면 척도도 달라질 수 있습니다. `rerank_min_gap_ratio`(0 초과 1 이하)를 지정하면 1위 점수에 이 비율을 곱한 값보다 낮은 후보를 뺍니다. 1위 점수가 0보다 클 때만 적용합니다.
- `tool_need_check` 동작 규칙:
  - **적용 조건**: `allow_selected_text`를 켜고 `<route-input>`으로 지정한 구간이 실제로 전송되는 제출의 도구 검색에만 적용합니다. 의도 표지만으로는 어떤 도구가 필요한지 물을 수 없어서입니다. 선택 구간이 없거나 민감 패턴에 걸렸을 때, 재정렬을 직접 요청하거나 선택 구간 밖에 `calendar.list`처럼 구분자가 있는 도구 이름을 적었을 때, 후보가 하나일 때는 이 설정을 꺼 둔 것과 똑같이 동작합니다. `allow_selected_text`가 꺼져 있으면 `doctor`가 `no_effect=tool_need_check:needs_allow_selected_text`로 알립니다.
  - **요청 수**: 후보 최대 25개의 질문을 요청 1건에 담아 보내고 재정렬 1건을 생략하므로 제출당 요청 수는 그대로입니다. 확인이 실패하면 재정렬을 이어서 하므로 1건 늘어납니다. 모두 하루 상한에 세며, 버킷은 `retrieval`이 아니라 `cheap`입니다. 상한에 걸리면 확인도 재정렬도 하지 않고 1단계 후보를 보여 줍니다.
  - **결과**: “필요하다”의 확률이 0.5 이상인 도구를 높은 순서로 최대 4개(`rerank_max_results`가 더 작으면 그만큼) 보여 줍니다. 하나도 없으면 가장 높은 2개(`rerank_max_results`가 1이면 1개)를 보여 주고, 맞는 도구가 없을 수 있다고 밝힙니다. 확률은 `score`가 아니라 `p_needed`에 적습니다. 모델이 보고한 값이며 보정하지 않았습니다. `rerank_min_score`·`rerank_min_gap_ratio`·`score_axes`는 재정렬 점수용이라 적용하지 않습니다. `report_detail`을 켜면 각주에 0.5 이상인 후보 수와 상한, 정렬 기준을 적습니다.
  - **실패**: 시간 초과·응답 형식 오류 등으로 확인이 실패하면 재정렬로 돌아가고 이유를 알립니다. 재정렬할 시간으로 1.5초를 남기며, 확인에 쓸 시간이 0.5초도 없으면 바로 재정렬합니다.
- `report_detail`을 켜면 후보 목록 JSON 뒤에 각주 한 문장을 붙입니다. 재정렬 뒤 남은 후보 중 보인 수와 상한(`rerank_max_results`), 1단계 후보 수와 25개 자리를 모두 채웠는지, `rerank_min_score`·`rerank_min_gap_ratio`로 뺀 수, 정렬 규칙(어떤 융합으로 1단계 후보를 골랐는지, 점수는 같은 목록 안에서만 비교하며 확률이 아니라는 것)을 적습니다.
- `rerank_min_score`로 후보가 모두 빠지면 기권 문구에 최고 점수, 기준, 비교한 후보 수를 넣고, 맞는 도구가 없다는 증거가 아니라고 밝힙니다. 예: `No matching catalog tool (abstained: best 0.4 < min 0.95 over 3 candidates; not proof that no suitable tool exists); handle directly without fabricating tool calls.` 이 설정을 쓰지 않으면 문구는 그대로입니다.
- `tool_provenance`를 켜면 후보마다 `found_by`가 붙습니다. `dense`는 임베딩 순위만으로, `dense+bm25`는 의도 표지의 핵심어나 선택 구간의 낱말이 BM25 색인에서도 일치한 후보입니다. 직접 지정한 후보는 `named`, 카탈로그 전체를 재정렬한 경우는 `catalog`입니다. 두 근거를 하나의 점수로 합쳐 표시하지 않습니다.
- `catalog_lint`는 도구 이름과 설명에서 “항상 이 도구를 사용”, “most effective function”처럼 도구를 설명하는 대신 선택하는 쪽에 지시하거나 자신을 최상급으로 내세우는 문구를 찾습니다. `flag`는 해당 후보에 `flags`를 붙이고, `drop`은 임베딩 전에 후보에서 제외한 뒤 제외한 수를 알립니다. 기본값은 `off`입니다. **주의**: `catalog_lint`는 알려진 문구 유형을 찾는 정규식 검사로, 다르게 표현했거나 검사를 피하도록 다듬은 설명은 통과할 수 있으므로 출처를 모르는 도구 설명을 안전하게 만들어 주지 않습니다. 정상 설명이 표시되면 문구를 고치거나 `flag`로 두고 직접 확인하세요.
- `score_axes: true`(기본 false, via-align 패턴)는 정렬 순서를 바꾸지 않고 각 제안에 관련도 `score`와 길이 보정 점수 `score_z = (score − m(L)) / (0.5 · m(L))`, `len_chars`, `axis_band`를 나란히 붙입니다. `m(L)`은 `score_axes`를 켠 실행에서만 로컬에 쌓는 `(설명 길이, 재정렬 점수)` 표본(숫자만, 최대 500건, `score_axes_samples.json`)에서 만든 선형 보간표이며 표본이 20건 미만이거나 길이 구간이 하나면 `score_z`는 `null`, 밴드는 `unknown`입니다. 밴드는 `score + z` 합을 `score_bands: {"high": …, "medium": …}`와 비교한 3단계(`high`/`medium`/`low`)이고 임계값을 정하지 않으면 `uncalibrated`입니다(via-align의 단백질 점수용 20/12 상수는 이식하지 않았습니다). `score` 순위와 `z` 순위가 어긋나면 `meta.score_axes.disagreement: true`와(`report_detail`이면) 고정 각주가 붙습니다. `meta`에는 숫자와 고정 문자열만 남깁니다.
- `intervention_guard`(기본 false, 또는 `{"enabled": true, "cooldown_seconds": 900, "resolved_ttl_seconds": 86400}`)는 같은 세션에서 같은 문장을 다시 제출했을 때만 반복 개입을 억제합니다. 문장이 조금이라도 다르거나 세션이 다르면 새 요청이고, 호스트가 세션을 알려 주지 않으면 아무것도 억제하지 않습니다. 실패로 끝난 제출은 기록하지 않으므로 다시 보내면 새로 시도합니다. 하루 상한 때문에 검토나 도구 검색을 건너뛴 제출은 실패로 치지 않습니다. 쿨다운 안의 반복이나 해결 표시(검토 합의·타이브레이커 합의) 이후 만료 전 반복은 원격 호출 없이 침묵하며, 호스트에 안내 문장도 넣지 않습니다. `report_egress` 같은 보고 줄도 빠지고, `telemetry`를 켰다면 억제한 사실만 로컬에 남습니다. “계속해 줘”처럼 짧은 문장도 똑같이 다시 보내면 반복입니다. 로컬 장부에는 세션·요청 문장·준비된 상태·질문 종류를 합친 키 다이제스트와 시각, 횟수만 남기고 원문과 세션 ID는 저장하지 않습니다. 명시적 요청(정밀 재평가·저비용 태깅·PPLX 지정·한국어/영어 재요청 표지)과 `catalog_digest`가 카탈로그 변경을 알리는 제출은 우회합니다. 처음부터 도구 검색으로 가는 요청에는 적용하지 않습니다. `calibration.profile_meta`와 `profile_max_age_days`를 두면 `doctor`가 프로필 나이를 검사하고, `fit_profile --recency-half-life-rows`는 오래된 행을 지우지 않고 할인해 재적합 후보를 만듭니다.
- `boundaries`(기본 false, 또는 `{"enabled": true, "path": "boundaries.toml", "default": "deny"}`)는 행동 클래스별 승인 경계를 TOML 파일로 선언하고, 모든 라우팅 분기(일반 판단, 도구 검색, 재정렬, 정확한 도구명 처리) 전에 결정적 센티널이 의도 표지만으로 평가합니다. 우선순위는 `deny` → `ask`(승인 필요) → `allow` → 기본값(기본 `deny`)입니다. `deny`는 원격 호출 없이 침묵하고, `ask`는 판단과 도구 제안에 승인 필요 표시를 붙여 보냅니다. 이 훅은 호스트의 도구 실행을 막지 못하므로 개입 여부 센티널일 뿐이며, 되돌리기 어려운 행동의 승인은 호스트 몫입니다. 파일이 없거나 잘못됐거나 256 KiB를 넘으면 경계가 조용히 꺼지지 않도록 전부 `deny`로 닫힙니다. Python 버전과 무관하게 단일 행의 제한 TOML 문법만 지원합니다(멀티라인·이스케이프 문자열 등은 거부). 다른 설정이 잘못돼 기본값을 써도 선언 경계는 유지합니다. `path`는 절대 경로를 권합니다(상대 경로는 훅 프로세스의 작업 폴더 기준). 명시적 요청(정밀 재평가 등)도 선언된 `deny`를 우회하지 않습니다. 장부에는 규칙 이름·판정·신호 집합의 키 다이제스트만 남습니다.
- `remindability`(기본 false, 또는 `{"enabled": true, "sent_ttl_seconds": 86400}`)는 주 판단 옆에 열린 루프인지(`open_loop`)와 이미 해결됐는지(`already_resolved`)를 함께 묻고, 둘 중 하나라도 아니면 침묵합니다. 같은 세션의 정확히 같은 요청·질문 내용·판정·모델 및 설정된 카탈로그 다이제스트가 일치할 때만 로컬 추천 반환 원장이 중복을 억제합니다. 의도 표지만 같은 다른 요청과 문장이 다른 요청은 합치지 않습니다. 명시적 재요청·정밀 재평가·저비용 태깅·PPLX 지정 및 감지된 카탈로그 변경에는 중복 억제를 적용하지 않습니다. 원장은 키 다이제스트만 저장하며 원문과 세션 ID를 저장하지 않습니다. 세션 정보가 없거나 TTL이 만료되면 중복을 억제하지 않습니다. 해결됐다고 판정한 같은 지문은 원장에서 지우므로 이후 열린 루프 판정은 이전 추천 때문에 억제되지 않습니다. 로컬 추천 반환은 실제 호스트 전달·확인이나 작업 완료의 증거가 아닙니다. 켜면 질문이 늘어 호출 토큰이 조금 늘고, 결정 캐시는 쓰지 않습니다.
- `tool_adjust`(기본 false, 또는 `{"enabled": true, "max_neighbors": 16, "max_rank_drop": 1, "max_score_drop_ratio": 0.1, "vote_weight": 0.2}`)는 현재 질의의 후보(최대 25개)와 이미 계산·캐시된 문서 벡터만으로 `query → 이웃 → 히트` 제3자 투표를 계산해 재정렬 입력 순서를 보정합니다. 경로 강도는 약한 링크 `min(cos(q,c), cos(c,h))`(0 미만은 0)이고 히트마다 가장 강한 `max_neighbors` 경로를 씁니다. `max_rank_drop`칸 넘게 내려가거나 조정 점수가 `max_score_drop_ratio` 넘게 떨어지는 후보는 원래 점수를 유지하고 `guard_blocked`에 셉니다. `meta.tool_adjust`는 `applied`, `voted_neighbors`, `changed_positions`, `guard_blocked` 숫자만 남기며, 재정렬 점수 자체는 건드리지 않습니다. 근거가 아직 없는 도메인 유추이므로 기본 꺼짐입니다.
- `content_key_order: true`(기본 false)는 동점 타이브레이커를 설정 배열 순서 대신 항목 내용(`name`, `description`, `examples`, `body`)의 정규화 JSON SHA-256 키(같으면 이름)로 바꿉니다. 카탈로그 배열 순서·시간·스레드와 무관하게 같은 순위가 나옵니다.
- `python -B -m decision_router.evaluate --tool-retrieval`은 기존 변형 수치를 유지하면서 `clean`(감사 플래그 행을 0점 처리하되 분모 유지; `query_names_answer`, `exact_name_shortcut`), `order_invariance`(카탈로그 배열 20회 셔플, `content_key_order` 켜짐 불일치 0), `truncation_monotonicity`(후보 상한 k와 표시 수 m 축소 시 접두사 보존; 기본 경로 불일치 0, usage boost·`tool_adjust` 비단조 사례는 관찰값) 블록을 더합니다. 모두 보고 전용입니다.

</details>

## 검증

[검수 예산과 도구 목록 점검](docs/review-checks.md)에서 오프라인 예제를 실행할 수 있습니다. 필수 도구가 128개 한도에 밀려 빠지는지 확인하고, 예상 검수 시간을 배정하고, 고정 표본의 오류 수 상한과 그룹별 예측 차이를 계산합니다.

[복합 도구·미검수 평가·추출 증거 검증](docs/review-evidence.md)은 기존 설정을 바꾸지 않는 선택적 오프라인 진단입니다.

### 호출 예산과 작업당 비용 비교

아래 명령은 저장소의 공개 예제로 실행합니다. 키나 원격 호출 없이 JSON 결과를 볼 수 있습니다.

```sh
python -B -m decision_router.evaluate --budget-sweep --budgets 2,3
python -B -m decision_router.evaluate --cross-domain-tools
python -B -m decision_router.evaluate --compare-inputs eval/code-search.base.json eval/code-search.example.json
python -B -m decision_router.evaluate --code-retrieval
python -B -m decision_router.evaluate --task-costs eval/task-costs.example.json
```

호출 한도와 캐시 초기 조건을 바꾼 뒤, 통과 건수와 준비 비용을 함께 확인합니다. `--task-costs`에는 호스트가 직접 기록한 성공 여부와 토큰·호출·시간·금액을 넣습니다. [입력 형식과 해석 방법](docs/evaluation.md)을 참고하세요.

### 기본 검사

```sh
python -B -m unittest discover -s tests -v
python -B -m decision_router.evaluate
python -B -m decision_router.gate
```

| 검사 | 확인하는 내용 |
|---|---|
| `runtime` | 실제 라우터에 모의 응답을 넣는 13건. 부정 표현, 응답 불일치 시 양쪽 선택, 실패 복구를 포함합니다. |
| `runtime_shortlist` | 기존 6개 예문의 임베딩 순위를 고정한 뒤 재정렬 직전 후보 위치를 확인합니다. 5건에는 등록 도구명이 들어 있습니다. |
| `component_simulations` | 원문과 의도 표지 핵심어의 BM25 비교, 미리 지정한 정오표를 이용한 승급 실험 등 개별 진단입니다. 실제 요청의 정확도는 여기서 추정할 수 없습니다. |
| `certified_threshold` | 고정 표본 24건으로는 기준을 인증할 수 없다는 결과를 그대로 보고합니다. 별도 모의 실험 300회에서는 인증한 기준이 실제 오류율 한도를 넘은 비율이 `delta` 이하인지 확인합니다. 탐색이 낸 기준은 모두 정확 검사기를 거치며, 검사기가 거부한 건수(`exact_checker.rejected`)가 0이어야 통과합니다. |
| `decision_router.gate` | 인증의 정의가 담긴 `spec.py`, 게이트, 기본 검증 테스트의 SHA-256이 `SPEC_LOCK.sha256`과 같은지, `spec.py`가 `fractions.Fraction` 외에는 가져오지 않는지 확인합니다. 깨끗한 인터프리터에서 명세를 불러와 예시 인증서 13개(판정마다 하나, 보조 함수의 조기 반환마다 하나)를 확인하면서 세 가지를 봅니다. 실제로 적재되는 모듈이 예상한 두 개뿐인지, `spec.py`의 실행 가능한 문장이 모두 한 번 이상 실행됐는지(`sys.settrace`), 확인하는 동안 PEP 578 감사 이벤트가 하나도 없는지입니다. 정적 검사와 적재 검사가 다르면 적재 검사를 따릅니다. 문장이 한 번 실행됐다고 모든 입력에서 옳다는 뜻은 아니고, 감사 훅은 감사 대상 동작만 보므로 격리 장치가 아닙니다. |
| `description_lint` | 정상 설명 26건이 표시되지 않고, 조작 문구를 넣은 설명 12건이 모두 표시되는지 확인합니다. |

<details>
<summary>비차단 진단·원격계측·오프라인 doctor·유료 API 검사 상세</summary>

`calibration_cascade.bootstrap`의 구간, `calibration_cascade.exact_interval`, `tool_retrieval.convex_fusion_diagnostic`, `certified_threshold.simulation.monte_carlo`, `perturbation_robustness`, `tool_retrieval`의 `clean`·`order_invariance`·`truncation_monotonicity`와 `evaluate --bandit-reward` 보고는 통과 여부에는 반영하지 않습니다. `evaluate`의 JSON은 ASCII로만 출력하므로 한글은 `\uXXXX` 형태로 보이고, JSON으로 읽으면 원래 글자가 됩니다.

- `exact_interval`은 같은 24행 정확도의 Clopper-Pearson 95% 구간입니다(23/24이면 0.789~0.999). 이 크기에서는 백분위 부트스트랩 구간이 실제 정확도를 95%보다 적게 포함합니다.
- `monte_carlo`는 모의 실험 300회의 위반율에 몬테카를로 표준오차, 단측 95% Clopper-Pearson 상한, 표준오차 0.01에 필요한 반복 수, 시드, Python 판과 플랫폼을 붙입니다. 위반이 15회이면 표준오차 0.0126, 상한 0.076입니다. 다른 기기와는 정수 개수, 검사기 판정, `portable_counts_sha256`만 비교하세요. 부동소수점 값은 플랫폼마다 마지막 자리가 다를 수 있습니다.
- `perturbation_robustness`는 고정 예문 13건의 띄어쓰기, 문장부호, 존댓말 어미, 한글·로마자 표기를 바꾸거나 오타를 넣은 변형 103건을 로컬에서 돌려, 의도 표지나 첫 경로가 바뀐 예문을 나열합니다. 외부 요청은 하지 않습니다. 지금은 뜻을 유지한 변형 81건 중 4건에서 첫 경로가 바뀝니다(두 칸 띄어쓰기의 `Look up`과 `Precision review`, `Precision 리뷰`, `저비용 tagging`). `미팅`·`오더`·`헬로`는 의도 표지로 인식하지 않습니다. 고치면 기본 라우팅이 바뀌므로 이번 판에서는 고치지 않았습니다. 오타 22건 중 6건에서 바뀐 경로는 실패가 아니라 정보로 보고합니다.

`telemetry`를 켠 뒤 `python -B -m decision_router.evaluate --telemetry script`를 실행하면 로컬 기록의 재평가 비율을 문자 종류별(`hangul`, `latin`, `mixed`, `other`)로 묶어 봅니다. `route`, `model`, `quality_dial`, `threshold_source`로도 묶을 수 있고, 외부 요청은 하지 않습니다. 출력의 `escalation_rate_vs_rest`는 각 그룹의 재평가 비율을 그 그룹을 뺀 나머지 판단과 Fisher 정확 검정으로 비교합니다. 전체 비율에는 그 그룹이 들어 있으므로 기준으로 쓰지 않습니다. 그룹과 나머지가 각각 판단 30건 이상일 때만 검정하고, 여러 그룹을 함께 검정하므로 유의수준 0.05를 검정한 그룹 수로 나눕니다. `unknown` 그룹은 검정하지 않습니다.

`telemetry` 기록의 각 줄에는 형식 표시 `"schema": "avdr.telemetry/2"`와 단계별 기록 `stages`가 있습니다. 이전 판이 쓴 줄에는 둘 다 없습니다. 단계(`embed`, `rerank`, `jev`, `gemini`, `wiz`, `pplx`)마다 상태, 걸린 시간(`ms`), 전송 시도 수(`calls`)를 남깁니다. 상태는 `ok`, `failed:<오류 코드>`(실패 시점 `send_stage` 포함), `skipped:<이유>`(`cache_hit`, `circuit_open`, `cost_budget`, `deadline`), `unavailable:budget`(시작하기 전에 시간을 다 씀), `not_attempted:local_cap`(하루 상한) 중 하나입니다. 필요하지 않았던 단계는 남기지 않습니다. 라우팅 전체 시간은 기존 `latency_ms`이며 파이썬 시작 시간은 포함하지 않습니다. `--telemetry` 출력에는 형식별 줄 수(`schemas`), 단계별 상태 수와 성공한 단계 시간의 중앙값·p90·p95·최댓값(`stages`), 전체 시간 분포(`total_ms`)가 추가됩니다. `first_attempt_seconds`를 정하기 전에 `stages.jev.ok_ms`를 확인하세요. Windows의 Python 3.12 이하에서는 시간 단위가 약 16ms여서 짧은 단계가 0으로 기록될 수 있습니다.

`--telemetry` 출력에는 `confidence_sequences`와 라벨 없는 입력 분포 변화 진단 `feature_drift`(전반부 vs 후반부 `script`·`route`·`strength_bin`의 TVD·JSD)가 함께 들어갑니다. 재평가 비율과, 재평가한 판단 중 두 답이 갈린 비율에 betting 기반 confidence sequence 구간을 붙입니다. 반복해서 들여다봐도 오류 예산을 다시 쓰지 않는 구간이며, 두 구간을 함께 볼 수 있도록 alpha를 나눕니다. 갈린 비율은 라벨링한 오류율이 아닙니다. 직접 라벨링한 `[오류 여부, 재평가 여부]` 기록은 `python -B -m decision_router.evaluate --monitor rows.json --error-target 0.1 [--e-gamma 0.01]`로 confidence sequence 구간, 비정상 급변 탐지 E-detector(`changepoint`: Shiryaev-Roberts·CUSUM, `ARL_0 >= 1/gamma`), 그리고 일반 운영 원인을 먼저 점검하는 경보 트리아지(`triage`: `needs_confirmation` vs `unexplained`)를 볼 수 있습니다. 보고만 하며 라우팅이나 보정을 자동으로 바꾸지 않습니다.

체크아웃한 저장소에서 `python -B -m decision_router.doctor [--certificate cert.json] [--model ...]`를 실행하면 외부로 아무것도 보내지 않고 `BIZROUTER_API_KEY` 존재 여부(값 미출력), 설정 유효성, 로컬 벡터 캐시 대 카탈로그 커버리지, 오늘의 일일 사용량·버킷·페이싱 `mu`, 원격계측 드리프트, 인증서 프로토콜 일치를 선언 사실(`facts`)과 실측 상태(`measured`)로 나누어 진단합니다.

설정 파일 최상위에 라우터가 읽지 않는 키가 있으면 `doctor`의 `settings` 검사가 `degraded`가 되고 `unknown_keys=1:decision_modle`처럼 개수와 이름을 알립니다. 오타가 난 키는 라우팅할 때 무시되므로, 선택 기능을 켰다고 생각했는데 꺼져 있는 경우를 찾는 데 쓰세요. 이 이유만으로 `ready`나 종료 코드가 바뀌지는 않습니다. 다만 하루 상한 키의 오타로 보이면 훅이 아무것도 보내지 않으므로([기준](#하루-상한과-잘못된-설정)) `settings`가 `failed`와 `invalid:daily_call_cap;unknown_keys=1:daily_call_cpa`가 되고 종료 코드는 1입니다. 모르는 키의 값은 출력하지 않습니다. 이름은 영문자, 한글, `$`, `_`, `-`, `.`으로만 되어 있고 40자 이하일 때 최대 10개까지 보여 줍니다. 숫자나 공백이 들어간 이름은 잘못 붙여 넣은 비밀값일 수 있어 개수에만 넣습니다. 한글 이름은 `\uXXXX` 형태로 출력됩니다. 메모용으로 넣은 `_comment` 같은 키도 모르는 키로 셉니다. 최상위만 보므로 `catalog` 항목 안의 모르는 키는 찾지 못합니다.

`settings` 검사는 설정이 적어 둔 대로 쓰이지 않는 다음 경우도 `degraded`로 알립니다. 문제가 여럿이면 `detail`에 `;`로 이어 적습니다. `ready`와 종료 코드는 바뀌지 않습니다.

| `detail` | 뜻 |
|---|---|
| `file_not_read:DR_CONFIG` | 환경 변수가 가리키는 설정 파일이 없어 기본값으로 동작합니다. 홈 폴더의 설정 폴더가 링크이고 그 안에 설정 파일이 없으면 `file_not_read:home`입니다. 그 자리에 무언가 있는데 읽지 못하면 `settings`가 `failed`이고 `invalid:configuration`입니다. 설정 파일을 만든 적이 없으면 알리지 않습니다. |
| `unknown_models=1:calibration.models` | `calibration`의 `models`, `escalation_thresholds`, `venn_abers`, `profile_meta`에 라우터가 모르는 모델 이름이 있어 그 항목이 적용되지 않습니다. 쓸 수 있는 이름은 `typesafe/jev-latest`, `bizrouter/wiz`, `google/gemini-decision-1`, `perplexity/pplx-decider-v1.3`입니다. 모르는 이름은 잘못 붙여 넣은 비밀값일 수 있어 출력하지 않습니다. |
| `skipped_catalog_entries=1:3 (name)` | `catalog`의 세 번째 항목은 이름이 잘못돼 쓰지 않습니다. 나머지 설정은 적용됩니다. 부분 이름의 뜻은 [선택 설정](#선택-설정)에 있습니다. |
| `no_effect=tool_need_check:needs_allow_selected_text` | `tool_need_check`를 켰지만 `allow_selected_text`가 꺼져 있어 한 번도 적용되지 않습니다. |
| `broken_text=catalog` | 도구의 설명이나 예문에 반쪽짜리 이모지처럼 UTF-8로 바꿀 수 없는 글자가 있습니다. 라우터는 그 글자를 `�`(U+FFFD)로 바꿔 읽으므로 요청은 실패하지 않지만, API로 보내고 화면에 보여 주는 글에 `�`가 들어갑니다. 분류표는 `broken_text=labels`입니다. 설정 파일에서 `\ud83d`처럼 `\ud8`에서 `\udf` 사이로 시작하면서 짝이 없는 표기를 찾아 고치세요([방법](docs/releases/v0.22.0.md#깨진-글자를-찾아-고치는-방법)). |

`broken_text`는 라우터가 쓰는 글만 봅니다. 도구의 스키마는 `catalog_digest`를 켰을 때, `body`는 `content_key_order`를 켰을 때만 검사하며, 이 두 곳의 글은 API로 보내지 않습니다. v0.21.0까지는 이런 글자가 있으면 그 글을 쓰는 요청이 실패하거나 설정 전체가 무시됐습니다.

설치된 CLI가 있으면 `python -B scripts/verify_hosts.py`로 [임시 프로필에서 설치와 훅을 확인](docs/installation.md#임시-프로필에서-설치-검증)합니다. GitHub Actions에서 **Run workflow**의 `verify_hosts`를 선택해 Ubuntu에서도 검사할 수 있습니다.

**유료 API 검사**는 `python -B -m decision_router.evaluate --live`로 따로 실행합니다. 개인 설정과 저장 상태를 격리하고 고정된 공개 예문 8건에 최대 20회 요청합니다. 종료 코드 0은 측정 완료를 뜻하며, 기대 결과와 일치했는지는 `all_pass`와 각 문항의 `passed`로 확인합니다. `--compare-fusion`과 함께 쓴 `--live`는 공개 예문 대신 비교에 빠진 벡터만 요청합니다.

</details>

복합 인증의 두 위험 주장과 증거를 따로 재검증하려면 [오프라인 인증 검증](docs/certificate-audit.md)을 사용하세요. 다중 모델 상관 실패·유효 투표 감사(`panel_audit`), 가중·비교환 콘포멀 위험 제어(`weighted_crc`), 능동 검수 표본 선별·LURE 추정(`active_eval`)도 오프라인 명령으로 제공되며, 기존 `certify --check`와 기본 라우팅은 그대로입니다.

[GitHub Actions 실행 기록](https://github.com/Technoetic/decision-router/actions/workflows/test.yml) · [v0.33.0 릴리스 노트](docs/releases/v0.33.0.md) · [참고 문헌](docs/references.md) · [참고 문헌과 다른 점](docs/deviations.md)

<!-- md-viz:start:repo-tree -->
<details><summary>라우터 소스와 파일별 역할 (30개 모듈 + 주요 디렉터리)</summary>

```text
decision-router/
├── decision_router/     ← 라우터 패키지 (Python 3.10+ 표준 라이브러리 전용, 30개 모듈)
│   ├── __init__.py      ← 파이썬 패키지 선언
│   ├── active_eval.py   ← 불확실성 기반 능동 검수 표본 선별과 비편향 LURE 위험 추정
│   ├── bandit.py        ← 첫 모델 선택, 검증된 피드백 집계, 감쇠·그룹 상대 보상·BaRP 분리형 밴딧·ExAUL 온라인 기권
│   ├── boundaries.py    ← 행동 클래스별 TOML 경계 선언과 원격 호출 전 결정적 센티널 (deny → ask → allow)
│   ├── cache.py         ← 검증형 결정 캐시, 서킷브레이커, 비민감 원격계측, 하루/3-버킷 상한·Dual Mirror Descent 페이싱
│   ├── calibration.py   ← 마진·엔트로피, PAVA 등단조 보정, 계층(Mondrian)·실패 의존성 설정, 캐스케이드 합의 중재
│   ├── catalog.py       ← 도구 카탈로그, TDWA·BM25 융합, CSLS/QB-Norm, 콘포멀 컷오프·다양성 선택, 러그풀 핀닝·확장 보안 린트
│   ├── certificate_audit.py ← 복합 인증(오류율·재평가율) 오프라인 재검증과 증거 결속 영수증
│   ├── certify.py       ← 라벨링한 판단 기록에서 재평가 기준 인증(단일·2D Learn-then-Test 다중 리스크)과 인증서 재확인
│   ├── code_search.py   ← 명시적으로 등록한 코드 탐색 도구와 로컬 목적 연결
│   ├── cross_domain.py  ← 고정 합성 크로스 도메인 도구 라우팅 오프라인 비교
│   ├── doctor.py        ← 오프라인 사전 준비 상태 진단(선언 facts vs 실측 measured, diagnostics_checked·인증서 점검)
│   ├── evaluate.py      ← 오프라인 회귀 검사, 원격계측·드리프트·허브니스 진단, 융합 비교, OPE·모니터링, 실모델 평가
│   ├── evidence.py      ← 오프라인 호출 예산, 설정 변경, 실제 작업 완료당 비용 비교
│   ├── feedback.py      ← 일회용 확인 코드로 첫 판단의 정오·장애 유형 기록
│   ├── fit_profile.py   ← 시간순 라벨 기록에서 Beta·Platt·temperature·isotonic 적합 및 Venn-Abers 다중확률 구간
│   ├── gate.py          ← 명세 잠금 대조, 구문 트리 검사, 실제 적재 모듈·실행 줄·감사 이벤트 검사
│   ├── host.py          ← 호스트 이벤트(Claude Code·Codex·agy)와 중복 제출 처리
│   ├── index.py         ← 도구 벡터 사전 생성 명령
│   ├── inputs.py        ← NFKC/UTS #39 정규화, 부정어 가드, 3단 최소화·의도 표지 17종 추출
│   ├── intervention.py  ← 반복 개입 억제 가드(intervention_guard)와 remindability 게이트 원장
│   ├── monitor.py       ← betting confidence sequence, Shiryaev-Roberts/CUSUM E-detector, 경보 트리아지, 피처 드리프트
│   ├── panel_audit.py   ← Dawid-Skene EM, 유효 독립 투표 수(n_eff), CopRoute 보완 에스컬레이션, 판정 근거 등급
│   ├── providers.py     ← BizRouter Keep-Alive 요청, 점수 보존 리랭크, 응답 검증, 단계별 시간 배분
│   ├── router.py        ← 모델 선택, 보정·페이싱·보완 모델 기반 재평가, 합의 표기, 전송 내역·상한·섀도 정책
│   ├── score_shift.py   ← 고정 구간 점수 분포 이동 오프라인 진단 및 선택적 가중 CRC 진단
│   ├── shadow.py        ← 섀도 정책 로깅, 경계 ε-탐색, IPS·SNIPS·DR·SWITCH-DR·PSIS·OPE CS·슬레이트/캐스케이드-DR OPE
│   ├── silence_eval.py  ← 침묵이 정답인 실패 쌍 28건 오프라인 평가 하네스
│   ├── spec.py          ← 잠긴 명세: 인증의 정의와 정확 정수 검사기 (fractions.Fraction만 사용)
│   └── weighted_crc.py  ← CRC·비교환/가중 CRC·Monte Carlo 콘포멀·Mondrian 계층 보정·운용 범위 신뢰도 게이트
├── docs/                ← 설치·평가·참고 문헌·릴리스 노트와 시각화 자산
├── eval/                ← 오프라인 평가용 공개 고정 데이터셋과 설정 예시
├── scripts/             ← 호스트 CLI 임시 프로필 설치 검증 스크립트
├── tests/               ← 오프라인 단위·회귀·닫힌 선택지 검증 테스트 스위트
├── hook.py              ← 세 호스트 훅 진입점
└── SPEC_LOCK.sha256     ← spec.py, gate.py, tests/test_spec_sanity.py의 SHA-256 기록
```

</details>
<!-- md-viz:end:repo-tree -->

**공급자 문서**　[검색·재정렬 API](https://bizrouter.ai/docs/embeddings) · [판단 API](https://bizrouter.ai/docs/decisions) · [Jev 모델 지정](https://bizrouter.ai/docs/systemone) · [Perplexity Decider v1.3](https://huggingface.co/perplexity-ai/pplx-decider-v1.3)

## 라이선스

[MIT 라이선스](LICENSE)로 배포합니다. GitLab·Square 토큰 형식은 [gitleaks](https://github.com/gitleaks/gitleaks)(MIT)의 기본 규칙을 따랐고, 그 고지는 [제3자 고지](THIRD_PARTY_NOTICES.md)에 있습니다.
