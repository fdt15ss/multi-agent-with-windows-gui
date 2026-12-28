# magent

터미널에서 의뢰를 받아 Hermes와 OpenClaw가 나눠 처리하고, 검수한 결과를 돌려주는 만능 비서입니다.
처리 순서는 LangGraph로 고정돼 있고, 두 에이전트는 WSL에서 도구를 제한한 API 서버로 실행됩니다.

## 창으로 쓰기

바탕 화면의 `magent` 아이콘을 두 번 누릅니다. 아이콘이 없으면 이 폴더에서 한 번 실행하세요.

```powershell
uv run python scripts/create_shortcut.py
```

- 의뢰를 입력하고 [보내기]나 Ctrl+Enter를 누릅니다. 파일과 폴더는 창에 끌어다 놓거나 버튼으로 고릅니다.
- 파일이나 폴더를 넣으면 자동으로 비공개가 되어 이 컴퓨터에서만 처리합니다.
- 꼭 필요한 정보가 빠져 있으면 처리하기 전에 최대 3개까지 묻습니다. 비워 두거나 건너뛰면 알아서 정하고 무엇을 가정했는지 밝힙니다. 폴더 정리는 묻지 않고 작업 목록으로 확인받습니다.
- 파일 정리는 전체 작업 목록을 보여주고 [실행]을 눌러야만 시작합니다. 끝난 뒤에는 [파일 되돌리기]로 원래대로 돌릴 수 있습니다.
- [에이전트 활동] 탭에서 두 에이전트에게 보낸 지시와 받은 답, Hermes가 검색한 말과 연 페이지를 볼 수 있습니다. 처리하는 동안에도 늘어납니다.
- [중단]을 누르면 에이전트의 지금 답을 받은 뒤 멈춥니다. 나중에 [이어서 하기]로 계속합니다.
- OpenClaw가 응답하지 않으면 10초 뒤 한 번 다시 시도하고, 그래도 안 되면 멈춥니다. 문제를 해결한 뒤 [이어서 하기]나 `magent resume 번호`로 계속합니다.
- 왼쪽 목록에서 의뢰를 고르고 [지우기]나 Delete 키를 누르면 지웁니다. Ctrl이나 Shift를 누르고 고르면 여러 개를 한 번에 지울 수 있습니다. 지금 처리 중인 의뢰만 빼고 언제든 지울 수 있습니다. 결과 파일은 휴지통으로 가고, 정리한 파일은 그대로 있지만 더는 되돌릴 수 없습니다. OpenClaw의 자체 기록은 지워지지 않습니다.
- 터미널에서 한 의뢰도 왼쪽 목록에 함께 나옵니다. 의뢰는 창과 터미널을 합쳐 한 번에 하나씩 처리합니다.

## 터미널로 쓰기

PowerShell에서 이 폴더를 기준으로 실행합니다.

| 명령 | 역할 |
|---|---|
| `uv run magent "로컬 LLM 실행 도구 3개를 비교해줘"` | 웹 조사와 출처 확인 |
| `uv run magent "회의록으로 정리해줘" --file 메모.md` | 첨부 문서 정리. `--file`은 여러 번 쓸 수 있음 |
| `uv run magent "종류별로 정리해줘" --dir D:\다운로드` | 파일 정리. 실행 전에 전체 목록을 보여주고 승인을 받음 |
| `uv run magent "의뢰" --private` | 외부 모델에 보내지 않고 처리 |
| `uv run magent list` | 지난 의뢰 |
| `uv run magent show 번호` | 진행 기록과 에이전트 호출 수 |
| `uv run magent resume 번호` | 중단된 의뢰를 이어서 처리 |
| `uv run magent undo 번호` | 파일 작업 되돌리기 |
| `uv run magent doctor` | 서버 연결, 인증, 도구 제한 점검 |

결과는 `results\번호\result.md`에 저장됩니다.

다른 폴더에서도 `magent "의뢰"`로 쓰려면 이 폴더에서 한 번만 실행하세요. 사용자 명령 폴더에 `magent`가 등록되고, `uv tool uninstall magent`로 지울 수 있습니다.

