# T013 — 모바일 연동 MVP

2026-11-28 KST. T012의 남은 실환경 검증은 별도 개발 프로젝트에서 진행하기로 보류하고 T013으로 전환한다.

## 구성

- WPF 모바일 연동 화면에서만 서버 시작/종료. 기본 꺼짐. ASP.NET Core Kestrel HTTP/1, 127.0.0.1 IPv4 임시 포트. 공개 인터페이스 바인딩, 방화벽/라우터 설정 변경, 원격 공개 자동화 없음.
- mobile/index.html, style.css, app.js: 모바일 브라우저의 반응형 웹 화면. 별도 앱 설치나 클라우드 서버 불필요. 네이티브 앱/PWA service worker/푸시 알림은 미구현.
- 256-bit 난수 bearer 키, 연결 시작마다 새 키. PC UI에 표시, 브라우저 메모리에만 보존. URL/query/cookie/localStorage에 기록하지 않음. 인증 데이터에 no-store 및 CSP, CORS 없음, cross-site와 등록되지 않은 Origin 거부, 고정 경로/HTTP 메서드/JSON 스키마/입력 길이/동시 요청 제한. Tailscale identity header는 인증 근거로 사용하지 않음. 연결 종료 또는 트레이 종료 시 키 폐기. 창 닫기 버튼은 미니 위젯 전환이며 앱 종료가 아님.
- 키는 한 서버 세션에 공유되는 인증 권한이다. 기기별 페어링/세분화 권한/자동 만료는 미구현. 키를 가진 사용자는 해당 서버의 현재 모바일 작업과 사용량을 볼 수 있으며 취소할 수 있다. 신뢰하는 본인 기기만 사용. PC 로컬 HTTP는 개발 테스트 전용이고 원격 연결은 HTTPS 필요.
- API: GET /api/status (연결 공급자·모델/관측 쿼터/현재 모바일 작업); POST /api/request (provider, model, prompt); POST /api/cancel (provider=cancel, model="", prompt=현재 작업 ID). 계정 ID, OAuth 토큰, API 키, 기존 대화·파일·전체 작업 이력 미제공. 실행 가능한 공식 모델만 노출, Gemini는 제외.
- 작업은 현재 1개 pending/running만 허용. PC에서 요청 원문/공급자/모델 확인 후 직접 승인. 거절/대기 중 취소는 추론하지 않음. 승인 시 계정 슬롯/모델 재검사 후 공통 AgentExecution 및 별도 임시 빈 폴더를 사용. 기존 대화 자동 전송 없음. 응답 polling 2초, 공식 total_tokens 제공 시 표시. PC 작업과 중복 실행 차단, 모바일 작업 ID와 일치할 때만 해당 모바일 작업 취소. 취소는 요청일 뿐 서버 사용량 환불 보장 없음. CLI Plan/read-only 설정은 완전한 보안 샌드박스가 아니다.
- 모바일 작업/응답은 현재 앱 메모리에만 유지; 일반 사용량 DB는 공통 실행 경로대로 기록. 연결 종료 시 모바일 상태 삭제, 자동 요청 재생 없음. 앱 종료 또는 PC 절전/오프라인 상태에서 모바일 사용 불가. PC 승인 없이 외부에서 자동 실행하지 않는다.

## 실제 모바일 연결 절차 (사용자가 직접 설정)

1. PC와 모바일에 Tailscale 설치 후 같은 사설 tailnet에 로그인한다. ACL을 확인하고 신뢰 기기만 접근하도록 제한한다.
2. Tailscale에서 MagicDNS와 HTTPS 인증서를 사용 가능하게 설정한다. PC의 공식 DNS 이름을 확인한다. YongLink 모바일 연동의 HTTPS 주소 입력란에 실제 https://...ts.net 주소를 입력하고 서버를 시작한다. PC 로컬 주소와 비밀 접속 키가 표시된다.
3. PC에서 `tailscale serve status`로 기존 설정을 먼저 확인한다. 기존 서비스와 충돌하지 않을 때 별도 터미널에서 `tailscale serve http://127.0.0.1:PORT` (PORT는 YongLink가 표시한 실제 번호)를 실행한다. 출력된 HTTPS URL이 설정한 주소와 같은지 확인한다. Funnel 사용 금지.
4. 모바일에서 Tailscale 연결을 켠 상태로 출력된 HTTPS URL을 Safari/Chrome에서 열고 접속 키를 입력한다. 주소에 키를 넣지 않는다. PC 승인/응답/취소를 확인한다.
5. 사용 종료 시 Serve를 시작한 터미널에서 Ctrl+C로 해당 foreground proxy를 중지하고 YongLink의 연결 종료 버튼으로 키를 폐기한다. 기존 Serve 설정 전체 reset은 사용하지 않는다. 앱 재시작 때 포트와 키가 달라질 수 있으므로 다시 설정한다.

공식 문서: https://tailscale.com/docs/features/tailscale-serve ; https://tailscale.com/docs/reference/tailscale-cli/serve ; https://tailscale.com/docs/use-cases/application-testing/share-local-dev-server-with-team

## 검증과 제한

- 실제 Windows loopback Kestrel 기동 및 HTTP 클라이언트 테스트: 무인증/틀린 키, 정상 키, 허용/비허용 Origin, cross-site, URL token, 입력 오류/길이, 키 회전, loopback 주소. WPF fixture: 기본 비활성, 요청 등록만으로 실행되지 않음, 중복 및 없는 모델 거부, 다른 작업 취소 거부/대기 취소. GUI 자체 테스트 100회 전환/갱신, 빌드 오류/경고 0.
- PC Tailscale CLI 감지, BackendState NoState, Serve/Funnel 구성 없음. 실제 로그인, HTTPS proxy 및 모바일 브라우저 연결/렌더/실계정 실행·취소는 미검증. 네트워크 변경 및 추론 없음. Node 미감지로 별도 JS 실행 검증 미실시.
- ASP.NET Core runtime framework reference 추가. 기존 self-contained release notice 수집기에 ASP.NET runtime pack 포함. 새 배포 패키지 및 런타임 고지 실검증은 보류.
- 후속: 기기별 페어링/키 만료/폐기 및 감사 기록, 안전한 원격 승인 정책(기본 PC 승인), 연결 복구와 영속 대화, 승인된 프로젝트 작업/협업의 모바일 상태 제어, 모바일 브라우저 및 네이티브 앱 UX, TLS 및 보안 회귀 검증.
- 최종 기존 Python 전체 회귀 106/106 PASS(175.277초). 공개 소스 독립 WPF build/self-test PASS(967 visuals, 오류·경고 0). 새 설치 패키지 미제작.
