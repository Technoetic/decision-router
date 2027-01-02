# Decision Router

<a href="https://github.com/Technoetic/decision-router/releases/tag/v0.34.0"><img src="docs/art/release.svg" alt="v0.34.0 릴리스"></a> <a href="docs/installation.md"><img src="docs/art/python.svg" alt="Python 3.10 이상 설치 안내"></a> <a href="https://github.com/Technoetic/decision-router/actions/workflows/test.yml"><img src="docs/art/checks.svg" alt="GitHub Actions 테스트 결과"></a>

[English](README.en.md)

리뷰, 문의, 댓글, 설문 답변, 제목처럼 **짧은 글이 많은 파일에 라벨을 한꺼번에 붙이는** 플러그인입니다. Claude Code, Codex, Antigravity CLI(`agy`)에서 평소 말로 부탁하면 됩니다. 글은 값싼 판단 모델이 여러 건씩 나란히 읽고, 모델이 확신하지 못한 행은 표시해 둡니다.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/art/label-many-dark.svg">
  <img src="docs/art/label-many.svg" width="640" alt="뉴스 제목 1,000건을 7개 섹션으로: 41초, 8.1원. 확신한 599건 가운데 563건이 맞고 36건이 틀렸다. 사람이 볼 401건은 255건이 맞고 146건이 틀렸다. 영화평 1,000건을 긍정·부정으로: 35초, 3.5원. 확신한 814건 가운데 785건이 맞고 29건이 틀렸다. 사람이 볼 186건은 125건이 맞고 61건이 틀렸다.">
</picture>

