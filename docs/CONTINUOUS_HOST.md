# Railway 무료 플랜 이전 준비

GitHub Actions에서 예약이 누락될 때 다음 실행이 없어서 멈추는 문제를 피하기 위한 별도 진입점입니다. `run_continuous.py`는 예약 종료 시각 없이 Discord 연결을 유지합니다. 기존 `run_bot.py`와 Actions 설정은 그대로 사용 가능합니다.

## 현재 단계

코드와 컨테이너 준비 단계이며, 계정 연결·Free 플랜 확인·실제 사용량 검증·호스트 전환이 완료되기 전에는 24시간 무료 운영을 확인했다고 볼 수 없습니다. 이 준비 브랜치는 `feat/continuous-host`입니다.

## 무료 조건 확인

- [Railway Free 공식 조건](https://docs.railway.com/pricing/free-plan): 월 구독료 0원, 매월 $5 사용량, 카드 불필요. CPU·메모리·네트워크·볼륨 사용량을 합산합니다. 소진하면 유료 전환 없이 서비스가 멈춥니다.
- Free의 절전은 외부 통신이 없는 경우 적용됩니다. 공식 안내에 정상 WebSocket 통신을 유지하는 봇은 깨어 있을 수 있다고 명시되어 있습니다. 별도의 절전 방지 요청을 만들 필요는 없습니다.
- 가입 시 Trial과 지속되는 Free 플랜을 구분해야 합니다. Trial 종료 후에는 서비스가 멈추므로, Plans에서 Free 선택과 재배포가 필요할 수 있습니다. 실제 전환 전에 플랜 화면을 확인합니다.
- Limited Trial은 외부 네트워크에 제한이 있으므로 GitHub 계정 검증과 실제 Discord 연결 가능 여부도 확인합니다. 제한 때문에 연결이 안 된다고 유료 플랜으로 전환하지 않습니다.
- [재시작 정책](https://docs.railway.com/deployments/restart-policy): Free에서는 **On Failure, 최대 10회**입니다. Always 정책을 선택하지 않습니다. 앱 자체의 Discord 재연결은 계속 사용합니다.
- 사용량 화면에서 실제 평균 RAM·CPU·트래픽과 월말 예상 사용량이 $5 미만인지 확인합니다. 시작 직후의 RAM만으로 한 달 무료 운영을 보장하지 않습니다.

## 1. 비활성 상태로 서비스 준비

1. Railway 계정에 로그인하고 GitHub 저장소 `crazykim67/game-recruitment-bot`을 연결합니다. 저장소 접근은 해당 저장소만 선택합니다.
2. 준비 브랜치 `feat/continuous-host`를 선택합니다. 검토 후 main에 통합하면 그 브랜치를 사용해도 됩니다.
3. 루트의 `Dockerfile`은 자동 감지됩니다. CMD는 `python run_continuous.py`입니다. 폐기되는 railway.toml/json은 사용하지 않습니다. [Dockerfile 공식 안내](https://docs.railway.com/builds/dockerfiles)
4. **0.5GB 영구 볼륨**을 서비스에 연결하고 `/data`에 마운트합니다. 제공되는 `RAILWAY_VOLUME_MOUNT_PATH`를 사용합니다. 볼륨이 없으면 활성 시작은 실패합니다. [볼륨 안내](https://docs.railway.com/volumes)
5. 서비스는 한 개, 복제본 한 개로 설정합니다. Overlap 0초, Draining 30초로 설정합니다. 같은 볼륨의 이전 프로세스가 닫힐 때까지 새 프로세스는 최대 45초간 잠금을 기다립니다.
6. Restart policy를 On Failure / 최대 10회로 설정합니다. 봇은 수신 HTTP 서버가 아니므로 HTTP Healthcheck나 공개 도메인은 필요 없습니다.

처음에는 `BOT_CONTINUOUS_ENABLED=false`를 유지합니다. 기본값도 false이며, 이때 컨테이너는 Discord 로그인이나 초기 데이터 다운로드 없이 종료합니다. 준비 중 서비스가 Completed로 표시될 수 있습니다.

## 2. 환경 변수 준비

| 이름 | 값 |
| --- | --- |
| `BOT_CONTINUOUS_ENABLED` | 준비 중에는 `false`, 전환 마지막에만 `true` |
| `DISCORD_BOT_TOKEN` | 기존 앱의 봇 토큰. Railway 변수에 직접 입력하며 채팅·GitHub 파일에는 넣지 않습니다. |
| `DISCORD_GUILD_ID` | 현재 대상 서버 ID |
| `STATE_ENCRYPTION_KEY` | 기존 상태를 암호화한 키. 새로 생성하지 않습니다. |
| `STATE_BOOTSTRAP_URL` | 기존 호스트를 완전히 멈춘 뒤 확정한 마지막 암호화 스냅샷의 HTTPS 주소 |
| `SYNC_COMMANDS` | 처음에는 `true`; 등록 완료 후에는 `false` 가능 |

`BOT_RUN_MINUTES`는 설정할 필요 없습니다. 이 진입점의 연속 실행에서는 시간 제한으로 종료하지 않습니다. `GITHUB_ACTIONS`는 Railway 변수로 복사하지 않습니다.

## 3. 실제 전환 순서

1. 새 서비스는 `BOT_CONTINUOUS_ENABLED=false`로 둡니다.
2. 기존 저장소의 Repository variable `ENABLE_SCHEDULE`을 `false`로 바꿉니다.
3. Game Recruitment Bot의 대기 실행과 현재 실행을 모두 종료하고 **완료될 때까지 기다립니다**. 마지막 상태 저장 단계가 성공했는지 확인합니다. 종료 중인 이전 호스트와 새 호스트를 동시에 켜지 않습니다.
4. `recruit-state` 브랜치의 최종 커밋을 확인합니다. 최초 URL은 아래 형식으로 그 커밋에 고정합니다.

   `https://raw.githubusercontent.com/crazykim67/game-recruitment-bot/<최종_상태_커밋>/recruitment.sqlite3.enc`

5. 해당 URL을 `STATE_BOOTSTRAP_URL`로 저장합니다. 원래 암호화 키를 그대로 사용합니다.
6. 새 서비스의 Free 플랜·볼륨·단일 복제본·변수를 확인하고 `BOT_CONTINUOUS_ENABLED=true`로 배포합니다.
7. 로그의 `영구 데이터 확인 완료`와 `음성 상태 동기화 완료`를 확인합니다. 기존 모집 설정·버튼·참가 명단과 DM 기록을 확인하고, 기존 카드로 동작을 점검합니다.
8. 무료 사용량 예측을 확인합니다. Free 한도 안에서 돌아가는 것이 확인되기 전에는 장기 무료 가동이 검증되었다고 안내하지 않습니다.

## 데이터 보존과 되돌리기

새 볼륨에 DB가 없을 때만 암호화 스냅샷을 복구합니다. 다운로드 실패, 잘못된 키, 깨진 DB는 빈 기록으로 초기화하지 않고 중단합니다. 유효한 DB가 볼륨에 있으면 bootstrap URL이나 키를 바꾸더라도 덮어쓰지 않습니다.

배포를 다시 하더라도 `/data` 볼륨을 유지해야 합니다. 새 호스트의 SQLite가 이후 최신 기록이며, GitHub의 예전 스냅샷을 다시 실행하면 기록이 뒤로 돌아갈 수 있습니다. 볼륨을 삭제하지 말고, 이전이 필요할 때는 먼저 봇을 중지한 뒤 Railway CLI의 volume files download로 최신 DB를 개인 보관하여 옮깁니다. 실행 중 백업이 필요하면 파일을 직접 복사하지 않고 SQLite backup API로 일관된 스냅샷을 만듭니다. 해당 DB는 공개 저장소에 올리지 않습니다.

Railway에서 새 변경이 발생한 뒤 GitHub Actions로 되돌리려면 먼저 새 호스트를 중지하고 최신 상태를 내보내 다시 암호화하여 복구하는 절차가 필요합니다. 예전 Actions를 그냥 켜지 않습니다.
