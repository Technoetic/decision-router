# 호출 제한과 검수 예산

429 대기 지시는 기존 훅에서 자동으로 처리합니다. 아래 네 예제는 저장소 루트에서 Python 3.10 이상으로 실행합니다. API 키나 네트워크가 필요 없습니다. 저장소에 포함된 예제 파일을 그대로 사용하세요.

## 같은 경로의 즉시 재시도 방지

예를 들어 판단 모델이 HTTP 429와 `Retry-After: 60`을 돌려주면 같은 키로 같은 판단 경로를 쓰는 대체 모델도 즉시 호출하지 않습니다. 훅은 대기 시간을 알리고 사용자에게 제어를 돌려줍니다. 사용자가 새로 제출하면 다시 별개로 판단합니다.

- 양의 초 또는 미래의 HTTP 날짜를 읽습니다. 대기 시간은 초 단위로 올림합니다. 헤더가 없거나 올바르지 않거나 이미 만료됐으면 기존 대체 모델 정책을 따릅니다. 기존 비용 한도도 계속 적용됩니다.
- 대기 상태는 해당 클라이언트의 메모리에만 둡니다. 다른 키와 다른 경로에는 적용하지 않습니다. 동시 프로세스나 새 제출 사이의 공용 제한기는 제공하지 않습니다.
- 모의 서버가 60초 대기를 지시한 예제에서 전송 횟수는 2회에서 1회로 줄었습니다. 첫 요청은 보낸 것으로 집계하고, 생략한 대체 모델은 선택적 로컬 기록에 `skipped:retry_after`로 남깁니다. 429 본문, 헤더 원문, 키는 이 기록에 쓰지 않습니다. 실제 과금이나 서버 지연은 측정하지 않았습니다.

## 1. 필요한 도구가 모두 남는지 확인하기

예제 입력 파일은 [inventory.json](examples/review/inventory.json)입니다.

```sh
python -m decision_router.catalog_audit docs/examples/review/inventory.json --k 1
python -m decision_router.catalog_audit docs/examples/review/inventory.json --k 2 --write-catalog reviewed.json
```

두 도구가 모두 있어야 성공하는 예제입니다. 제안 목록에는 둘 다 있어 `complete_after`가 1입니다. 상위 1개에 한정하면 `complete_at_k`는 0, 상위 2개면 1입니다. `ranked`는 사용자가 제출한 검색 결과입니다. 이 명령이 새로 검색하거나 도구를 실행하지 않습니다.

1. `catalog`에는 사용을 검토한 항목만 넣습니다. `service`는 짧은 익명 코드이고 생략하면 `local`입니다. 현재 로더의 128개 제한으로 제외된 개수는 `loader_limit_skips`입니다. 서비스별 `before`에는 현재 로더가 읽은 항목 중 새 점검도 통과한 것만 셉니다.
2. 유효한 `required`를 먼저 확보합니다. 이후 남은 도구가 있는 서비스 중 지금까지 배정된 수가 가장 적은 곳에서 하나씩 채웁니다. 동률이면 서비스 코드와 도구 이름 순입니다. 입력 순서를 바꿔도 제안되는 이름과 순서는 같습니다. `selected_positions`는 `catalog`의 순번이고 `missing_required_before_positions`와 `unavailable_required_positions`는 `required`의 순번입니다. 순번은 모두 1부터입니다.
3. 같은 이름을 여러 번 쓴 항목은 전부 제외합니다. `catalog_lint`가 `flag`이면 의심스러운 표현을 집계하고 `drop`이면 제외합니다. 필수 항목이 빠지거나 128개를 넘거나, 내보낼 내용이 131,072바이트를 넘거나, 남는 도구가 없으면 `exportable`이 거짓이며 종료 코드는 1입니다. 잘못된 입력이나 기존 파일과의 충돌은 종료 코드 2입니다.
4. 필요하면 `--spec search local-openapi.json`을 추가합니다. 해당 서비스 항목마다 `method`와 `path`를 지정합니다. 로컬 명세에 선언된 경로와 HTTP 메서드를 대조하고 성공 응답이 없는 작업을 뺍니다. 202만 있는 작업은 접수 의미로 `accepted_only`에 따로 셉니다. 외부 참조를 따라가거나 작업 권한과 실행 성공을 검증하지 않습니다.

