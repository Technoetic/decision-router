# 예산·비용과 코드 검색 재현하기

Python 3.10 이상에서 저장소 루트를 작업 폴더로 엽니다. 아래 네 명령은 키 없이 동작하며 네트워크로 요청을 보내지 않습니다. 결과는 표준 출력의 JSON입니다. 보고서를 보관할 때는 사용한 Git 태그 또는 커밋도 함께 기록하세요.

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

- 설정을 생략하거나 `false`로 두면 기존 검색을 유지합니다. 함수명과 경로를 추출해 보내지 않습니다. 기본 모드의 외부 질의 표지는 유지되고, 재정렬 대상인 **등록 도구의 순서와 구성은 바뀔 수 있습니다**. 선택 구간을 직접 보내는 모드에서는 새 분류를 적용하지 않습니다.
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

## 분포 변화와 판단 위험 (v0.29.0)

키 없이 `python -B -m decision_router.score_shift eval/score-shift.example.json`을 실행합니다. 고정 점수 구간별 소스 오류율과 대상 분포, 지지 부족을 보고하는 별도 진단입니다. [입력, 대조군 및 한계](score-shift.md)를 읽으세요. 보정·인증·자동 승격은 하지 않습니다.
