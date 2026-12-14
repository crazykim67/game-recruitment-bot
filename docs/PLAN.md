# GitHub Actions 게임 모집 봇 구현 계획

현재 요청(2026-12-04): Cloudflare 계획 대신 사용자의 apex-news-bot과 같은 GitHub Actions 방식을 사용한다. 게임 모집·임시 음성방·전원 퇴장 정리·한국 시각 예약·시작 30분 전과 시작 시각 DM 요구사항은 유지한다.

구성: Python 3.12+, discord.py Gateway, SQLite, Fernet 암호화 GitHub 상태 브랜치. 앱 전체를 단일 Actions concurrency group으로 제한한다. 2026-12-14 요청에 따라 정상 종료·최종 저장 후 후속 세션을 workflow_dispatch로 직접 연결하며, 예약은 복구 수단으로 유지한다. GitHub의 무중단 가용성이나 영구 무료 운영을 보장하지 않는다. 계정·저장소를 번갈아 쓰지 않는다.

## Task 1 — 도메인·저장·암호화 상태
- [x] 한국 날짜 검증, 정원·중복 참가·대기 승격·수정 권한·알림 대상·재시작 복구 테스트를 먼저 작성하고 실패를 확인한다.
- [x] recruitment/domain.py의 Party, parse_start, join, wait, leave, edit와 recruitment/store.py의 Store를 구현한다.
- [x] state_sync.py의 restore/save를 구현한다. 오직 암호화한 SQLite snapshot 하나만 별도 recruit-state 브랜치에 넣는다. 복호화·스키마·무결성 실패는 초기화하지 말고 중단한다. force push 금지.
- [x] 실제 임시 bare Git 저장소를 써서 상태 왕복, 무변경 저장 생략, 잘못된 키, 충돌, 평문 유출 방지를 테스트한다.

## Task 2 — 모집 서비스와 예약·정리
- [x] 외부 Discord 경계만 대역으로 바꾼 서비스 테스트를 먼저 작성한다.
- [x] recruitment/service.py: 단일 async lock, 즉시 영속화, 미완료 자원 정리, 참가·취소·대기·수정·삭제를 구현한다.
- [x] 사용 기록 없는 빈 방 유지, 마지막 퇴장 후 10초 재확인, 그 사이 재입장 취소, 미동기화 상태 삭제 보류를 구현한다.
- [x] 정식 참가자에게만 두 시각의 DM을 보낸다. 늦은 참가 소급 없음, 과거 5분 초과 알림 만료, 취소·수정·삭제 반영, 재시작 중복 억제와 DM 실패 처리를 테스트한다.

## Task 3 — Discord UI와 Gateway 실행
- [x] ui와 어댑터의 계약·버튼 영속 등록·관리자 명령 권한·Guild 제한을 테스트한다.
- [x] recruitment/ui.py: 게임 선택, 기타 게임명, 특이사항, 정원, 날짜·시각 모달과 참가·대기·취소·수정·삭제·이동 버튼을 구현한다.
- [x] recruitment/bot.py: GUILDS/GUILD_VOICE_STATES intent, 기존 메시지 버튼 복원, 재접속 후 스냅샷 재확인, 주기 작업·checkpoint·정상 종료를 구현한다.
- [x] 일반 메시지 내용 읽기나 음성 송수신은 사용하지 않는다. 설정 명령은 서버 관리 권한으로 제한한다.

## Task 4 — Actions와 설치 안내·검증
- [x] run-bot.yml: 수동 실행과 15분 간격 예약(매시 7·22·37·52분), concurrency 단일 실행·대기 하나, 최대 360분 중 봇 자체 330분 실행 후 종료·상태 저장. 예약 실행은 기본 브랜치에만 적용하며 지연·누락 가능성이 있다.
- [x] 정상 종료와 최종 상태 저장이 성공하면 기본 GITHUB_TOKEN(actions:write)으로 후속 세션을 직접 요청한다. 기존 대기 실행을 유지하고 일시 오류만 제한 재시도한다. 자동 후속 실행도 ENABLE_SCHEDULE을 따르며 실패·취소 후에는 직접 반복하지 않는다.
- [x] 초기에는 workflow_dispatch만 허용하고, 사용자가 Repository Variable ENABLE_SCHEDULE=true를 설정할 때 예약 실행을 활성화한다. 불필요한 무인 장기 실행을 설치 전 시작하지 않는다.
- [x] Tests workflow와 한국어 README·환경 예제·키 생성 스크립트를 만든다. private repo의 무료 실행량 한계와 public repo에도 적용되는 Actions 이용 조건·60일 비활성 예약 중단을 문서화한다.
- [x] 전체 pytest, Python compile, lint, 워크플로 YAML 검증, 독립 코드 검토 후 ZIP을 제공한다. 실제 토큰·GitHub 쓰기 권한이 없어 실제 봇 실행·push·배포는 하지 않는다.

검토 초점: (1) 동시 참가 정원 초과 (2) 재연결 중 빈 방 오삭제 (3) 발송 중 참가 취소 (4) 재시작 시 상태 초기화·중복 DM (5) 생성·삭제 일부 실패와 상태 push 실패.

실행 방식: 사용자의 'Action으로 해줘' 지시에 따라 현재 대화에서 직접 구현하고 마지막에 독립 리뷰한다. 기존 뉴스 봇 저장소는 읽기 전용 참고 자료이며 수정하지 않는다.
