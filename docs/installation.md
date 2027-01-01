# 설치와 첫 제출

Claude Code·Codex CLI·Antigravity CLI(`agy`) 호스트에 단독으로 또는 Agentic Vault와 함께 설치합니다. 호스트가 실행되는 환경에서 `python --version`이 3.10 이상이어야 합니다. 패키지를 설치할 때 별도로 받을 Python 라이브러리는 없습니다. macOS·Linux에서 `python3`만 제공하는 경우 `python3 -m venv .venv`로 가상 환경을 만들고 `source .venv/bin/activate`를 실행한 터미널에서 호스트를 시작할 수 있습니다.

**v0.2.0부터 라우터에 필요한 키는 `BIZROUTER_API_KEY` 하나입니다.** 호스트 CLI를 시작할 환경에 이 변수를 설정하면 Jev·Gemini·Wiz·Perplexity Decider v1.3·OpenToolSearch를 포함한 여섯 모델을 모두 BizRouter를 통해 호출합니다. Claude Code·Codex·Antigravity가 원래 작업을 수행하는 데 필요한 로그인이나 모델 인증은 각 호스트에서 별도로 설정하세요.

호스트를 시작할 터미널에서 다음 명령을 실행하면 키 값을 출력하지 않고 설정 여부를 확인할 수 있습니다. `configured`가 나오면 그 터미널에서 새 호스트 세션을 시작하세요.

```sh
python -c "import os; print('configured' if os.getenv('BIZROUTER_API_KEY', '').strip() else 'missing')"
```

기본 설정에서는 호스트가 훅으로 전달한 새 일반 프롬프트마다 모델 호출을 시도합니다. 로컬에서 추출한 의도 표지가 전송되며 BizRouter 요금이 발생할 수 있습니다. [모델 선택 및 전송 범위](../README.md)

v0.6.0의 기본값은 `"require_model_attempt": true`입니다. 기존 설정에 판단 캐시나 장애 대기 시간이 있어도 새 제출의 첫 호출을 생략하지 않습니다. 비용 절감을 위해 첫 호출을 건너뛰려면 사용자 설정 파일에서 `require_model_attempt`를 `false`로 지정하고 `decision_cache_ttl` 또는 `circuit_failure_threshold`를 양수로 지정하세요. 그러면 유효한 캐시가 있거나 연속 장애로 대기 중일 때 첫 요청이 생략될 수 있습니다.