`--write-catalog`는 새 파일에 `catalog` 조각만 만듭니다. 로컬 본문과 예시가 포함될 수 있으니 비공개로 다루세요. 실제 설정에 적용하기 전에 도구 본문, 허용 목록, 고정한 버전과 전체 설정의 UTF-8 크기를 확인하세요. 기존 파일을 이 조각으로 덮으면 별도 설정이 사라질 수 있습니다.

별도 Python 함수 `catalog.conformal_tool_cutoff`의 `forced_fill_count`는 최소 표시 개수 때문에 기준 미달 후보가 포함된 횟수입니다. 예를 들어 점수 0.2, 기준 0.8, 최소 1개이면 `passing_count=0`, `selected_k=1`, `forced_fill_count=1`입니다.

## 2. 건수와 시간으로 검수 배정하기

예제 입력 파일은 [review.json](examples/review/review.json)입니다.

```sh
python -m decision_router.active_eval docs/examples/review/review.json --budget 2 --minute-budget 10 --seed 7
```

건당 예상 9분이므로 1건을 배정하고 1분이 남습니다. 보류한 1건은 `deferred.insufficient_minutes`에 집계합니다. `review_minutes`와 분 단위 예산은 양의 정수입니다. 후보별 우선순위 가중치로 순서를 한 번 뽑고, 남은 시간에 들어가는 후보를 순서대로 선택합니다. 검수 시간이 짧은 항목에 가중치를 더하지 않습니다. 남은 시간에 따라 긴 항목이 빠질 수 있고 최적 배정이나 실제 소요 시간은 보장하지 않습니다.

`--minute-budget`을 생략하면 기존 고정 건수 추출과 `draw_prob`를 사용합니다. 시간으로 제한하면 건수와 선택 확률이 달라지므로 `eligible_for_lure`가 거짓이며 `draw_prob`를 제공하지 않습니다. 이 일정에서 얻은 결과를 LURE 추정이나 다음 예제에 사용하지 마세요.

## 3. 고정 표본으로 전체 오류 수의 상한 구하기

예제 입력 파일은 [audit.json](examples/review/audit.json)입니다.

```sh
python -m decision_router.active_eval docs/examples/review/audit.json --mode audit
```

모집단 100건에서 미리 정한 20건을 단순 무작위로 중복 없이 뽑았고 오류를 발견하지 못했습니다. `upper_error_count_95`는 **12**입니다. 전체에 오류가 12건이면 표본에서 오류가 0건일 확률이 약 5.74%, 13건이면 약 4.43%입니다. 초기하분포에서 관측한 수 이하의 오류가 나올 확률이 5% 이상인 가장 큰 전체 오류 수를 찾습니다. 이 값은 실제로 발견한 오류 수와 구분합니다.

이 계산은 이진 오류, 최대 50,000건의 고정 모집단, 사전에 정한 표본 크기와 한 번의 평가를 전제로 합니다. 사용자에게 표본 설계를 명시하도록 요구하며 직접 추출 과정을 검증하지 않습니다. 중간 결과에 따른 조기 중단, 가중 추출, 시간 제한 검수에는 적용할 수 없습니다. `uniform`이라도 그룹 가중치가 다르면 뽑힐 확률이 다를 수 있습니다.

## 4. 같은 단계 안에서 신뢰도와 정답률의 차이 비교하기

예제 입력 파일은 [holdout.json](examples/review/holdout.json)입니다.

```sh
python -m decision_router.calibration_audit docs/examples/review/holdout.json --min-count 2 --bins 10
```

전체 정답률과 평균 신뢰도는 모두 75%입니다. `accuracy_minus_confidence`는 A에서 +0.25, B에서 −0.25입니다. B의 실제 정답률이 예측보다 25%p 낮습니다. `ece`는 신뢰도를 구간으로 나눠 각 구간의 절대 차이를 표본 수로 가중 평균한 값입니다. 부호와 함께 보세요.

보정에 사용하지 않은 평가 자료와 미리 정한 그룹을 사용합니다. 예제는 계산 설명을 위해 최소 건수를 2로 낮췄습니다. 기본값 20건 미만이면 `insufficient`로 표시하고 해당 그룹의 비율을 생략합니다. 최소 건수는 통계적 보장이나 익명화 수단이 아닙니다. 원문이나 개인정보 없이 짧은 그룹 코드와 숫자만 넣으세요. 도구는 그룹 차이를 보여 주며 운영 임계값을 수정하지 않습니다.
