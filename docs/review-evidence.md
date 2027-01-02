# 복합 도구·미검수 평가·추출 증거 (v0.33.0)

이 저장소를 내려받은 폴더에서 실행합니다. 플러그인만 설치한 상태에서는 쓸 수 없습니다. 세 기능 모두 Python 3.10 이상 표준 라이브러리에서 오프라인으로 실행됩니다. BizRouter 키, 외부 검색기, 실제 도구 실행, 새로운 설치 설정은 필요하지 않습니다. 기존 [검수 예산과 도구 목록 점검](review-checks.md)의 명령이나 기본 훅은 바꾸지 않습니다.

## 1. 복합 과제 보존 모드

```sh
python -B -m decision_router.catalog_audit docs/examples/review/inventory.json --preserve-task-coverage --k 2
python -B -m decision_router.catalog_audit docs/examples/review/inventory.json --preserve-task-coverage --write-catalog reviewed-tasks.json
```

- 먼저 현재 로더가 읽은 도구(설정된 lint 제외 후)로 완수할 수 있었던 **모든** 과제의 `needs` 합집합과 명시적 `required`를 예약합니다. 유효한 후보만 사용합니다. 예를 들어 중복 이름이나 명세 필터로 이전에 있던 필수 도구가 제외되면 보호 모드는 대체 이름을 추측하지 않고 차단합니다.
- 예약을 모두 지킬 수 있는 경우 추가 과제 단위로 가능한 도구 묶음을 초기 추가 개수·UTF-8 바이트·이름 순으로 정렬해 채우고, 남는 자리를 서비스별 균형 방식으로 채웁니다. 도구 128개와 실제 내보낼 JSON 131,072바이트 한도를 함께 적용합니다.
- `coverage_guard.no_regression`, `lost_baseline_task_positions`, `new_complete_tasks`를 봅니다. 명시한 필수 도구 또는 기존 완수 과제를 유지할 수 없으면 `exportable=false`와 `blocked` 원인을 반환하고 새 파일을 만들지 않습니다. 기존 파일 충돌은 오류로 처리합니다.
- 같은 실질적 로더 기준에서는 결정적입니다. 원래 카탈로그가 128개를 넘는 경우 입력 순서로 인해 기준 자체가 바뀔 수 있습니다. 전역 최적화, 미선언 과제 보존, 실행 성공, 전체 설정 파일 크기를 보장하지 않습니다.

합성 검사: 130개 도구 중 두 개를 함께 요구하는 과제의 기존 제안 완수율 1→0, 보호 모드 1→1. 정확히 131,072바이트는 허용하고 131,073바이트의 필수 묶음은 거부합니다. 이는 고정 실험이지 실제 업무 성능 측정이 아닙니다.

## 2. 미검수 항목이 있는 두 검색 순위 평가

```sh
python -B -m decision_router.judgment_audit docs/examples/review/judgment.json --k 2
```

입력은 익명 과제별 `inventory`, `scope`, `judgments`, `baseline`, `candidate`입니다. `scope=closed`는 전체 도구 목록이라는 제출자의 선언이며 `open`은 외부에 필요한 도구가 더 있을 수 있다는 뜻입니다. 두 순위는 같은 과제에서 같은 도구 판단을 공유합니다. `necessary`는 반드시 필요한 도구, `relevant`는 관련 있지만 필수는 아닌 도구, `irrelevant`는 불필요 항목, `unjudged`는 미검수입니다. 목록 내 누락된 판단도 미검수이고 상충·중복 판단과 목록 밖 후보는 오류입니다.

각 순위의 판단 완료율과 필요한 도구 충족 여부, 가능한 완수율 및 relevance precision@k의 하한·상한을 출력합니다. 미검수 항목이 양쪽에 동일하게 있을 때 별개의 상충 레이블로 가정하지 않고 같은 미지값으로 계산합니다. 누락된 반환 슬롯은 미검수 레이블이 아닙니다. 필수 도구가 하나도 알려져 있지 않은 과제를 별도로 집계합니다.

