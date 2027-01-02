# 평가와 점검 명령

> [!NOTE]
> 이 글과 여기서 이어지는 글의 `python -B -m decision_router.…` 명령(`evaluate`, `gate`, `doctor`, `certify`, `catalog_audit` 등)은 **이 저장소를 내려받은 폴더에서** 실행합니다. 플러그인만 설치한 상태에서는 쓸 수 없습니다.
>
> ```sh
> git clone https://github.com/Technoetic/decision-router
> cd decision-router
> ```

훅(`decision-router-hook`)을 고치거나 설정을 세밀하게 정할 때 쓰는 명령입니다. 글을 분류하는 도구를 쓰는 데에는 필요하지 않습니다. Python 3.10 이상이 있으면 됩니다. 결과는 JSON으로 나옵니다. 결과를 보관할 때는 쓴 판의 번호나 커밋도 함께 적어 두세요.

`--live`를 붙인 명령만 BizRouter로 보내고 요금이 듭니다. `decision_router.index`도 보냅니다. 나머지는 아무것도 보내지 않고 키도 필요 없습니다.

| 하고 싶은 일 | 보기 |
|---|---|
| 설정이 제대로 쓰이는지 확인 | [설정 점검하기](#설정-점검하기) |
| 코드를 고친 뒤 확인 | [기본 점검](#6-기본-점검), [실제 서비스로 8건 확인하기](#7-실제-서비스로-8건-확인하기) |
| 다시 묻는 기준 정하기 | [다시 묻는 기준 정하기](#다시-묻는-기준-정하기) |
| 도구 찾는 방법 비교 | [두 가지 합치는 방법 비교하기](#두-가지-합치는-방법-비교하기) |
| 걸린 시간 보기 | [걸린 시간과 다시 묻는 비율 보기](#걸린-시간과-다시-묻는-비율-보기) |
| 비용과 코드 찾기 시험 | 아래 1~5 |

다음 네 명령은 1~4에서 설명합니다.

```sh
python -B -m decision_router.evaluate --budget-sweep --budgets 1,2,3,10
python -B -m decision_router.evaluate --compare-inputs eval/code-search.base.json eval/code-search.example.json
python -B -m decision_router.evaluate --code-retrieval
python -B -m decision_router.evaluate --task-costs eval/task-costs.example.json
```

## 1. 첫 요청에 드는 비용 확인하기

`--budget-sweep`은 고정된 13개 공개 시험 사례의 추천과 판단 경로를 모의 응답으로 채점합니다. 기존 `evaluate`의 `all_pass` 판정은 유지됩니다. `--budgets`를 생략하면 한도를 1·2·3·10회로 바꿔 봅니다. 1부터 10 사이 정수를 중복 없이 쉼표로 나열할 수 있습니다.

각 한도에서 정방향과 역방향을 따로 실행하고 캐시를 다음과 같이 제어합니다.

| 조건 | 시작 상태 | 사례당 2회 한도, 정방향 | 본 평가 호출 | 준비 호출 |
|---|---|---:|---:|---:|
| `fresh` | 사례마다 새 폴더 | 11/13 | 18 | 0 |
| `shared` | 빈 폴더에서 시작해 묶음 안에서 공유 | 12/13 | 18 | 0 |
| `warm` | `calendar-ko`를 별도로 실행한 뒤 공유 | 13/13 | 18 | 3 |

`shared`에서 2회로 제한하면 첫 검색의 질의·도구 설명 임베딩이 한도를 채워 재정렬이 생략됩니다. 이후 검색은 이미 만든 도구 벡터를 씁니다. 순서를 바꾸면 첫 실패도 `calendar-ko`에서 `orders-en`으로 바뀝니다. 준비 호출까지 합하면 `warm`은 21회입니다.

`avdr.budget-sweep/1`의 `manifest`는 공개 예제와 공개 설정의 지문, 평가 순서, 초기 조건, 제외 규칙을 담습니다. 무작위 추출을 사용하지 않아 `seed`는 `null`입니다. `blocks`의 각 결과는 다음 항목으로 확인합니다.

- `planned`는 예정 건수, `graded`는 정답과 오답을 합한 건수입니다. 한도 도달, 인프라 오류, 미채점은 `outcomes`에 따로 집계합니다.
- `cases`에서 각 판정의 기대값과 관측값, 경로, 호출 단계와 종료 사유를 찾을 수 있습니다. `request_limit`에서는 일부 후보가 맞아도 필요한 경로를 끝내지 못했습니다.
- `attempts.total`은 `attempts.cases`와 `attempts.setup`의 합계입니다. `setup` 단계가 실패하면 해당 묶음의 본 평가를 모두 미채점으로 둡니다.
- 종료 코드 0은 측정 완료를 뜻합니다. 예상된 한도 도달과 오답도 관측값입니다. 미채점이나 인프라 오류가 남으면 1, 입력이 잘못되면 2를 반환합니다.

## 2. 검색에 쓰인 입력 비교하기

`--compare-inputs`에는 비교할 두 설정 파일의 경로를 차례대로 지정합니다. `avdr.input-comparison/1`은 변경 여부만 냅니다. 설정값, 경로, 도구명, 질문, 원문이나 비공개 내용의 해시는 출력하지 않습니다.

| 표시 | 비교 범위 |
|---|---|
| `catalog_digest` | 기존 프롬프트 캐시 진단용 이름·설명·스키마 |
| `effective_records` | 설명 검사와 제외 규칙을 거친 실제 도구명과 설명 |
| `retrieval_content` | 검색 대상 항목의 이름·설명·예문·로컬 본문을 정규화한 내용 키 |
| `catalog_order` | 검색 대상 목록 순서. 동점이 없더라도 순서가 달라지면 표시 |
| `examples`, `bodies` | 설정 파일에서 읽은 전체 예문과 로컬 본문 |
| `settings_except_catalog` | 카탈로그 외 설정. 기본값을 명시한 경우도 달라질 수 있음 |

예제 두 파일은 같은 목록을 사용하므로 `settings_except_catalog`만 참입니다. 본문만 바꾸면 `bodies`와 `retrieval_content`가 바뀝니다. 실제 실행의 캐시, 과거 도구 이용 기록, 원격 모델 변경은 비교 범위 밖입니다. 두 실행의 조건을 기록할 때는 비교에 포함하거나 제외한 이유도 함께 남기세요.

## 3. 코드 탐색 도구 연결하기

[설정 예제](../eval/code-search.example.json)에 쓰인 이름은 가상입니다. 실제 호스트에 등록된 도구가 있을 때 `catalog`와 `code_search.tools`에 같은 이름을 사용하세요. 아래 설정은 기존 목록에 `symbol.callers`와 `spannercg_explore`가 등록돼 있다고 가정합니다.

```json
{
  "ask_without_text": true,
  "code_search": {
    "tools": {
      "callers": "symbol.callers",
      "explore": "spannercg_explore"
    }
  },
  "tool_provenance": true,
  "report_verification": true
}
```

| 목적 | 한국어 예 | English |
|---|---|---|
| `definition` | 함수의 정의를 찾아 줘 | Find the definition of this function |
| `callers` | 이 함수의 호출자를 찾아 줘 | Find callers of this function |
| `callees` | 이 함수의 피호출자를 찾아 줘 | Find the callees of this function |
| `impact` | 함수 변경 영향 범위를 찾아 줘 | Find the impact of editing this function |
| `dependencies` | 함수 의존성을 찾아 줘 | Find the dependencies of this function |

- **`<route-input>`으로 표시한 글에는 쓰지 않습니다.** v0.34.0부터는 `"ask_without_text": true`를 켰을 때만 효과가 있습니다. 함수 이름과 경로를 뽑아 보내지 않고, 다시 정렬할 **등록 도구의 순서와 구성만 바뀔 수 있습니다**. 설정을 생략하거나 `false`로 두면 쓰지 않습니다.
- 판단 모델을 먼저 거치는 요청은 `needs_tool`일 때 도구를 검색합니다. 명시적인 도구 탐색은 바로 검색할 수 있습니다. 한 가지 목적이 뚜렷하고 등록된 도구가 있으면 최대 25개 후보 안에 한 자리를 확보합니다. 해당 도구가 없으면 등록된 `explore`를 사용하고, 둘 다 없으면 원래 순서를 유지합니다.
- 직접 지정한 도구, 여러 목적이 섞인 문장, 무관한 질문과 제외된 도구를 우선 대상으로 삼지 않습니다. `tool_provenance`가 켜져 있으면 선택 근거를 `code-intent`로 표시합니다. 기존 재정렬 점수와 기권 기준이 최종 결과에 적용됩니다. 라우터는 추천한 도구를 실행하지 않습니다.
- 호스트가 `code_search`에 `indexed_revision`과 `current_revision`을 40자 또는 64자 16진 전체 커밋으로, `dirty`를 불리언으로 제공할 수 있습니다. 버전이 다르거나 작업 파일이 바뀌면 확인 안내를 붙입니다. 두 값이 같고 `dirty: false`여야 두 버전이 일치한다고 표시합니다. 나머지는 미확인입니다. 라우터가 Git이나 그래프 서버를 조회하지 않으므로 값 갱신은 호스트가 담당합니다.
- `--compare-fusion`에서는 이 설정을 켰을 때 경로와 로컬 목적까지 구분합니다. 동일한 전송 상태의 벡터는 공유합니다. 통계 검정에서는 같은 상태에 속한 번역과 변형을 독립 표본으로 세지 않습니다. 직접 명시한 도구가 검색을 건너뛰면 비교에서 제외합니다. 과거 사용량은 비교 시작 때 한 번 읽으며 평가 중 사용 이력과 개입 기록은 갱신하지 않습니다.

`--code-retrieval`은 가상 도구 32개, 한영 20문장과 대조 문장 4개를 사용합니다. 도구 벡터를 미리 제공하고 판단 모델은 도구가 필요하다고 가정합니다. `pool_hit`, `top1`, `mock_calls`를 구분해 보세요. 모든 점수가 같으면 순서가 중요하지만 특정 도구가 계속 높은 점수를 받으면 후보 진입이 최종 1위로 이어지지 않습니다. 이 시험은 코드 연결 상태를 확인합니다. 실제 검색 정확도나 토큰 절감률은 별도 측정이 필요합니다.

## 4. 실제로 완료한 작업당 비용 계산하기

[예시 측정치](../eval/task-costs.example.json)는 설명용으로 만든 값입니다. 호스트가 같은 과제 집합으로 측정한 UTF-8 JSON 배열 또는 한 줄에 한 객체인 JSONL을 `--task-costs`에 전달합니다. 파일은 4 MiB 이하, 전체 1~10,000행입니다. 본문과 비밀값은 기록하지 마세요.

| 필드 | 규칙 |
|---|---|
| `arm` | `baseline` 또는 `candidate`. 한 방식만 집계 가능. 두 방식은 작업 ID 집합이 같아야 함 |
| `phase` | `task`, `setup`, `refresh` 중 하나. 준비와 갱신은 해당 묶음에서 지출한 만큼만 별도 행으로 기록 |
| `task_id`, `success` | `task`에만 필수. 방식별 고유한 1~128자 식별자와 호스트 채점 결과 `true`, `false`, `null` 중 하나 |
| `calls`, `tokens`, `elapsed_ms` | 해당 행의 전체 호출 수, 전체 토큰, 경과 밀리초. 재시도와 실패 포함 |
| `cost_microusd` | 선택 항목. 1달러는 1,000,000 단위. 가격을 모르면 필드를 생략 |

모든 수량은 0부터 10¹²까지의 정수입니다. `avdr.task-costs/1`에는 작업 ID가 남지 않습니다. 성공당 사용량은 **실패·준비·갱신을 포함한 총량 ÷ 성공 건수**입니다. 예제에서 기준 방식은 7,000토큰으로 1건을, 후보 방식은 7,700토큰으로 2건을 완료했습니다. 성공당 토큰은 각각 7,000과 3,850입니다. 두 방식을 함께 넣으면 `comparison.outcomes`에서 성공으로 바뀐 작업(`gained`)과 실패로 바뀐 작업(`lost`)을 구분합니다. `candidate_minus_baseline_per_success`는 후보의 성공당 사용량에서 기준값을 뺍니다. 어느 쪽이든 계산할 수 없으면 차이도 `null`입니다. 시간은 행별 경과 시간의 합이므로 병렬로 실행한 경우 실제 벽시계 시간과 다릅니다.

완료 여부가 누락된 행은 `success: null`로 전달합니다. 해당 방식의 성공률·성공당 비용은 `null`이 되고 종료 코드 1을 반환합니다. 성공이 0건인 경우에도 성공당 사용량은 `null`입니다. 가격이 빠진 행이 있으면 합산 금액을 추산하지 않습니다. 제공한 행만 집계하므로 준비 기록을 빼면 그 비용이 자동으로 복원되지 않습니다.

## 5. 검증 문구 읽기

`report_verification`의 기본값은 `false`입니다. 켜면 응답 형식과 모델 식별자가 검사를 통과한 건수, 판단 중재 기준 충족 여부, 추론 실행 증명 확인 여부, 업무 완료 여부를 구분합니다. 캐시 적중으로 호출을 건너뛴 결과는 새로 확인한 응답에 포함되지 않습니다. 실제 모델 가중치와 실행 증명은 확인하지 않으며, 업무 결과는 호스트가 별도로 채점합니다.

## 6. 기본 점검

아무것도 보내지 않고, 키도 필요 없습니다.

```sh
python -B -m unittest discover -s tests -v
python -B -m decision_router.evaluate
python -B -m decision_router.gate
```

`evaluate`의 결과는 ASCII로만 나오므로 한글은 `\uXXXX`로 보입니다. JSON으로 읽으면 원래 글자가 됩니다.

| 항목 | 확인하는 것 |
|---|---|
| `runtime` | 훅에 가짜 응답을 넣어 정해 둔 예문이 기대한 길로 가는지 봅니다. |
| `runtime_shortlist` | 정해 둔 점수를 넣었을 때 다시 정렬하기 직전의 도구 순서를 봅니다. |
| `component_simulations` | 부분마다 따로 돌리는 모의 실험입니다. |
| `certified_threshold` | 표본 24건으로는 기준을 인증할 수 없다는 결과와, 모의 실험 300회에서 약속한 오류율을 넘은 비율이 `delta` 이하인지를 봅니다. |
| `description_lint` | 정상 도구 설명은 표시하지 않고 조작한 설명은 표시하는지 봅니다. |
| `perturbation_robustness` | 예문의 띄어쓰기, 말투, 표기를 바꾸거나 오타를 넣었을 때 길이 달라진 예문을 나열합니다. 합격 여부에는 넣지 않습니다. |
| `gate` | 인증의 정의가 든 `spec.py`와 관련 파일이 `SPEC_LOCK.sha256`의 값과 같은지, `spec.py`가 정해 둔 모듈만 읽는지 봅니다. |

**이 점검은 실제 요청에서 얼마나 맞는지를 보여 주지 않습니다.** 응답이 가짜이거나 정해 둔 점수입니다. 실제 서비스로 잰 값은 [측정 기록](measurements.md)에 있습니다.

## 7. 실제 서비스로 8건 확인하기

```sh
python -B -m decision_router.evaluate --live
```

`BIZROUTER_API_KEY`가 필요하고 요금이 듭니다. 저장소에 있는 예문 8건을 최대 20번 보냅니다. 개인 설정은 읽지 않으므로 하루 한도도 적용되지 않습니다. 종료 코드 0은 끝까지 쟀다는 뜻입니다. 기대한 답이 나왔는지는 `all_pass`와 예문마다 있는 `passed`로 보세요.

## 설정 점검하기

```sh
python -B -m decision_router.doctor
```

훅이 읽는 설정 파일을 똑같이 읽어 키가 있는지(값은 나오지 않음), 설정이 올바른지, 도구의 값이 얼마나 저장돼 있는지, 오늘 얼마나 썼는지 알려 줍니다. 아무것도 보내지 않습니다. 인증서를 확인하려면 `--certificate cert.json`을 붙입니다.

`settings` 항목의 `detail`에 다음이 나오면 적은 대로 쓰이지 않는 설정이 있습니다.

| `detail` | 뜻 |
|---|---|
| `file_not_read:DR_CONFIG` | 환경 변수가 가리키는 파일이 없어 기본값으로 움직입니다. 홈 폴더의 설정 폴더가 링크인데 설정 파일이 없으면 `file_not_read:home`입니다. |
| `invalid:…` | 쓸 수 없는 값이 있습니다. 뒤에 설정 이름이 나옵니다. 파일을 읽지 못하면 `invalid:configuration`입니다. |
| `unknown_keys=1:decision_modle` | 모르는 이름이 있습니다. 대개 오타입니다. 가장 바깥의 이름만 봅니다. 숫자나 빈칸이 든 이름은 잘못 붙여 넣은 비밀값일 수 있어 개수로만 셉니다. |
| `unknown_models=1:calibration.models` | `calibration`에 모르는 모델 이름이 있어 그 항목을 쓰지 않습니다. |
| `skipped_catalog_entries=1:3 (name)` | `catalog`의 셋째 항목은 이름이 잘못돼 쓰지 않습니다. |
| `no_effect=tool_need_check:needs_allow_selected_text` | `allow_selected_text`가 꺼져 있어 `tool_need_check`가 쓰이지 않습니다. |
| `broken_text=catalog` | 설명이나 예문에 깨진 글자가 있습니다([고치는 방법](releases/v0.22.0.md#깨진-글자를-찾아-고치는-방법)). |

## 다시 묻는 기준 정하기

훅은 답의 세기가 0.8보다 낮으면 다시 묻습니다([설명](hook-details.md#모델과-다시-묻기)). 아래 두 명령은 직접 정답을 확인한 기록으로 이 기준을 계산합니다. 파일을 읽기만 하고 아무것도 보내지 않습니다.

### 기준 계산하기 (`certify`)

```sh
python -B -m decision_router.certify pairs.json --alpha 0.1 --delta 0.1
python -B -m decision_router.certify pairs.json --check certificate.json
```

`pairs.json`은 첫 판단의 `[세기, 맞았는지]`를 모은 목록입니다. 결과의 `apply`를 설정에 옮기면, 세기가 그 기준 이상인 첫 판단의 오류율이 `alpha` 이하라는 말이 `1 - delta` 이상의 확률로 맞습니다. 기록이 모자라면 기준을 내지 않고 `certified: false`라고 적습니다. 오류가 하나도 없을 때 `alpha`와 `delta`가 0.1이면 22건이 필요합니다.

이 말은 다음을 모두 지켰을 때만 맞습니다.

- **앞으로 들어올 요청과 같은 종류의 기록이어야 합니다.** 첫 판단 전부를 확인하거나, 정답을 보기 전에 무작위로 고른 일부만 확인하세요. 틀려 보이는 것만 골라 확인하면 안 됩니다.
- **한 번만 돌려야 합니다.** 기록 수를 먼저 정하고 그만큼 모은 뒤 한 번 실행하세요. 통과할 때까지 되풀이하면 잘못 통과할 확률이 커집니다. 예를 들어 실제 오류율이 0.11이고 시험할 기준이 하나일 때, 200건으로 한 번 돌리면 잘못 통과할 확률이 0.039이지만, 한 건 더할 때마다 돌리면 0.207, 10건마다 돌리면 0.148입니다. 여러 번 돌릴 계획이면 횟수를 미리 정하고 `--planned-runs 3`처럼 적으세요. 여러 모델의 기준을 함께 믿으려 할 때도 같습니다.
- **기준을 계산한 기록으로 프로필을 만들지 마세요.** 아래 `fit_profile`에 쓴 기록과 겹치면 오류율이 낮게 나옵니다.
- **모델이나 질문이 바뀌면 다시 계산해야 합니다.** 결과의 `certificate`를 저장해 두고 `--check`로 확인하면, 계산할 때와 달라진 것을 `protocol_differs`로 알려 줍니다. 계산할 때 `--model`을 적었다면 확인할 때도 똑같이 적으세요. `labels`의 글은 비교하지 않으므로 바꿨다면 다시 계산하세요. `typesafe/jev-latest`는 이름이 같아도 안의 모델이 바뀔 수 있습니다.

`--max-escalation 0.3`을 붙이면 다시 묻는 비율의 한도도 함께 지키는 기준을 찾습니다. 두 가지를 함께 확인한 결과는 [인증서 다시 확인하기](certificate-audit.md)로 따로 검사할 수 있습니다. 다시 묻기는 첫 판단에만 적용되므로 Wiz나 Gemini의 기준을 계산해 넣어도 쓰이지 않습니다.

<details>
<summary>0.8이라는 기준의 뜻과 확인 결과 읽기</summary>

세기가 맞을 확률과 같다면, 세기가 t 이상일 때만 첫 판단을 쓰는 규칙은 맞으면 1점, 틀리면 −t/(1−t)점, 다시 물으면 0점으로 셀 때 기대 점수가 가장 높습니다([Kalai 외, arXiv:2509.04664](https://arxiv.org/abs/2509.04664)). 0.8이면 틀린 판단 하나가 맞은 판단 넷을 지웁니다. 다만 기본 설정의 세기는 모델이 스스로 매긴 값이라 맞을 확률이 아닙니다. 다시 묻는 데에도 돈이 들고 그 답도 틀릴 수 있습니다. 그러니 0.8은 근거를 재서 정한 값이 아닙니다.

`--check`에서 `holds`가 참이면 그 기준은 이 기록에서 유효합니다. `fixed_sequence_result`까지 참이면 계산이 멈추는 바로 그 자리입니다. `holds`만 참이면 더 낮은 기준도 통과하거나, 적힌 멈춘 자리가 기록과 다릅니다.

`telemetry` 기록의 세기는 소수 넷째 자리로 반올림한 값입니다. 0.79996은 다시 묻지만 기록에는 0.8로 남으므로, 기준과 같은 값은 `escalated`로 실제로 다시 물었는지 확인하세요.

</details>

### 세기를 맞은 비율로 바꾸기 (`fit_profile`)

```sh
python -B -m decision_router.fit_profile pairs.json
```

시간순으로 적은 첫 판단의 `[모델이 말한 세기, 맞았는지]` 기록이 40건 이상 필요합니다. 앞의 70%로 여러 방법을 맞춰 보고, 떼어 둔 뒤의 30%에서 원래 값보다 나아진 방법만 고릅니다. 고르면 결과의 `apply`를 설정에 옮깁니다. 나아진 것이 없으면 `accepted: false`와 이유만 적습니다. `--recency-half-life-rows`를 붙이면 오래된 기록을 덜 봅니다.

설정에는 다음처럼 들어갑니다. `max_x`는 세기 구간의 위 끝, `p`는 그 구간에서 맞은 비율입니다. 아래 숫자는 예시입니다.

```json
{
  "calibration": {
    "models": {
      "typesafe/jev-latest": [{"max_x": 0.7, "p": 0.6}, {"max_x": 1.0, "p": 0.9}]
    }
  }
}
```

## 두 가지 합치는 방법 비교하기

도구를 찾을 때 뜻으로 찾은 순서와 낱말로 찾은 순서를 합치는 `fusion`의 두 방법을 내 도구 목록으로 비교합니다.

```sh
python -B -m decision_router.evaluate --compare-fusion labels.json
python -B -m decision_router.evaluate --compare-fusion labels.json --live
```

`labels.json`은 `[{"query": "요청", "gold": "맞는 도구의 이름"}]` 모양이고 2,000건까지 넣을 수 있습니다.

- 첫 명령은 아무것도 보내지 않습니다. 저장된 값이 모자라면 무엇을 보낼지 보여 주고 종료 코드 1로 끝납니다.
- `--live`를 붙이면 모자란 것을 BizRouter로 보냅니다. 요금이 들고 하루 한도에 세지 않습니다. `<route-input>`으로 표시한 요청은 그 글을, 표시하지 않은 요청은 낱말로 붙인 이름만 보냅니다.
- 표시하지 않은 요청들은 붙은 이름이 같으면 한 건으로 셉니다. 비교하려면 `allow_selected_text`를 켜고 요청에 표시를 넣으세요.
- 비교할 `fusion_alpha`는 결과를 보기 전에 `--alphas 0.3,0.7`처럼 3개까지 정할 수 있습니다.
- `undecidable`은 이 자료로는 어느 쪽이 나은지 알 수 없다는 뜻이고, 같다는 뜻이 아닙니다. 차이가 나는 요청이 6개보다 적으면 늘 이렇게 나옵니다. 도구가 25개 이하이면 모두 후보에 들어가므로 후보에 들었는지는 차이가 나지 않습니다.
- 결과만 보여 주고 설정은 바꾸지 않습니다.

`python -B -m decision_router.evaluate --hubness`는 어떤 요청에나 자꾸 올라오는 도구가 있는지 저장된 값으로 봅니다. `--tool-retrieval`은 지어낸 도구로 찾기 단계를 점검하고, `--cross-domain-tools`는 분야가 다른 도구로 점검합니다. 셋 다 아무것도 보내지 않습니다.

## 걸린 시간과 다시 묻는 비율 보기

설정에서 `telemetry`를 켜고 쓴 뒤 실행합니다.

```sh
python -B -m decision_router.evaluate --telemetry script
```

`script`(글자 종류), `route`(무엇을 물었나), `model`, `quality_dial`, `threshold_source` 가운데 하나로 묶습니다. 아무것도 보내지 않습니다.

- `stages`에는 단계마다 걸린 시간의 중앙값과 느린 쪽 값, 실패와 생략의 수가 나옵니다. `first_attempt_seconds`를 정하기 전에 `stages.jev.ok_ms`를 보세요. 전체 시간(`total_ms`)에는 Python이 시작하는 시간이 들어 있지 않습니다.
- 생략한 까닭은 `skipped:` 뒤에 `cache_hit`, `circuit_open`, `cost_budget`, `deadline`, `retry_after`, `intervention_cooldown`, `intervention_resolved` 가운데 하나로 적힙니다. 하루 한도 때문이면 `not_attempted:local_cap`입니다.
- `escalation_rate_vs_rest`는 한 묶음의 다시 묻는 비율을 나머지와 견줍니다. 양쪽이 30건 이상일 때만 검정합니다.
- `feature_drift`는 기록의 앞쪽 절반과 뒤쪽 절반이 얼마나 다른지 보여 줍니다.
- Windows의 Python 3.12 이하에서는 시간을 약 16ms 단위로 재므로 짧은 단계가 0으로 나올 수 있습니다.

직접 확인한 `[틀렸는지, 다시 물었는지]` 기록이 있으면 오류율이 목표보다 높아졌는지 볼 수 있습니다.

```sh
python -B -m decision_router.evaluate --monitor rows.json --error-target 0.1
```

결과의 구간은 여러 번 들여다봐도 되는 계산입니다. 설정을 바꾸지는 않습니다.

## 기록으로 다른 기준 평가하기

[`shadow_policy`](hook-details.md#기준을-바꿔-견주기)를 켜고 모은 `shadow.jsonl`의 각 줄에 숫자 `reward`를 붙입니다. 예를 들어 마지막 답이 맞으면 1, 틀리면 0입니다.

```sh
python -B -m decision_router.evaluate --ope rows.jsonl
```

- 다른 기준을 썼다면 얼마나 좋았을지를 여러 방법으로 계산합니다(`IPS`, `SNIPS`, `DR` 등). 방법마다 값이 크게 다르면 믿기 어렵습니다.
- `k_hat`이 0.7 이상이면 값을 믿지 마세요.
- `promotion_gate`는 `promote`, `hold`, `reject` 가운데 하나입니다. 이 결과가 설정을 바꾸지는 않습니다.
- `epsilon`이 0인 기록만 있으면 두 기준이 갈린 경우에 실제로 해 본 적이 없으므로 계산하지 않고 `unsupported_counterfactual_rows`로 알립니다.
- `failure_kind`가 `infra`나 `not_an_outcome`인 줄은 빼고, `policy`인 줄은 `reward`를 0으로 봅니다. 실패를 모두 0점으로 센 값은 `error_as_zero`에 따로 나옵니다.

## 그 밖의 명령

| 글 | 명령 |
|---|---|
| [호출 제한과 검수 예산](review-checks.md) | `catalog_audit`, `active_eval`, `calibration_audit` |
| [복합 도구, 미검수 평가, 추출 증거](review-evidence.md) | `catalog_audit`, `judgment_audit`, `review_evidence` |
| [인증서 다시 확인하기](certificate-audit.md) | `certificate_audit` |
| [점수의 분포가 달라졌을 때](score-shift.md) | `score_shift` |

여러 모델이 함께 틀리는 정도를 보는 `panel_audit`과 오래된 기록에 무게를 덜 주는 `weighted_crc`는 [v0.31.0 릴리스 노트](releases/v0.31.0.md)에 설명이 있습니다. 모두 아무것도 보내지 않습니다.
