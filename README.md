# 게임 모집 디스코드 봇 — GitHub Actions 버전

게임 선택 → 모집 글 작성 → 전용 음성 채널 생성 → 참가·대기·취소 → 시작 알림 → 전원 퇴장 후 자동 정리를 처리합니다. Cloudflare 계정은 사용하지 않습니다.

## 포함된 기능

- 롤·배그·발로란트·로아·기타 게임 선택. 기타 게임은 이름 직접 입력.
- 특이사항, 정원, 게임 시작 날짜·시각 입력. 입력 시각은 **한국 시간(Asia/Seoul), 24시간제**입니다.
- 파티 글은 바로 게시하고, 전용 음성방은 **게임 시작 30분 전**에 만듭니다. 시작까지 30분 이내이면 바로 만듭니다. 모집자는 첫 참가자로 자동 등록됩니다.
- 음성방은 처음 생성할 때부터 특이사항에 적은 이름을 사용합니다. 공백을 정리한 앞 100자이며, 비워 두면 게임 이름을 사용합니다. 임시 생성 이름이나 내부 식별자로 만들었다가 바꾸지 않습니다.
- 약속의 정확한 날짜·시각은 계속 표시하고, 상대 시간은 시작 전까지만 표시합니다. 시작 후에는 백그라운드 작업이 기존 카드도 갱신해 '몇 분 전'을 제거합니다.
- 살구색의 귀여운 파티 카드와 파티 합류·기다릴게요·아지트로 버튼을 사용합니다.
- 참가 / 대기 / 취소 / 작성자 수정 / 작성자·서버 관리자 삭제 / 음성 채널 이동 버튼. `서버 관리` 또는 `관리자` 권한이 있는 사람은 다른 작성자의 파티도 닫을 수 있고, 확인 시점에 권한을 다시 검사합니다.
- 정원 초과 시 대기 등록, 빈자리 발생 시 먼저 대기한 사람부터 승격.
- 이미 참가한 사람이 다시 누르면 '이미 참가하셨습니다.'라고 안내하며 명단 저장·음성 이동을 반복하지 않습니다. 대기 중복도 안내합니다.
- 저장 후 게임 선택창은 닫고 완료 안내는 5초 뒤 삭제합니다. 미제출 선택창은 2분 후 정리합니다.
- **시작 30분 전과 시작 시각, 총 두 번** 봇이 정식 참가자와 모집자에게 DM 발송.
- 음성방이 정리되거나 모집이 종료되면 해당 모집에 관해 봇이 보낸 알림 DM도 삭제합니다. 실패한 삭제는 기록을 남겨 재시도합니다.
- 누군가 사용한 음성방이 비면 약 10~15초 뒤 음성방과 해당 모집 글 삭제. 고정 안내 메시지는 유지합니다.
- Actions 실행 전환 후에도 기존 모집 글 버튼·명단·예약 알림·전용 방을 복구합니다.
- 별도 `recruit-state` 브랜치에 **암호화한 DB만** 저장합니다. 공개 저장소에 명단·시간·알림 기록을 평문으로 올리지 않습니다.

## 먼저 알아둘 실행 조건

기존 `apex-news-bot`은 10분마다 짧게 실행해 뉴스를 확인하고 종료합니다. 이 봇은 버튼과 음성 입퇴장을 받아야 하므로 Gateway에 연결된 상태로 실행합니다.

한 번의 봇 세션은 최대 **330분(5시간 30분)**입니다. 정상 종료와 마지막 암호화 상태 저장이 모두 성공하면, 대기 중인 다음 실행이 있는지 확인하고 없을 때 `workflow_dispatch`로 다음 세션을 직접 요청합니다. 저장소에 기본 제공되는 `GITHUB_TOKEN`과 `actions: write` 권한을 사용하므로 별도 토큰은 필요 없습니다. 같은 봇을 동시에 실행하지 않도록 concurrency를 설정했습니다.

**15분 간격의 예약(매시 7·22·37·52분)**도 복구 수단으로 유지합니다. 예약 누락만으로 정상 세션 뒤의 후속 실행이 사라지지 않도록 직접 연결하며, 로그인·상태 저장 실패나 취소에는 직접 연결을 진행하지 않습니다. API의 일시 오류는 최대 네 번 재시도하고, 권한 오류는 작업 실패로 표시합니다.