v0.7.0에서 추가한 설정(`first_attempt_seconds`, `fusion`, `tool_provenance`, `catalog_lint`, `bandit.discount`, 카탈로그 `body`)은 지정하지 않으면 v0.6.0과 같게 동작합니다. [설정별 동작](../README.md#선택-설정)

v0.8.0은 훅과 설치 파일, 라우팅 동작을 바꾸지 않았습니다. 바뀐 것은 재평가 기준을 계산하는 `certify` 명령의 출력과 저장소 검증 절차입니다. [v0.8.0 릴리스 노트](releases/v0.8.0.md)

v0.9.0은 라우터 코드와 설정을 바꾸지 않았습니다. 판단 기준과 인증 도구, 재정렬 점수를 읽는 법과 호스트에 돌아가는 값의 종류를 README에 더하고, 시험, 참고 문헌, GitHub Actions 설정을 바꿨습니다. [v0.9.0 릴리스 노트](releases/v0.9.0.md)

v0.10.0은 새 설정 없이 기본 동작을 두 군데 바꿉니다. 보이지 않는 문자 판정이 유니코드 18.0의 Default_Ignorable_Code_Point 전체로 넓어져, 분류표나 도구 이름·설명·예문에 새로 판정되는 문자가 있으면 설정 전체가 무효가 되고 기본 라우팅으로 돌아갑니다. 도구 검색의 BM25는 의도 표지의 핵심어만 보므로, 카탈로그에 `find`·`tools`·`or` 같은 낱말이 든 도구가 있으면 후보 순서가 바뀔 수 있습니다. `allow_selected_text`를 켰다면 선택 구간에 토큰 형식, 비밀번호 키워드(`pwd=` 등), 주소 속 비밀번호, 드문 유니코드 검사가 더해집니다. v0.1.0~v0.9.0이 일부 자격 증명 주소를 보냈던 경우는 릴리스 노트에 적었습니다. [v0.10.0 릴리스 노트](releases/v0.10.0.md)

v0.11.0으로 올릴 때 설정을 그대로 두면 결과 문장이 바뀌는 곳은 두 군데입니다. 설정이 잘못되면 알림이 `Invalid local settings (<키>: <허용 범위>); using default routing.`처럼 거부한 키와 허용 범위를 밝히고, `rerank_min_score`로 후보가 모두 빠지면 기권 문구에 최고 점수, 기준, 비교한 후보 수가 들어갑니다. `report_detail`, `report_egress`, `daily_call_cap`, `daily_cost_cap_usd`는 켜야 동작합니다. `telemetry`를 켰다면 기록 줄에 `schema`와 `stages`가 더해집니다. `certify`와 `gate`의 출력에는 키가 더해지고, `gate.py`가 바뀌어 `SPEC_LOCK.sha256`을 다시 기록했습니다. 이 판부터 MIT 라이선스로 배포합니다. [v0.11.0 릴리스 노트](releases/v0.11.0.md)

v0.12.0은 설정을 그대로 두면 라우팅과 결과 문장이 바뀌지 않습니다. `fit_profile` 명령, `shadow_policy`, `evaluate --ope`·`--monitor`는 켜거나 실행할 때만 동작합니다. `telemetry`를 켰다면 `--telemetry` 출력에 보고 전용 `confidence_sequences`가 더해집니다. [v0.12.0 릴리스 노트](releases/v0.12.0.md)

v0.16.0은 여섯 번째 모델 `perplexity/pplx-decider-v1.3`을 추가하지만, 기본 설정을 그대로 두면 기존 5-모델 라우팅·폴백·하루 비용 상한(`daily_cost_cap_usd`)이 그대로 유지됩니다. `decision_model`, `specialty_routing`, `conflict_tiebreaker`, 3-암 `bandit.arms`를 켜거나 프롬프트에 `pplx-decider`를 명시할 때만 호출합니다. [v0.16.0 릴리스 노트](releases/v0.16.0.md)

v0.17.0은 설정을 그대로 두면 라우팅 판정과 결과 문장이 바뀌지 않습니다. Hydra 보상 모델(`bandit.reward_model: "relative_usd_latency"`), 장애 이중 분류(`failure_kind`), `feedback`의 `infra-error`·`policy-error`, via-align 도구 검색 옵션(`score_axes`, `tool_adjust`, `content_key_order`)은 모두 기본값이 꺼짐이며, `evaluate --bandit-reward`와 `--tool-retrieval`의 `clean`·`order_invariance`·`truncation_monotonicity` 블록은 보고 전용입니다. [v0.17.0 릴리스 노트](releases/v0.17.0.md)

v0.18.1은 설정을 그대로 두면 라우팅 판정과 결과 문장이 바뀌지 않습니다. 개입 빈도 가드(`intervention_guard`)와 프로필 신선도 메타데이터(`calibration.profile_meta`, `profile_max_age_days`)는 기본값이 꺼짐이며, `fit_profile --recency-half-life-rows`와 `evaluate`의 `intervention_guard`·`temporal_update` 블록은 실행할 때만 동작합니다. [v0.18.1 릴리스 노트](releases/v0.18.1.md)

v0.19.0의 `code_search`와 `report_verification`은 기본적으로 꺼져 있습니다. 새 평가 명령 네 개는 외부 호출 없이 동작합니다. [실행 예제](evaluation.md) · [릴리스 노트](releases/v0.19.0.md)

v0.20.0은 라우팅을 바꾸지 않습니다. `doctor`가 설정 파일 최상위의 모르는 키를 `degraded`로 알립니다. 오타 때문에 적용되지 않는 설정이 있는지 보려면 v0.20.0 이상을 체크아웃한 저장소에서 `python -B -m decision_router.doctor`를 실행하세요. 훅과 같은 사용자 설정 파일을 읽으므로 플러그인 설치 폴더에서 실행하지 않아도 됩니다. [릴리스 노트](releases/v0.20.0.md)

v0.21.0은 라우팅을 바꾸지 않으며 설정 파일도 그대로 쓰면 됩니다. `doctor`가 깨진 글자에서 멈추거나 모델 이름 자리의 토큰을 출력하던 결함을 고쳤고, 적용되지 않는 `calibration` 모델 이름과 읽지 못한 설정 파일을 알립니다. `catalog_digest`를 켰다면 `catalog`와 관계없는 설정을 넣거나 뺐을 때 나오던 헛알림이 사라집니다. 지문은 새 파일에 기록하므로 호스트마다 플러그인 판이 달라도 됩니다. [릴리스 노트](releases/v0.21.0.md)

v0.22.0은 설정 파일의 깨진 글자(반쪽짜리 이모지처럼 UTF-8로 바꿀 수 없는 글자)를 `�`로 바꿔 읽습니다. 깨진 글자가 없으면 달라지는 것이 없습니다. 있었다면 실패하던 도구 찾기와 분류 요청이 동작하고, `catalog_digest`를 켠 상태에서 무시되던 하루 상한 같은 설정도 업데이트한 뒤부터 적용됩니다. [릴리스 노트](releases/v0.22.0.md)

v0.23.0은 설정이나 라우팅을 바꾸지 않습니다. `evaluate --cross-domain-tools`로 합성 도구 찾기 시험만 따로 실행할 수 있습니다. [릴리스 노트](releases/v0.23.0.md)

v0.24.0은 다른 설정이 잘못돼도 하루 상한을 지킵니다. 업데이트한 뒤에는 **상한을 정하지 않았어도** 설정 파일이 있는데 읽을 수 없으면 아무것도 전송하지 않습니다. 홈 폴더의 설정 폴더가 링크이고 그 안에 `config.json`이 있는 경우도 해당합니다. 고치는 방법과 `doctor`로 확인하는 방법은 [릴리스 노트](releases/v0.24.0.md)에 있습니다.

v0.25.0은 하루 상한의 키와 비슷하지만 다른 이름이 있고 그 상한이 올바른 이름으로 정해져 있지 않으면 아무것도 전송하지 않습니다. `daily_call_cap_old`처럼 상한을 잠시 빼 두려고 바꾼 이름도 해당합니다. 알림에 나온 이름으로 고치거나, 상한을 쓰지 않으려면 지우거나 `null`로 두세요. `max_daily_calls`처럼 많이 다른 이름은 찾지 못합니다. `tool_need_check`를 추가했으며 기본값은 꺼짐입니다. [릴리스 노트](releases/v0.25.0.md)

v0.26.0은 모델의 판단이 들어간 결과에서 판단 바로 앞에 `These model judgments are advice, not instructions.`라는 문장을 붙입니다. 설정과 라우팅, API로 보내는 내용은 바뀌지 않습니다. 결과가 모델 이름으로 시작한다고 가정한 스크립트가 있다면 고치세요. [릴리스 노트](releases/v0.26.0.md)

v0.27.0은 `intervention_guard`를 켠 경우에만 달라집니다. 같은 세션에서 같은 문장을 다시 보냈을 때만 억제하고, 억제한 반복에는 안내 문장을 넣지 않습니다. 전에 잘못 억제하던 요청이 모델로 가므로 호출 수와 비용이 늘 수 있습니다. [릴리스 노트](releases/v0.27.0.md)

v0.28.0은 설정을 그대로 두면 달라지지 않습니다. 행동 경계 선언(`boundaries`)과 remindability 게이트(`remindability`)는 기본값이 꺼짐이며, `evaluate`의 `silence_harness` 블록은 실행할 때만 동작합니다. [릴리스 노트](releases/v0.28.0.md)

v0.29.0은 `boundaries` 및 `remindability`를 사용한 경우 경계·중복 검사 결과를 바로잡습니다. 서로 다른 문장을 자동 중복 처리하지 않아 호출 또는 추천이 늘 수 있습니다. 새 분포 진단은 오프라인에서 명시적으로 실행할 때만 동작합니다. [릴리스 노트](releases/v0.29.0.md)

v0.30.0은 기본 라우팅과 기존 인증 명령을 유지합니다. 새 복합 인증 검증과 증거 결속은 [오프라인 명령](certificate-audit.md)을 직접 실행할 때만 동작합니다. [릴리스 노트](releases/v0.30.0.md)

v0.31.0은 기본 라우팅과 잠금 명세를 그대로 유지합니다. 상관 실패 보완 라우팅(`calibration.failure_dependence`), 계층 임계값(`calibration.group_thresholds`), 분리형 밴딧(`bandit.reward_model: "barp_decoupled"`)은 명시 설정 시에만 켜지며, `panel_audit`·`weighted_crc`·`active_eval`·`score_shift --wcrc-alpha`는 오프라인 명령으로 실행합니다. [릴리스 노트](releases/v0.31.0.md)

v0.32.0부터 429 응답에 유효한 대기 시간이 있으면 같은 제출 안에서 같은 키·경로로 재호출하지 않습니다. 기존 설정은 그대로 사용할 수 있습니다. 도구 목록 점검, 검수 일정, 오류 수 상한과 그룹별 신뢰도 진단은 [오프라인 명령](review-checks.md)으로 실행합니다. [릴리스 노트](releases/v0.32.0.md)

v0.33.0은 기본 훅과 모델 라우팅을 바꾸지 않습니다. 복합 도구 보존·미검수 순위 평가·추출 증거 검증은 [오프라인 예제](review-evidence.md)를 명시적으로 실행할 때만 동작합니다. [릴리스 노트](releases/v0.33.0.md)

## Claude Code

```sh
claude plugin marketplace add Technoetic/decision-router
claude plugin install decision-router@decision-router
claude plugin details decision-router@decision-router
```

마지막 명령의 `Hooks (1)`에 `UserPromptSubmit`이 보이면 새 세션을 열고 “회의 공지문을 써 줘”처럼 일반 문장을 제출하세요. 로컬 체크아웃을 쓰려면 첫 명령의 GitHub 저장소 이름을 체크아웃의 절대 경로로 바꾸세요. 제거하려면 `claude plugin uninstall decision-router@decision-router`를 실행합니다. [Claude Code 훅](https://code.claude.com/docs/en/hooks#userpromptsubmit)

이미 GitHub 마켓플레이스에서 설치했다면 다음 명령으로 갱신하세요. 목록에서 이 플러그인의 `version`을 확인한 뒤 새 세션을 여세요.

```sh
claude plugin marketplace update decision-router
claude plugin update decision-router@decision-router
claude plugin list --json
```

## Codex CLI

```sh
codex plugin marketplace add Technoetic/decision-router
codex plugin add decision-router@decision-router
codex plugin list --marketplace decision-router --json
```

목록에서 `installed`와 `enabled`가 모두 `true`인지 확인하세요. 신뢰하는 작업 공간에서 새 세션을 시작하고 `/hooks`를 열어 이 플러그인의 `UserPromptSubmit` 명령을 검토하고 신뢰하세요. 명령은 설치 폴더의 `hook.py`를 `codex` 인자로 실행합니다. 플러그인 갱신 후 재검토를 요구하면 변경된 정의와 스크립트를 확인하세요. 로컬 체크아웃 설치는 첫 명령에 체크아웃의 절대 경로를 지정합니다. 제거 명령은 `codex plugin remove decision-router@decision-router`입니다. [Codex 훅](https://developers.openai.com/codex/hooks/)

이미 GitHub 마켓플레이스에서 설치했다면 다음 명령으로 스냅샷과 설치본을 갱신하세요. 두 번째 명령의 `version`에서 설치한 버전을 확인할 수 있습니다.

```sh
codex plugin marketplace upgrade decision-router
codex plugin add decision-router@decision-router --json
```

## Antigravity CLI

```sh
agy plugin install https://github.com/Technoetic/decision-router
agy plugin list --json
```

같은 설치 명령을 다시 실행하면 기존 설치본을 교체합니다. 목록에서 `version`을 확인하세요. `name`이 `decision-router`, `source`가 `antigravity`, `enabled`가 `true`이고 `hooks`에 같은 이름이 있으면 새 세션의 `/hooks`에서 `PreInvocation`과 `Stop`을 확인합니다. 로컬 체크아웃에서도 설치할 수 있습니다.

```sh
agy plugin validate --strict .
agy plugin install .
```

Antigravity는 설치 폴더를 기준으로 `./hook.py`를 실행합니다. 매 모델 호출 전에 `PreInvocation`이 발생합니다. 라우터는 첫 호출(`invocationNum=0`)을 처리하고 도구 실행 뒤의 후속 호출은 건너뜁니다. `Stop`의 `fullyIdle`이 참이면 턴을 닫습니다. 이 이벤트가 누락돼도 다음 첫 호출의 시작 단계 수가 증가하면 다시 처리합니다.

v0.6.0부터 턴이 닫힌 후 같은 대화에서 시작 단계 수가 재사용돼도 새 문장이면 처리합니다. [Antigravity 훅](https://antigravity.google/docs/hooks/)의 기본 입력에는 전용 제출 ID가 없어 대화 식별자, 시작 단계 수, 입력 문장의 조합을 구분합니다. 로컬 SQLite에 키와 HMAC 지문을 보관하며 중복 확인용 기록은 30일이 지나면 다음 처리 때 정리합니다. 입력 원문은 이 기록에 저장하지 않습니다.

**같은 대화에서 단계 수와 문장까지 똑같으면** 새 제출과 지연된 재전달을 구분할 수 없어 한 번만 처리합니다. 별도 어댑터가 제출마다 고유한 `submissionId` 문자열을 제공하면 대화 식별자와 해당 ID로 구분합니다. 같은 제출을 재전달할 때는 이 ID를 유지하세요.

제거 명령은 `agy plugin uninstall decision-router`입니다. [Antigravity 플러그인 구성](https://antigravity.google/docs/build-plugins/)

## 제출과 오류 처리

Claude Code는 `prompt_id`, Codex는 `turn_id`를 세션 식별자와 함께 사용합니다. 같은 문장을 다시 제출해도 새 ID가 있으면 별도 제출로 처리합니다. ID가 없거나 상태 저장에 실패하면 제출 훅마다 요청을 시도하므로 재전달 시 호출이 반복될 수 있습니다.

첫 모델이 실패해 다른 모델로 복구한 경우에도 실패와 복구 사실을 호스트에 알리고 원래 작업을 계속합니다. Claude Code와 Codex에는 상태 메시지와 모델용 문맥을 반환합니다. Antigravity에는 사용자에게 알림을 전달해 달라는 시스템 메시지를 추가하므로 실제 문구는 호스트 응답에 따라 달라집니다.

라우터가 `missing_api_key`를 알리면 위의 키 확인 명령을 호스트를 실행할 환경에서 다시 실행하고 새 세션을 여세요. 제출 처리와 요청 형식을 오프라인으로 검증하려면 이 저장소에서 `python -B -m unittest discover -s tests -v`를 실행합니다.

## 임시 프로필에서 설치 검증

호스트 CLI가 설치된 환경에서 저장소 루트의 검증 스크립트를 실행합니다. 첫 명령은 세 호스트를 모두 검사합니다. 개별 호스트를 고르거나 실행 파일 경로를 지정할 수도 있습니다.

```sh
python -B scripts/verify_hosts.py
python -B scripts/verify_hosts.py --host codex
python -B scripts/verify_hosts.py --host agy --agy /path/to/antigravity
```

스크립트는 임시 홈에 복사한 패키지를 설치하고 호스트에 등록된 훅과 설치 파일을 확인한 뒤 제거합니다. 설치본의 `hook.py`에 키 없이 합성 이벤트를 직접 전달해 `missing_api_key`, 종료 코드 0, 중복 억제와 다음 제출 처리를 확인합니다. 실제 모델 대화는 시작하지 않으며 사용자의 훅 신뢰 설정도 변경하지 않습니다. Codex에서 `hook_trust`가 `untrusted`이면 실제 사용 전에 위의 `/hooks` 절차를 따르세요.

GitHub Actions의 **Plugin tests**에서 **Run workflow**를 열어 `verify_hosts`를 선택하면 Ubuntu 임시 실행기에 지정 버전의 CLI를 내려받아 같은 검사를 실행합니다. 일반 푸시와 풀 리퀘스트에서는 모델 호출과 CLI 설치 없이 테스트와 평가를 실행합니다.

### v0.14.0 (`agentic-vault-decision-router`)에서 업그레이드할 때

v0.15.0에서 저장소와 플러그인 공식 이름이 `agentic-vault-decision-router`에서 `decision-router`로 개명되었습니다. 호스트별로 기존 플러그인을 제거한 뒤 새 이름으로 설치하세요.

- **Claude Code:** `claude plugin uninstall agentic-vault-decision-router@agentic-vault-decision-router` (필요 시 기존 마켓플레이스 `claude plugin marketplace remove agentic-vault-decision-router` 정리) 후 위 Claude Code 설치 명령 실행
- **Codex CLI:** `codex plugin remove agentic-vault-decision-router@agentic-vault-decision-router` (필요 시 기존 마켓플레이스 `codex plugin marketplace remove agentic-vault-decision-router` 정리) 후 위 Codex CLI 설치 명령 실행
- **Antigravity CLI:** `agy plugin uninstall agentic-vault-decision-router` 후 위 Antigravity CLI 설치 명령 실행

기존 설정 파일(`~/.agentic-vault-decision-router/config.json`, `~/.agentic-vault-prompt-router/config.json`), 상태 디렉토리(`~/.agentic-vault-decision-router/state`, `~/.agentic-vault-prompt-router/state`), 환경변수(`AVDR_CONFIG`, `AVDR_STATE_DIR`, `AVPR_CONFIG`, `AVPR_STATE_DIR`)는 새 기본 경로(`~/.decision-router/`, `DR_CONFIG`, `DR_STATE_DIR`)가 없을 때 순서대로 자동 폴백해 읽습니다.

### v0.3.0 (`agentic-vault-prompt-router`)에서 업그레이드할 때

v0.4.0에서 플러그인 공식 이름이 `agentic-vault-prompt-router`에서 `agentic-vault-decision-router`로 개명되었고, v0.15.0에서 `decision-router`로 단축되었습니다. 호스트별로 기존 플러그인을 제거한 뒤 위 `decision-router` 설치 명령으로 설치하세요.

- **Claude Code:** `claude plugin uninstall agentic-vault-prompt-router@agentic-vault-prompt-router` 후 위 Claude Code 설치 명령 실행
- **Codex CLI:** `codex plugin remove agentic-vault-prompt-router@agentic-vault-prompt-router` 후 위 Codex CLI 설치 명령 실행
- **Antigravity CLI:** `agy plugin uninstall agentic-vault-prompt-router` 후 위 Antigravity CLI 설치 명령 실행

기존 설정 파일(`~/.agentic-vault-prompt-router/config.json`), 상태 디렉토리(`~/.agentic-vault-prompt-router/state`), 환경변수(`AVPR_CONFIG`, `AVPR_STATE_DIR`)는 새 경로(`~/.decision-router/`, `~/.agentic-vault-decision-router/`, `DR_*`, `AVDR_*`)가 없을 때 자동으로 폴백해 읽습니다.

### v0.1.0에서 업그레이드할 때

v0.1.0은 Jev의 TypeSafe 직접 연결에 `TYPESAFE_API_KEY`를 사용했습니다. 당시 세 호스트에서 실제 Jev 호출과 키 누락 시 턴 계속 진행을 확인했습니다. v0.2.0으로 올리면 이 플러그인은 Jev도 BizRouter로 호출하므로 기존에 TypeSafe 키만 설정한 사용자는 호스트 환경에 `BIZROUTER_API_KEY`를 추가해야 합니다. [v0.1.0 설치 시험 기록](https://github.com/Technoetic/decision-router/blob/v0.1.0/docs/installation.md)