예시 `k=2`에서는 알려진 필수 도구 충족률이 1/2→2/2이지만, 미검수·열린 목록을 고려한 두 순위의 완수율 차이는 0~+50%p입니다. 따라서 이 쌍의 우위는 미확정입니다. 같은 예시의 `--k 3`에서는 닫힌 과제에서 미검수 도구까지 모두 반환하고 열린 과제의 공통 미확인 상태가 양쪽에서 상쇄되므로, 두 순위의 가능한 완수율 차이가 +50%p로 고정됩니다. 이는 제출한 유한 과제와 판단의 가능한 범위이지 통계적 신뢰구간이나 실제 실행 성공률이 아닙니다.

## 3. 표본 계획 재현 및 중간 검토

예시는 6개 익명 사례에서 4개를 추출하고 2·4개 시점에 검토하는 **합성** 설계입니다. 예시의 미리 보관된 식별자는 `d45801b758b17803aebe98d66886769549008db0028dc0cc947d03265e81ac94`입니다.

```sh
python -B -m decision_router.review_evidence plan docs/examples/review/sequential-spec.json
python -B -m decision_router.review_evidence verify docs/examples/review/sequential-spec.json --plan docs/examples/review/sequential-plan.json --labels docs/examples/review/sequential-labels.json --expected-plan-sha256 d45801b758b17803aebe98d66886769549008db0028dc0cc947d03265e81ac94
```

실제 사용 시 레이블을 모으기 전에 원래 모집단과 설계 JSON을 확정하고 `plan` 출력은 개인 파일로 저장하세요. 그 출력의 `plan_sha256`을 별도로 보관합니다. 검토 결과는 `avdr.review-labels/1`의 `rows`(ID, loss)와 해당 계획의 해시로 제출합니다. 계획과 데이터를 임의로 다시 만든 뒤 새 해시로 바꾸는 행위는 확인할 수 없습니다. 결과 `replay_verified=true`는 별도로 공급한 기대 해시와 원래 데이터로 추출 기록을 재현했다는 의미입니다. `precommitment_verified`, `randomness_verified`, `label_truth_verified`는 거짓입니다.

- `kind=lure`: 기존 `active_eval`의 고정 건수 가중 비복원 추출을 재현합니다. 전체 추출 계획에 해당하는 레이블만 허용하고, 각 단계의 추출 확률을 다시 계산합니다. 시간 제한 검수·중간 중단은 허용하지 않습니다. LURE의 비편향성은 정확한 추출 확률, 고정 모집단과 손실이란 조건에 의존합니다.
- `kind=uniform`: 전략은 `uniform`, 가중치 없이 예정된 `looks`를 증가하는 순서로 선언합니다. SHA-256 카운터 스트림의 정수 거절 추출은 이상적으로 독립 균등한 비트라는 가정에서 모듈로 편향을 피합니다. 결정적 seed만으로 실제 무작위성을 증명하지 않습니다. 예정 검토 횟수 전체로 5%를 균등하게 배분하고, 각 시점의 초기하분포 상한 중 지금까지의 최솟값을 보고합니다. 고정된 이진 레이블과 단순 무작위 비복원 추출에서만 동시 95% 포함률을 주장할 수 있습니다. 계획 밖 검토, seed 선택·재시도, 레이블 변경, 시간 제한 검수에는 적용할 수 없습니다.
- 예시 출력: `sampled_count=2`, 오류 1건, 전체 오류 수 동시 상한 5, 시점별 alpha=1/40. 이는 예시 레이블의 계산 결과이지 오류 추정이 실무에서 보장된다는 뜻이 아닙니다.

100건 중 오류 20건인 합성 유한 모집단에서 10, 20, 30, 40, 50건을 각각 오래된 단일 95% 상한으로 검사하면 실제 20건을 한 번이라도 잘못 배제할 확률이 9.3053%입니다(정확한 유한 모집단 확률 계산). 계획된 5회 전체를 고려한 보정 결과는 1.6075%로, 5% 이하입니다. 상세 회귀 시험은 저장소의 `tests/test_v0330_review_evidence.py`에 있습니다.

## 검증의 한계

새 모듈은 실제 서비스 호출을 하지 않습니다. 제출한 카탈로그의 권한·실행 성능, 원본 데이터의 완전성, 검수자의 독립성과 판단 진실성, 무작위 seed의 사전 선택, 운영 환경에서의 시간/비용 절감은 이 기능이 증명하지 않습니다. 신규 API 키나 종속 패키지를 설치하지 않습니다.