**GitHub Actions는 무중단 24시간 봇 호스팅을 보장하지 않습니다.** 다음 실행 시작·설치·로그인과 예약 지연 사이에는 오프라인 구간이 생길 수 있습니다. 그동안 버튼이 응답하지 않거나 DM이 늦을 수 있습니다. 공개 저장소의 예약 실행은 저장소 활동이 60일간 없으면 자동 중단될 수 있습니다.

**0원 조건:** GitHub가 무료로 제공하는 표준 public repository 러너 범위에서 사용하고 유료 러너·유료 사용량을 활성화하지 마세요. Private 저장소의 기본 제공 실행량만으로는 하루 종일 장기 실행을 감당할 수 없습니다. 공개 저장소에도 GitHub의 Actions 이용 조건과 과도한 사용 제한이 적용됩니다. 장기 운영 봇 서버로의 사용은 개발·테스트·배포라는 Actions의 공식 용도와 맞지 않으며, 실행이 제한될 수 있습니다. 이 프로젝트가 무료 영구 가용성이나 이용 약관 적합성을 보장하지는 않습니다.

공식 문서:

- [Actions 실행 제한](https://docs.github.com/en/actions/reference/limits)
- [예약 실행 지연·비활성화](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)
- [동시 실행과 대기 규칙](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)
- [기본 토큰의 workflow_dispatch 실행 허용](https://docs.github.com/en/actions/concepts/security/github_token)
- [Actions 이용 조건](https://docs.github.com/en/site-policy/github-terms/github-terms-for-additional-products-and-features#actions)

## 1. 새 GitHub 저장소 만들기

기존 뉴스 봇과 **별도의 저장소**를 만드세요. 예: `game-recruitment-bot`.

이 폴더의 내용을 저장소의 최상위에 올립니다. 숨김 폴더인 `.github`도 포함해야 합니다. 저장소 최상위에 `run_bot.py`, `requirements.txt`, `.github/workflows/run-bot.yml`이 있어야 합니다. 상위 폴더가 한 겹 더 들어가지 않게 주의하세요.

ZIP을 웹으로 업로드하면 ZIP 하나만 저장되므로 압축을 푼 파일과 폴더를 올리세요. GitHub Desktop으로 새 저장소 폴더에 복사한 뒤 Commit/Publish해도 됩니다. 기본 브랜치 이름은 `main`을 권장합니다.

**실제 `.env`, 봇 토큰, 암호화 키, `recruitment.sqlite3`는 올리지 마세요.** `.env.example`은 값이 없는 예제라 올려도 됩니다.

## 2. Discord 앱 만들고 봇 초대하기

1. [Discord Developer Portal](https://discord.com/developers/applications)에서 New Application으로 앱을 만듭니다.
2. Bot 메뉴에서 봇 토큰을 발급하고 따로 보관합니다. 채팅에 토큰을 붙여 넣지 마세요.
3. 이 봇은 Message Content Intent, Server Members Intent가 필요 없습니다. 기본값으로 꺼 두세요.
4. Installation 또는 OAuth2 URL Generator에서 **서버 설치(Guild Install)**, `bot`과 `applications.commands`를 선택합니다.
5. 필요한 권한만 선택하고 초대 링크로 사용할 서버에 설치합니다.

필요한 권한:

- View Channels — 채널 보기
- Send Messages — 메시지 보내기
- Embed Links — 링크 임베드
- Read Message History — 메시지 기록 보기
- Manage Channels — 전용 음성 채널 생성·삭제
- Connect — 음성 채널 연결 권한
- Move Members — 이미 음성 접속 중인 참가자 이동

Administrator는 필요하지 않습니다. 카테고리 권한 덮어쓰기가 봇의 위 권한을 막고 있으면 그 카테고리에서 봇 권한을 허용하세요.

음성방 생성 의도와 반환된 채널 ID는 상태에 저장합니다. 정상 종료 중에는 진행 중인 생성과 ID 저장을 기다립니다. 새 방의 이름이 같다는 이유로 일반 음성방을 재사용하거나 삭제하지 않습니다. 생성 요청의 결과 ID를 받지 못한 예외 상황에서는 봇이 남긴 고유 감사 로그 사유와 채널 ID가 일치해야 복구합니다. 이 경우에만 `감사 로그 보기` 권한이 필요할 수 있으며, 증거가 없으면 중복 생성·추측 삭제를 멈추고 대기 기록을 보존합니다. 기존 버전의 임시 이름으로 남은 방 복구도 유지합니다. 강제 종료·API 내부 재시도로 결과가 불확실한 경우에는 복구에 한계가 있습니다.

**Interactions Endpoint URL은 비워 둡니다.** 이 버전은 외부 HTTP 서버 없이 Discord Gateway로 버튼·명령·모달을 받습니다.

## 3. 서버 ID 확인하기

Discord 설정 → 고급 → 개발자 모드를 켭니다. 서버 아이콘을 우클릭 → 서버 ID 복사. 채널 ID가 아니라 서버 ID입니다.

## 4. 암호화 키 만들기

PC에 Python 3.12 이상을 설치하고 프로젝트 폴더에서 실행합니다.

```powershell
python -m pip install -r requirements.txt
python generate_key.py
```

출력된 긴 키를 다음 단계의 `STATE_ENCRYPTION_KEY`에 저장합니다. **최초 생성한 키를 계속 사용하세요.** 키를 잃거나 바꾸면 기존 상태를 복구할 수 없으며 봇은 기록을 초기화하지 않고 멈춥니다. 키를 공개 Actions 로그에서 생성하지 마세요.

## 5. GitHub Secrets 세 개 등록하기

저장소 → Settings → Secrets and variables → Actions → Secrets → New repository secret:

| 이름 | 값 |
| --- | --- |
| `DISCORD_BOT_TOKEN` | Developer Portal에서 발급한 봇 토큰 |
| `DISCORD_GUILD_ID` | 사용할 서버의 숫자 ID |
| `STATE_ENCRYPTION_KEY` | `python generate_key.py`로 만든 키 |

같은 봇 토큰을 다른 저장소나 PC에서 동시에 실행하지 마세요. 이 저장소의 concurrency는 다른 저장소·PC까지 막아 주지는 않습니다.

## 6. Actions 쓰기 권한 설정하기

저장소 → Settings → Actions → General → Workflow permissions에서 **Read and write permissions**를 선택하고 저장합니다. 조직 정책으로 막혀 있다면 조직 관리자의 설정 변경이 필요할 수 있습니다.

첫 실행 후 `recruit-state` 브랜치가 자동으로 생깁니다. 이 브랜치에는 암호화된 SQLite 파일 하나만 들어갑니다. 이 브랜치를 `main`에 병합하거나 코드로 덮어쓰지 마세요. 이 브랜치를 보호 규칙으로 잠가 두면 봇의 상태 저장이 실패할 수 있습니다.

## 7. 처음 실행하기

1. 저장소 Actions 탭 → **Game Recruitment Bot** → Run workflow.
2. 처음에는 `sync_commands`를 체크한 기본값으로 실행합니다. 최초 등록은 DB의 버전 기록이 없어도 자동 시도합니다.
3. 실행 기록에서 `음성 상태 동기화 완료`가 표시되고 Discord에서 봇이 온라인인지 확인합니다.
4. Discord 서버에 모집 글용 텍스트 채널과 임시 음성방용 카테고리를 준비합니다.
5. 서버 관리 권한이 있는 계정으로 `/모집설정 채널:#게임모집 카테고리:게임방`을 실행합니다.
6. 게시된 **새 파티 열기** 버튼으로 테스트 모집을 만듭니다.

명령이 보이지 않으면 앱의 서버 설치·`applications.commands` scope·대상 서버 ID·Discord 클라이언트 새로고침을 확인하세요. `sync_commands=true`로 수동 실행하면 명령을 다시 등록합니다. 봇이 이미 실행 중이면 새 실행은 대기하므로 기존 실행이 끝난 후 반영됩니다.

## 8. 자동 실행 켜기

수동 실행과 기능 확인이 끝나면 저장소 → Settings → Secrets and variables → Actions → **Variables**에서 다음 Repository variable을 추가합니다.

| 이름 | 값 |
| --- | --- |
| `ENABLE_SCHEDULE` | `true` |

이제 정상 세션의 마지막 단계가 다음 실행을 직접 연결하며, 기본 브랜치의 15분 간격 예약도 실행 후보를 만듭니다. 다음 실행이 `Pending`이고 현재 실행이 진행 중인 것은 정상입니다. 예약 시각은 UTC 기준이지만 한국 시간에서도 매시 7·22·37·52분입니다. 후속 연결 실패 시 Actions의 `Connect the next bounded bot session` 단계에서 오류를 확인할 수 있습니다.

자동 실행에는 `automatic_run=true`가 전달되며, 이 실행도 시작할 때 `ENABLE_SCHEDULE`을 확인합니다. 일반 수동 실행에서는 `automatic_run`을 끄고 `session_minutes=330`을 사용하세요. `session_minutes=2`는 실제 자동 인계 검증용입니다. 이 짧은 실행이 끝나도 자동 후속 세션은 정상값 330분으로 실행됩니다.

자동 실행을 끄려면 `ENABLE_SCHEDULE`을 `false`로 바꾸고, 현재 실행과 대기 실행도 Actions에서 취소하세요. 토큰을 Reset하면 즉시 봇 접근을 차단할 수 있습니다.

## 모집과 알림의 상세 규칙

- 정원에는 모집자가 포함됩니다. 인원을 비우면 제한 없음이며 숫자로는 1~99를 입력합니다.
- 참가자는 정식 참가 명단 또는 대기 명단 중 한 곳에만 들어갑니다. 참가자의 취소로 빈자리가 나면 대기 순서대로 승격합니다.
- 음성방이 열리기 전에는 명단에만 참가합니다. 방이 열린 뒤 합류·아지트로 버튼을 누르면 이미 음성 접속 중인 사람을 이동시킬 수 있습니다. 미접속자는 링크로 직접 들어옵니다.
- 대기자에게는 시작 DM을 보내지 않습니다. 승격 후 아직 지나지 않은 알림부터 대상이 됩니다.
- 시작까지 30분 미만인 모집, 이미 30분 전 알림 시각을 지나 참가한 사람에게는 그 알림을 소급 발송하지 않습니다.
- 시작 시간이 수정되면 아직 발송하지 않은 알림과 아직 만들지 않은 방의 생성 시각을 새 시각에 맞춥니다. 이미 만든 방은 유지합니다. 같은 사람에게 이미 보낸 종류의 알림은 다시 보내지 않습니다.
- DM이 차단된 사람은 발송 실패로 기록합니다. 일시적 연결 오류로 성공 여부가 불명확한 DM은 중복 방지를 위해 무작정 재발송하지 않습니다.
- 이 버전부터 성공적으로 전송한 DM의 채널·메시지 ID를 저장합니다. 방이 정리되거나 모집을 닫으면 전·현 참가자에게 보낸 그 모집의 알림 DM을 정리합니다. 다른 모집 알림과 사용자가 보낸 메시지는 건드리지 않습니다.
- 관리자가 Discord에서 모집 글을 직접 삭제하거나 일괄 삭제한 경우에도 해당 모집을 종료합니다. 접속 중단 중 삭제된 글은 재접속할 때 확인합니다. 삭제 감지에는 일반 메시지 삭제 이벤트만 사용하며 Message Content Intent는 계속 꺼 둡니다.
- DM 삭제가 네트워크·권한 문제로 실패하면 재시작 후에도 재시도합니다. 미완료 삭제 기록은 7일 정리 대상에서 제외합니다. 이 기능을 넣기 전에 보냈거나 전송 직후 장애로 ID를 저장하지 못한 DM은 자동 삭제하지 못할 수 있습니다. DM 대화방 자체는 삭제하지 않습니다.
- 전송 전에 발송 대상을 상태 브랜치에 기록합니다. 기록 직후 실행이 강제로 종료되는 경우 DM이 누락될 수 있습니다. 외부 서비스 특성상 정확히 한 번 전달은 보장하지 않습니다.
- 중단 후 5분 안에 복구된 예정 알림은 늦게 발송될 수 있습니다. 5분 넘게 지난 알림은 만료시킵니다.
- 처음 만든 빈 음성방은 즉시 삭제하지 않습니다. 누군가 입장한 기록이 있어야 전원 퇴장 정리가 작동합니다. 아무도 쓰지 않은 모집은 작성자가 삭제할 때까지 유지됩니다.
- 한 번 사용했다가 전원이 나가면 게임 시작 전이라도 모집을 닫습니다. 예약 알림도 취소됩니다.
- 재연결 직후에는 음성 상태를 확인하고 약 10초를 다시 기다립니다. 봇이 오프라인인 동안 입장과 퇴장이 모두 끝난 일은 확인할 수 없어 자동 정리를 놓칠 수 있습니다. 관리자가 `/모집정리 모집id:...`로 정리할 수 있습니다.
- 작성자 삭제는 확인 버튼을 한 번 더 받습니다. 사람이 남아 있는 음성방을 수동 삭제하면 그 사람들의 연결이 끊어집니다.
- 닫힌 모집의 앱 내부 기록은 시작 시각 기준 7일 후 정리합니다. 이미 커밋한 암호문 이력은 Git에 남습니다. 기존 키를 가진 사람은 과거 상태를 복호화할 수 있으므로 키도 안전하게 보관하세요.

## 로컬 테스트·개발

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest -q
.venv\Scripts\python -m ruff check .
```

`.env.example`을 `.env`로 복사하고 값을 채운 뒤:

```powershell
.venv\Scripts\python run_bot.py --check-config
.venv\Scripts\python run_bot.py
```

로컬 실행은 로컬 SQLite만 사용합니다. Actions와 동시에 같은 봇을 실행하지 마세요. 로컬의 `--check-config`는 값의 형식만 검사하며 실제 토큰 유효성·초대·권한·배포를 검증하지 않습니다.

테스트는 실제 Discord에 메시지를 보내지 않습니다. 시간·정원·대기·삭제·재접속·DM 규칙은 외부 통신 대역과 실제 SQLite로, 암호화 상태 저장은 임시 bare Git 저장소를 만들어 왕복 검증합니다.

## 파일 구성

```text
.github/workflows/run-bot.yml  실행·상태 복구·저장
.github/workflows/tests.yml    자동 테스트
recruitment/domain.py          모집과 시간 규칙
recruitment/store.py           SQLite 상태와 알림 기록
recruitment/service.py         참가·생성·정리·예약 DM
recruitment/ui.py              Discord 카드·버튼·모달
recruitment/adapter.py         Discord API 통신
recruitment/bot.py             Gateway 이벤트와 작업 루프
run_bot.py                    제한 시간 실행·종료
state_sync.py                 암호화 Git 상태 동기화
generate_key.py               PC에서 암호화 키 생성
```

## 상태 복구 오류가 날 때

- 토큰 로그인 실패: Developer Portal에서 토큰 재발급 후 Secret 교체.
- 상태 복호화 실패: 새 키로 초기화하지 말고 **원래 키** 복구. 상태 기록을 지우면 중복 모집·고아 음성방·중복 알림이 생길 수 있습니다.
- `git push` 실패: Actions 쓰기 권한, `recruit-state` 보호 규칙, 다른 실행/PC의 동시 쓰기 확인. 봇이 만든 상태는 강제 push로 덮어쓰지 않습니다.
- 채널 생성 실패: 선택한 카테고리의 봇 권한, 채널 개수 한도 확인. 설정 수정 후 재시도되며 필요하면 `/모집정리` 사용.
- DM 미수신: 서버 멤버의 DM 허용 여부, 정식 참가 여부, 생성·참가 시각, Actions 오프라인 구간 확인.
- 예약 실행 중단: `ENABLE_SCHEDULE=true`, 기본 브랜치의 워크플로, GitHub의 60일 비활성화 여부 확인.

이 소스는 설치 가능한 프로젝트입니다. 실제 토큰을 넣어 Discord 서버와 GitHub에서 실행하는 검증은 별도로 필요합니다.
