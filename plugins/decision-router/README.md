# decision-router

짧은 글 수백 개에 값싼 판단 모델로 분류표를 붙이고, 모델이 확신하지 못한 줄만 돌려주는 플러그인입니다. Claude Code, Codex, Antigravity CLI에서 쓸 수 있습니다. 스킬은 `label-many` 하나입니다.

- 저절로 도는 것이 없습니다. 훅이 들어 있지 않습니다.
- `--send`를 붙이지 않으면 아무것도 보내지 않습니다. 붙이면 지정한 파일의 줄이 [BizRouter](https://bizrouter.ai)로 갑니다.
- Python 3.10 이상과 환경 변수 `BIZROUTER_API_KEY`가 필요합니다. 다른 패키지는 쓰지 않습니다.

쓰는 법은 [label-many 안내](https://github.com/Technoetic/decision-router/blob/main/docs/label-many.md)에, 설치와 삭제는 [설치 안내](https://github.com/Technoetic/decision-router/blob/main/docs/installation.md)에 있습니다. 입력할 때마다 도는 훅은 [decision-router-hook](https://github.com/Technoetic/decision-router/blob/main/docs/hook.md)이라는 다른 플러그인입니다.

**English.** Label hundreds of short texts with cheap decision models through one BizRouter key, and read only the rows that are unsure. One skill, `label-many`; no hook; nothing is sent without `--send`.

[MIT License](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)
