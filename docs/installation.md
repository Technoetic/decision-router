# 설치, 갱신, 제거

이 저장소에는 플러그인이 둘 있습니다. 둘은 따로 설치하고, 하나만 써도 됩니다.

| 플러그인 | 하는 일 | 언제 보내나 |
|---|---|---|
| `decision-router` | 파일에 든 글 여러 개를 정해 준 이름으로 분류합니다([쓰는 법](label-many.md)) | 분류를 시키고 보내기를 허락했을 때, 지정한 파일의 글 |
| `decision-router-hook` | 요청에서 표시한 글을 판단 모델에 묻고 참고 의견을 건넵니다([쓰는 법](hook.md)) | `<route-input>`으로 표시하고 설정에서 허락했을 때, 표시한 글 |

대부분은 `decision-router`만 있으면 됩니다.

[필요한 것](#필요한-것) · [BizRouter 키](#bizrouter-키) · [설치](#설치) · [갱신](#갱신) · [v0.33.0 이하에서 올리기](#v0330-이하에서-올리기) · [제거](#제거) · [예전 이름](#예전-이름)

## 필요한 것

- Claude Code, Codex, Antigravity 가운데 하나. `decision-router-hook`은 Claude Code 2.1.330과 2.1.358에서 시험했습니다. 이보다 오래된 판이면 먼저 올리세요.
- Python 3.10 이상. 따로 받을 Python 패키지는 없습니다.
- BizRouter 키. 모델에 물을 때만 필요합니다.

터미널에서 다음을 실행해 3.10 이상이 나오는지 확인하세요.

```sh
python --version
```

### python3만 있을 때

macOS와 Linux에는 `python` 없이 `python3`만 있는 경우가 많습니다. `decision-router-hook`은 `python`이라는 이름으로 실행되므로, 이 이름이 없으면 훅이 시작되지 않습니다. 다음 가운데 하나를 하세요.

- Ubuntu, Debian: `sudo apt install python-is-python3`
- 그 밖의 경우: 아래처럼 가상 환경을 만들고, **같은 터미널에서** Claude Code, Codex, Antigravity를 시작합니다. 새 터미널을 열 때마다 `source` 줄을 다시 실행해야 합니다.

```sh
python3 -m venv ~/.venvs/decision-router
source ~/.venvs/decision-router/bin/activate
python --version
```

Windows에서 `python`을 실행했을 때 Microsoft Store가 열리면 Python이 설치되지 않은 것입니다. [python.org](https://www.python.org/downloads/)에서 받아 설치하면서 **Add python.exe to PATH**를 켜세요.

## BizRouter 키

판단 모델은 BizRouter라는 유료 서비스를 거쳐 부릅니다. 키 하나로 모든 모델을 씁니다.

### 키 만들기

1. [BizRouter](https://bizrouter.ai)에 가입하고 로그인합니다.
2. **관리/설정 > API Keys**로 갑니다.
3. **Key 만들기**를 누르고 나온 값을 복사합니다.

요금을 내는 방법은 BizRouter의 [시작 안내](https://docs.bizrouter.ai/how-to-start.md)에, 모델별 단가는 [모델 가격표](https://bizrouter.ai/models)에 있습니다. 남은 금액은 **관리/설정 > 크레딧/요금**에서 봅니다.

### 키 넣기

키는 환경 변수 `BIZROUTER_API_KEY`에 넣습니다. 명령에 키를 직접 적으면 터미널 기록에 남습니다. 아래 방법은 키를 물어본 뒤 입력받으므로 기록에 남지 않습니다. 붙여 넣어도 화면에 글자가 보이지 않습니다. **대화창이나 설정 파일, 저장소 안의 파일에는 키를 적지 마세요.**

**Windows(PowerShell)**

```powershell
$k = Read-Host "BizRouter 키" -AsSecureString
[Environment]::SetEnvironmentVariable('BIZROUTER_API_KEY', [Net.NetworkCredential]::new('', $k).Password, 'User')
Remove-Variable k
```

명령 대신 시작 메뉴에서 **계정의 환경 변수 편집**을 열고 `BIZROUTER_API_KEY`를 새로 만들어도 됩니다. 어느 쪽이든 키는 내 Windows 계정의 설정에 암호화하지 않고 저장됩니다.

**macOS, Linux: 이 터미널에서만**

```sh
printf 'BizRouter 키: '; read -rs BIZROUTER_API_KEY; export BIZROUTER_API_KEY; echo
```

같은 터미널에서 Claude Code, Codex, Antigravity를 시작하세요. 터미널을 닫으면 사라집니다.

**macOS, Linux: 계속**

나만 읽을 수 있는 파일에 저장하고, 터미널이 시작될 때 그 파일을 읽게 합니다. 파일에는 키가 그대로 들어 있습니다.

```sh
mkdir -p ~/.config
printf 'BizRouter 키: '; read -rs k; echo
(umask 077; printf "export BIZROUTER_API_KEY='%s'\n" "$k" > ~/.config/bizrouter.env); unset k
```

그다음 `~/.zshrc`(macOS의 기본)나 `~/.bashrc`의 끝에 다음 줄을 넣습니다.

```sh
[ -f ~/.config/bizrouter.env ] && . ~/.config/bizrouter.env
```

### 확인하기

터미널과 프로그램을 모두 닫았다가 다시 열고 실행합니다. 키 값은 나오지 않습니다.

```sh
python -c "import os; print('configured' if os.getenv('BIZROUTER_API_KEY', '').strip() else 'missing')"
```

`configured`가 나오면 됩니다. VS Code 안에서 쓴다면 VS Code도 완전히 끄고 다시 켜야 합니다. 이 명령은 값이 있는지만 보고, 키가 맞는지는 보지 않습니다.

## 설치

설치한 뒤에는 새 세션을 여세요. 먼저 열려 있던 세션에는 나타나지 않습니다.

### Claude Code

```sh
claude plugin marketplace add Technoetic/decision-router
claude plugin install decision-router@decision-router
```

훅도 쓰려면 한 줄을 더 실행합니다.

```sh
claude plugin install decision-router-hook@decision-router
```

`claude plugin list --json`에서 설치한 이름과 판을 확인합니다.

### Codex

```sh
codex plugin marketplace add Technoetic/decision-router
codex plugin add decision-router@decision-router
```

훅도 쓰려면 한 줄을 더 실행합니다.

```sh
codex plugin add decision-router-hook@decision-router
```

`codex plugin list --marketplace decision-router --json`에서 `installed`와 `enabled`가 `true`인지 확인합니다. 훅은 여기서 끝이 아닙니다. 새 세션에서 `/hooks`를 열어 명령을 확인하고 한 번 신뢰해야 실행됩니다.

### Antigravity

```sh
agy plugin install https://github.com/Technoetic/decision-router/tree/v0.34.1/plugins/decision-router
```

훅도 쓰려면 한 줄을 더 실행합니다.

```sh
agy plugin install https://github.com/Technoetic/decision-router
```

두 주소가 다릅니다. 뒤의 짧은 주소로 설치하면 `decision-router-hook`만 들어옵니다. `agy plugin list --json`에서 이름과 판을 확인합니다.

## 갱신

| 프로그램 | 명령 |
|---|---|
| Claude Code | `claude plugin marketplace update decision-router`<br>`claude plugin update decision-router@decision-router`<br>`claude plugin update decision-router-hook@decision-router`(설치했다면) |
| Codex | `codex plugin marketplace upgrade decision-router`<br>`codex plugin add decision-router@decision-router`<br>`codex plugin add decision-router-hook@decision-router`(설치했다면) |
| Antigravity | 설치 명령을 다시 실행합니다. `decision-router`는 주소의 `v0.34.1`을 새 판의 번호로 바꿉니다. |

갱신한 뒤에는 새 세션을 여세요. Codex가 훅을 다시 확인하라고 하면 `/hooks`에서 바뀐 명령을 보고 신뢰합니다. 판마다 바뀐 점은 [변경 기록](../CHANGELOG.md)에 있습니다.

## v0.33.0 이하에서 올리기

**v0.34.0부터 `decision-router`에는 훅이 들어 있지 않습니다.** 지금까지 요청마다 저절로 실행되던 훅은 `decision-router-hook`이라는 다른 플러그인이 됐고, `decision-router`는 글을 분류하는 도구가 됐습니다.

### Claude Code, Codex

위의 [갱신](#갱신) 명령을 실행하면 `decision-router`에서 훅이 빠집니다. 훅을 계속 쓰려면 `decision-router-hook@decision-router`를 [설치](#설치)하세요. 쓰지 않으려면 더 할 일이 없습니다.

### Antigravity

예전 것을 먼저 제거한 뒤 새 주소로 설치합니다.

```sh
agy plugin uninstall decision-router
agy plugin install https://github.com/Technoetic/decision-router/tree/v0.34.1/plugins/decision-router
```

훅도 쓰려면 `agy plugin install https://github.com/Technoetic/decision-router`를 이어서 실행합니다.

### 훅을 계속 쓸 때 달라지는 것

설정 파일은 그대로 읽습니다. 다만 기본 동작이 바뀝니다.

- `<route-input>`으로 표시한 글이 없으면 아무것도 보내지 않습니다. 예전처럼 하려면 `"ask_without_text": true`를 넣습니다. [권하지 않는 이유](hook.md#v0330까지의-기본-동작과-그-결과)도 읽어 보세요.
- 표시한 글이 검사에 걸리면 아무것도 보내지 않습니다. 전에는 글 대신 낱말로 붙인 이름을 보냈습니다.
- 기본 도구 목록이 없어졌습니다. Agentic Vault의 명령 네 개를 쓰던 사람은 `"catalog": "agentic-vault"`를 넣으세요.
- 점수가 0.2보다 낮은 도구는 알리지 않습니다. 전처럼 모두 보려면 `"rerank_min_score": null`을 넣으세요.
- `daily_call_limit`처럼 한도로 보이는 모르는 이름이 있으면 아무것도 보내지 않습니다. `daily_call_cap`으로 바꾸세요.

### 더 오래된 판에서 올릴 때

아래는 해당하는 판보다 낮은 판을 쓰던 경우에만 확인하세요.

| 바뀐 판 | 확인할 것 |
|---|---|
| [v0.25.0](releases/v0.25.0.md) | `daily_call_cap_old`처럼 한도와 비슷한 이름이 있으면 보내지 않습니다. 한도를 빼 두려면 값을 `null`로 합니다. |
| [v0.24.0](releases/v0.24.0.md) | 설정 파일이 있는데 읽을 수 없으면 아무것도 보내지 않습니다. 홈 폴더의 설정 폴더가 링크인 경우도 해당합니다. |
| [v0.15.0](releases/v0.15.0.md) | 플러그인 이름이 바뀌었습니다. [예전 이름](#예전-이름)을 보세요. |
| [v0.10.0](releases/v0.10.0.md) | `labels`와 `catalog`에 보이지 않는 문자가 있으면 쓰지 않습니다. |
| v0.2.0 | `TYPESAFE_API_KEY`는 쓰지 않습니다. `BIZROUTER_API_KEY`를 넣으세요. |

## 제거

| 프로그램 | 명령 |
|---|---|
| Claude Code | `claude plugin uninstall decision-router@decision-router`<br>`claude plugin uninstall decision-router-hook@decision-router` |
| Codex | `codex plugin remove decision-router@decision-router`<br>`codex plugin remove decision-router-hook@decision-router` |
| Antigravity | `agy plugin uninstall decision-router`<br>`agy plugin uninstall decision-router-hook` |

설치한 것만 실행하면 됩니다. 이 저장소를 목록에서도 빼려면 다음을 실행합니다. Claude Code에서는 이 명령이 이 저장소에서 설치한 플러그인도 함께 제거합니다.

```sh
claude plugin marketplace remove decision-router
codex plugin marketplace remove decision-router
```

제거해도 다음은 남습니다.

- 홈 폴더의 `.decision-router` 폴더: 훅의 설정과 기록입니다([들어 있는 것](hook.md#끄기와-제거)). 더 쓰지 않으면 폴더째 지우세요.
- 환경 변수 `BIZROUTER_API_KEY`와, 만들었다면 `~/.config/bizrouter.env`. 키를 더 쓰지 않으면 BizRouter의 **API Keys**에서도 지우세요.
- 프로그램이 받아 둔 저장소의 사본. 각 프로그램이 관리하는 폴더에 남을 수 있습니다.

<a id="v030-agentic-vault-prompt-router에서-업그레이드할-때"></a>

## 예전 이름

이 플러그인은 v0.3.0까지 `agentic-vault-prompt-router`, v0.14.0까지 `agentic-vault-decision-router`였습니다. 예전 이름으로 설치한 것은 갱신되지 않으므로 제거하고 새 이름으로 설치하세요. 아래는 v0.14.0까지의 이름이고, 더 오래된 이름이면 그 이름으로 바꿔 실행합니다.

```sh
claude plugin uninstall agentic-vault-decision-router@agentic-vault-decision-router
claude plugin marketplace remove agentic-vault-decision-router
codex plugin remove agentic-vault-decision-router@agentic-vault-decision-router
codex plugin marketplace remove agentic-vault-decision-router
agy plugin uninstall agentic-vault-decision-router
```

예전 설정과 기록도 읽습니다. 홈 폴더에 `.decision-router`가 없으면 `.agentic-vault-decision-router`, `.agentic-vault-prompt-router` 순서로 찾습니다. 예전 환경 변수 `AVDR_CONFIG`, `AVDR_STATE_DIR`, `AVPR_CONFIG`, `AVPR_STATE_DIR`도 새 이름(`DR_CONFIG`, `DR_STATE_DIR`)이 없을 때 읽습니다. 새 폴더로 옮겼다면 예전 폴더는 지워도 됩니다.
