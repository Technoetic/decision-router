# Security

## Supported version

Only the [latest release](https://github.com/Technoetic/decision-router/releases/latest) gets fixes. Update before you report, and check whether the problem is still there.

## Report a problem privately

Open the [Security tab](https://github.com/Technoetic/decision-router/security) of this repository and choose **Report a vulnerability**. Only the maintainer sees the report. Please do not open a public issue for it, and do not put a real key, password or private text in the report. Say which version and program you use, what you did, what happened and what you expected. One person maintains this project, so no answer time is promised.

## What the plugins send

Both plugins send to one service only, BizRouter (`https://api.bizrouter.ai`), and only with your own key from `BIZROUTER_API_KEY`.

| Plugin | Sends | Only when |
|---|---|---|
| `decision-router` (the skill `label-many`) | the texts in one column of the file you name, your question, and your label names and sentences | the tool is run with `--send` |
| `decision-router-hook` (optional) | the text between `<route-input>` and `</route-input>` | you set `"allow_selected_text": true` |
| `decision-router-hook`, as in v0.33.0 | the names of matching word groups such as `calendar or meetings`, never your words | you set `"ask_without_text": true` |

If you register tools or labels for the hook, their names, descriptions and examples can go along with the question.

They never send the rest of your submission, the conversation, other files, or your settings. The key goes only into the sign-in header of the request. Rows and marked text that look like a password, a key or a card or resident number are never sent. Those with a contact, address or personal link, and in `label-many` also a bank account, passport or driving licence number, are held back, or sent with that part replaced if you ask for it (`--mask`, `sanitize_selected_text`). This check knows patterns only and can miss things, and it cannot find names. Do not rely on it for private data. What BizRouter and the model makers do with the text is set by their own terms.

## Out of scope

- Wrong, late or missing answers of a model, and its cost. Report these as a normal issue.
- Problems in BizRouter, the models, Claude Code, Codex or Antigravity CLI. Report these to their makers.
- What Claude Code, Codex or Antigravity CLI sends to its own model.
- Someone who can already change your files, settings or environment variables.
- Changed copies of this repository, and versions before the latest release.

One kind of report is always welcome: private text of a common form that the check lets through.

## 한국어

최신 릴리스만 고칩니다. 보안 문제는 공개 이슈로 쓰지 말고, 이 저장소의 [Security 탭](https://github.com/Technoetic/decision-router/security)에서 **Report a vulnerability**를 눌러 비공개로 알려 주세요. 실제 키나 비밀번호, 개인 정보는 넣지 마세요. 두 플러그인은 BizRouter 한 곳에만 보냅니다. `label-many`는 `--send`를 붙였을 때 지정한 파일의 글 한 열과 질문, 라벨 이름과 설명을, 훅은 설정에서 `"allow_selected_text": true`를 켰을 때 `<route-input>`으로 표시한 글만 보냅니다. `"ask_without_text": true`를 켜면 글 대신 정해 둔 낱말 묶음의 이름을 보내고, 훅에 등록한 도구나 분류의 이름과 설명도 함께 나갈 수 있습니다. 비밀번호나 연락처처럼 보이는 글은 보내지 않지만, 정해 둔 모양만 찾으므로 놓칠 수 있습니다.