```powershell
uv tool install --editable .
```

## 개인정보

- `--file`, `--dir`, `--private`를 쓴 의뢰는 로컬 모델(OpenClaw)로만 처리합니다. 웹 조사는 하지 않습니다.
- 그 밖의 의뢰는 로컬 모델이 개인정보가 있는지 먼저 판정하고, 확실하지 않으면 물어봅니다. 판정이 틀릴 수 있으므로 민감한 의뢰에는 `--private`를 붙이세요.
- 처리 전에 묻는 질문은 로컬 모델이 만들고, 답까지 포함해 공개 여부를 판정합니다.
- 의뢰와 첨부 내용, 두 에이전트와 주고받은 글은 이 컴퓨터의 `%USERPROFILE%\.magent`와 `results`, OpenClaw의 자체 기록에 남습니다.
- 의뢰를 처리하는 동안에는 WSL이 저절로 꺼지지 않게 붙잡아 둡니다. 끝나면 놓습니다.
- LangSmith 추적은 환경 변수와 상관없이 꺼집니다.

## 하지 않는 일

파일 삭제와 덮어쓰기, 메시지 전송, 결제, 프로그램 설치, 스크립트 실행은 하지 않습니다. 이런 의뢰에는 방법이나 초안만 제공합니다.

- 첨부는 UTF-8로 저장한 `.txt`와 `.md`만 됩니다.
- 파일 정리는 지정한 폴더 바로 아래의 파일 200개까지입니다. 모델에는 이름, 크기, 수정일만 전달합니다.
- 검수를 통과했어도 틀린 내용이 있을 수 있습니다. 중요한 내용은 직접 확인하세요.

## 설치

Windows, `uv`, WSL의 `multi-agent` 배포판에 설치된 Hermes와 OpenClaw, Ollama의 `qwen4`(37GB, 메모리 64GB 권장)가 필요합니다.

```powershell
uv sync
uv run python scripts/setup_agents.py openclaw
uv run python scripts/setup_agents.py hermes
uv run magent doctor
```

- `openclaw`는 평소 서버(18789)와 별개로 도구를 모두 막은 서버를 19789 포트에 등록합니다.
- `hermes`는 평소 Hermes 설정을 백업한 뒤 API(8642)를 켜고 게이트웨이를 재시작합니다. `magent` 프로필에는 웹 도구만 있습니다.
- API 키는 `%USERPROFILE%\.magent\config.json`에 있습니다. 공유하지 마세요.

### 로컬 모델 바꾸기

평소 OpenClaw와 `magent`용 OpenClaw는 설정이 따로입니다. WSL에서 `--profile magent`를 붙여 바꾸고 서버를 재시작합니다.

```bash
openclaw --profile magent models set ollama/qwen4
systemctl --user restart openclaw-gateway-magent.service
```

`~/.openclaw-magent/openclaw.json`의 모델 목록에 없는 모델이라면 `contextTokens`를 32768로 적어 함께 등록하세요. 등록하지 않으면 긴 첨부가 잘릴 수 있습니다.

### 되돌리기

Hermes를 백업한 설정으로 되돌리고 `magent` 프로필을 지웁니다. 설치한 뒤에 바꾼 Hermes 설정도 함께 되돌아갑니다.

```powershell
uv run python scripts/setup_agents.py rollback-hermes
```

전용 OpenClaw 서버의 등록을 해제합니다. 다시 설치하려면 WSL의 `~/.openclaw-magent` 폴더도 지워야 합니다. 이 폴더에는 지금까지 의뢰한 내용의 기록이 들어 있습니다.

```powershell
wsl -d multi-agent -- bash -lc "openclaw --profile magent gateway uninstall"
```

## 테스트

```powershell
uv run pytest -q
```

실제 에이전트를 쓰는 확인은 따로 실행합니다. Hermes나 OpenClaw를 업데이트한 뒤에는 도구 제한이 여전히 작동하는지 꼭 다시 확인하세요.

```powershell
uv run pytest -q -n 2 tests/live/live_hermes.py tests/live/live_openclaw.py
```