> [!IMPORTANT]
> 라벨을 붙일 글은 외부 서비스인 [BizRouter](https://bizrouter.ai)로 나갑니다. `--send`를 붙이기 전에는 아무것도 보내지 않습니다. 요금은 본인의 BizRouter 계정에서 나갑니다. 뉴스 제목 1,000건에 8.1원, 영화평 1,000건에 3.5원이 들었습니다(2027-01-02).

## 처음 쓰기

1. 쓰는 프로그램에 설치합니다.

| 프로그램 | 명령 |
|---|---|
| Claude Code | `claude plugin marketplace add Technoetic/decision-router`<br>`claude plugin install decision-router@decision-router` |
| Codex | `codex plugin marketplace add Technoetic/decision-router`<br>`codex plugin add decision-router@decision-router` |
| Antigravity CLI | `agy plugin install https://github.com/Technoetic/decision-router/tree/v0.34.0/plugins/decision-router` |

2. BizRouter에서 키를 만들어 환경 변수 `BIZROUTER_API_KEY`에 넣고 프로그램을 다시 시작합니다. 키를 만드는 메뉴와 운영체제별 방법은 [설치 안내](docs/installation.md)에 있습니다. Python 3.10 이상이 필요하고, 따로 설치할 패키지는 없습니다.

3. 파일이 있는 폴더에서 이렇게 부탁합니다.

> 이 폴더의 `messages.csv`에 고객 문의가 있어. label-many로 배송, 반품·교환, 칭찬, 기타로 나눠 줘. 글은 BizRouter에 보내도 돼.

AI가 질문과 라벨 설명을 쓰고, 20건을 먼저 시험한 뒤 나머지를 돌립니다. 결과 파일에는 원래 있던 열 뒤에 `label`, `sure`, `probability`, `second_label`, `status` 열이 붙습니다.

```text
id,text,label,sure,probability,second_label,status
1,주문한 지 2주가 지났는데 아직 안 왔어요,배송,yes,0.998,기타,ok
2,색이 사진과 달라서 반품하고 싶어요,반품·교환,yes,0.998,기타,ok
3,너무 예뻐요. 잘 쓸게요,칭찬,yes,0.996,기타,ok
4,제 번호는 010-1234-5678입니다. 전화 주세요,,no,,,held: personal data: phone
5,비밀번호는 Abc123!입니다. 로그인이 안 돼요,,no,,,"held: password, key or personal number"
6,상자가 찌그러져 왔지만 그냥 쓸게요,기타,no,0.882,배송,ok
7,매장에서도 살 수 있나요?,기타,yes,0.997,반품·교환,ok
```

지어낸 문의 7건으로 실제로 돌린 결과이고, 세 번 모두 같았습니다. 두 파일은 [examples/label-many](examples/label-many)에 있습니다. 4번은 전화번호, 5번은 비밀번호가 들어 있어 보내지 않았습니다. 6번은 모델이 확신하지 못해 `sure`가 `no`입니다. 프로그램이 찍는 글은 영어이고, AI가 한국어로 옮겨 알려 줍니다.

## 얼마나 맞나

도구를 고칠 때 보지 않은 글로 쟀습니다. 2027-01-02에 기본 모델(`perplexity/pplx-decider-v1.3`)로 한 번씩 물었습니다([고른 까닭](docs/label-many.md#모델-고르기)). 시간은 묻기 시작해서 마지막 답을 받을 때까지입니다.

| 글 | 맞은 수 | 확신한 행 | 확신한 행 가운데 맞은 수 | 시간 | 요금 |
|---|---:|---:|---:|---:|---:|
| 뉴스 제목을 7개 섹션으로 | 818 / 1,000 | 599 | 563 (94.0%) | 41초 | 8.1원 |
| 영화평을 긍정·부정으로 | 910 / 1,000 | 814 | 785 (96.4%) | 35초 | 3.5원 |
| 영어로 쓴 은행 문의를 10개 주제로 | 392 / 400 | 380 | 379 (99.7%) | 21초 | 3.4원 |
| 지어낸 업무 글 4종(고객 문의, 오류 신고, 안전 보고, 설문 답변) | 399 / 400 | 394 | 394 (100.0%) | 17초 | 4.4원 |

- 뉴스 제목은 [KLUE-YNAT](https://github.com/KLUE-benchmark/KLUE)에서 뽑았고 정답은 사람 셋 가운데 둘 이상이 고른 섹션입니다. 셋의 답이 모두 같았던 592건만 세면 538건(90.9%)이 맞습니다. 영화평은 [NSMC](https://github.com/e9t/nsmc)에서 뽑았고 정답은 글쓴이가 준 별점으로 정한 것입니다.
- 은행 문의는 [Banking77](https://github.com/PolyAI-LDN/task-specific-datasets)의 77개 주제에서 무작위로 고른 10개의 시험용 글 전부입니다.
- 지어낸 업무 글은 도구를 보지 못한 AI가 라벨마다 뚜렷하게 쓰고 다른 AI가 라벨을 다시 확인한 것입니다. 실제 업무 글은 이보다 모호해서 덜 맞을 수 있습니다.
- 질문과 라벨 설명은 미리 써 두었습니다([eval/label-many](eval/label-many)). 라벨 설명이 모호하면 덜 맞습니다.

같은 제목 1,000건을 Claude Code에 그대로 맡긴 경우와 견주었습니다. 명령을 PowerShell로만 돌리게 하고 두 번씩 잰 값입니다.

| 맡긴 방법 | 맞은 수 | 걸린 시간 | Claude 요금 | BizRouter 요금 |
|---|---:|---:|---:|---:|
| Haiku 혼자 | 796 · 807 | 170 · 230초 | $0.051 · $0.117 | 없음 |
| Haiku와 이 플러그인 | 846 · 833 | 74 · 85초 | $0.006 · $0.007 | 12.2 · 8.5원 |
| Opus 혼자 | 824 · 830 | 46 · 70초 | $0.578 · $0.704 | 없음 |
| Opus와 이 플러그인 | 834 · 839 | 78 · 77초 | $0.169 · $0.171 | 10.1 · 10.0원 |

- Haiku는 플러그인을 쓰면 시간이 절반 아래로 줄고 더 많이 맞았습니다.
- **Opus는 혼자 읽는 쪽이 더 빨랐습니다.** 플러그인을 쓰면 요금이 3분의 1 아래로 줄고, 어느 행을 다시 볼지 표시가 남습니다.
- 명령이 Git Bash를 거치는 설정이면, 시험한 PC에서는 Haiku는 플러그인 쪽이 더 오래 걸렸습니다(혼자 278·473초, 플러그인 336·521초). Git Bash를 켜는 데만 8~20초가 걸리는 PC입니다.
- 영화평 1,000건은 Claude에 그대로 맡긴 쪽이 더 맞았습니다(Opus 937건, Haiku 912건, 이 도구 910건).
- 값싼 대화 모델(GPT-5.4 nano)에 50건씩 묶어 묻는 방법은 500건을 4초에 끝내 더 빨랐습니다. 대신 덜 맞았고(제목 500건에서 357건, 이 도구는 406건. 영화평 500건에서 448건, 이 도구는 463건) 요금은 두 배 넘게 들었습니다. [조건](docs/measurements.md#값싼-대화-모델에-묶어-묻는-방법과-견주기)
- 플러그인 쪽은 Claude가 질문과 라벨 설명을 직접 써서 앞 표의 818건과 다릅니다. Claude 요금은 API로 쓸 때의 금액입니다. [모든 값과 조건](docs/measurements.md#claude에-그대로-맡긴-경우와-견주기)

**내 자료에서 얼마나 맞는지는 직접 재는 편이 확실합니다.** 정답을 아는 행이 몇십 건 있으면 그 열 이름을 알려 주세요. `--known 열이름`을 붙이면 정답과 일치한 비율과, 정답과 다른 행을 보여 줍니다.

## 확신이 없는 행

모델이 고른 라벨의 확률이 0.9 이상이면 `sure`가 `yes`입니다. `no`인 행은 사람이 볼 차례입니다. AI가 그 행을 스스로 다시 읽지는 않게 했습니다. 연습용 제목 400건에서 확신이 없던 134건은 이 도구가 86건을 맞혔고, 같은 행을 Claude Opus는 81건, Haiku는 79건 맞혀 나아지지 않았기 때문입니다.

- “확신 없는 행을 보여 줘”라고 하면 확률이 낮은 순서로 보여 줍니다.
- “17번은 배송이야”라고 하면 결과 파일에 반영합니다. Excel에서 `label`을 직접 고쳤다면 “내가 고친 라벨을 반영해 줘”라고 하세요.
- 기준은 `--sure 0.8`처럼 바꿀 수 있습니다. 이미 받은 답을 쓰므로 다시 묻지 않습니다.

## 나가는 글과 남는 글

| 나가는 것 | 나가지 않는 것 |
|---|---|
| 라벨을 붙일 글, 질문, 라벨 이름과 설명 | 파일의 다른 열, 행 번호, 파일 이름, 대화 내용 |
| 받는 곳: `api.bizrouter.ai` 하나. BizRouter 키는 로그인에만 씁니다 | 비밀번호, 키, 카드번호, 주민등록번호가 보이는 행 |
| | 전화번호, 메일 주소, 상세 주소, 계좌·여권·면허 번호, 개인 링크가 보이는 행(`--mask`를 붙이면 그 부분만 가려서 보냄) |

- 이 검사는 흔한 꼴만 찾습니다. 이름은 찾지 못하고 놓치는 것도 있습니다. **밖으로 나가면 안 되는 파일에는 쓰지 마세요.**
- BizRouter는 이 요청의 원문과 결과를 일반 로그에 저장하지 않는다고 [안내합니다](https://bizrouter.ai/docs/decisions). 이 플러그인이 확인한 것은 아닙니다.
- 기본 모델은 2027-01-02에 위 안내의 모델 목록에 없었지만 답은 받았습니다. 처음부터 다섯 번 잇달아 답이 없으면(답한 적이 있으면 서른 번) 나머지를 `bizrouter/wiz`에 묻고, 어느 모델이 몇 건을 답했는지 끝에 알립니다.
- 답은 결과 파일 옆의 `….answers.jsonl`에 남습니다. 글은 적지 않습니다. 멈춘 작업을 같은 명령으로 이어서 하고, 받은 답에는 다시 돈을 내지 않습니다.

## 명령으로 직접 쓰기

AI 없이도 쓸 수 있습니다. 파일은 `plugins/decision-router/skills/label-many/scripts/label.py`입니다.

```sh
python label.py check  messages.csv --job job.json                          # 건수, 보내지 않을 행, 어림 요금. 보내지 않음
python label.py run    messages.csv --job job.json --out labels.csv --send  # 묻기. 멈추면 같은 명령으로 이어서
python label.py unsure labels.csv                                           # 확신이 낮은 행 보기
python label.py fix    labels.csv 17=배송 52=기타                           # 사람이 정한 라벨 넣기
```

`job.json`은 질문 하나와 라벨마다 한 문장입니다.

```json
{
  "question": "What does this message from a shop customer ask for?",
  "labels": {
    "배송": "Where the parcel is, late or missing delivery",
    "반품·교환": "Sending an item back, or changing it for another size or colour",
    "칭찬": "Praise without a request",
    "기타": "Anything else"
  }
}
```

파일 형식, 모든 옵션, 멈춤과 재시도는 [label-many 안내](docs/label-many.md)에 있습니다.

## 자동 훅은 따로 설치합니다

v0.33.0까지는 입력할 때마다 도는 훅이 이 플러그인의 기본 기능이었습니다. 기본 설정에서는 모델이 요청을 보지 못해 조언이 대부분 틀렸고, 시험한 Windows PC에서는 입력마다 12초 넘게 기다렸습니다. 그래서 v0.34.0부터 훅은 `decision-router-hook`이라는 별도 플러그인입니다.

- `<route-input>…</route-input>`으로 표시한 글만, 설정에서 허락했을 때 모델에 묻습니다. 표시가 없으면 아무것도 보내지 않고 아무 말도 하지 않습니다.
- 설치: `claude plugin install decision-router-hook@decision-router`. Codex와 Antigravity CLI, 설정, 알림, 끄는 법은 [훅 안내](docs/hook.md)에 있습니다.
- v0.33.0에서 올리면 훅이 빠집니다. 계속 쓰려면 [올리는 순서](docs/installation.md#v0330-이하에서-올리기)대로 올린 뒤 위 명령으로 설치하세요. Antigravity CLI는 먼저 `agy plugin uninstall decision-router`로 옛 판을 지웁니다.

## 지우기

`claude plugin uninstall decision-router@decision-router`, `codex plugin remove decision-router@decision-router`, `agy plugin uninstall decision-router`. 작업한 폴더에 `job.json`과 결과 파일, 그 옆의 답 파일이 남고, 다른 곳에는 아무것도 남기지 않습니다. 훅이 남기는 폴더는 [훅 안내](docs/hook.md)를 보세요.

## 한계

- 글마다 라벨 하나를 고릅니다. 여러 라벨, 점수, 요약, 이유 설명은 하지 않습니다.
- 글 하나는 4,000자까지, 라벨은 2~40개입니다.
- 글이 수십 건이면 AI에게 바로 맡기는 편이 간단합니다.
- 잰 글은 한국어 약 2,300건과 영어 약 490건입니다. 다른 언어로는 재지 않았습니다.
- 시간은 Windows PC 한 대에서 잰 값입니다. 모델과 요금은 서비스 사정에 따라 바뀝니다.

## 더 보기

[설치](docs/installation.md) · [label-many](docs/label-many.md) · [훅](docs/hook.md) · [잰 값과 조건](docs/measurements.md) · [평가 방법](docs/evaluation.md) · [v0.34.0 릴리스 노트](docs/releases/v0.34.0.md) · [바뀐 기록](CHANGELOG.md) · [보안 약점 알리기](SECURITY.md) · [참고한 연구](docs/references.md)

MIT 라이선스. [LICENSE](LICENSE) · [THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES.md)
