# T014 Claude Code 공식 연동 — 개발 프리뷰

2026-11-29 KST. 모바일 T013은 사용자 결정으로 보류. Claude Code는 다섯 번째 공급자 UI 및 테스트용 어댑터를 구현했지만 실제 CLI 실행은 미검증이며 차단 상태다.

## 공식 정책 및 연결 방식
- Anthropic 공식 문서: https://code.claude.com/docs/en/legal-and-compliance ; https://support.claude.com/en/articles/13189465-log-in-to-your-claude-account ; https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan
- 타사 앱의 Claude.ai OAuth 로그인/토큰 취급 또는 구독 자격으로 대신 요청을 라우팅하는 방식은 허용하지 않는다. 사용자가 수정되지 않은 공식 CLI에서 직접 구독 로그인하는 경로는 별도다. CLI 배포/실행 제품에는 Commercial Terms 및 사용자 직접 인증/결제 조건 확인 필요. 구독용 CLI를 YongLink가 자동 실행하는 기능은 이번 구현에서 제공하지 않는다.
- 공식 Console API 키 경로만 어댑터 구현. ANTHROPIC_API_KEY 환경 설정을 명시적으로 선택하고 모델 조회 승인. 자체 OAuth·토큰 수집·자동 API 과금 전환 없음. API 키 사용량은 사용자 본인에게 별도 청구될 수 있다. 실제 기업/클라우드 인증 및 linked billing 미구현.
- 설치/인증 공식 안내: https://code.claude.com/docs/en/setup ; https://code.claude.com/docs/en/authentication ; https://platform.claude.com/settings/keys
- 현재 PC native Claude CLI 및 ANTHROPIC_API_KEY 미감지. 설치, 로그인, 구독 구매, 실제 네트워크 모델 요청 또는 추론 없음.

## 구현
- tools/claude_adapter.py: native Windows exe 경로 감지(PATH 및 제한된 기본 경로), API 키 존재 확인만 수행. 공식 GET https://api.anthropic.com/v1/models (anthropic-version 2023-06-01, x-api-key, 제한된 페이지/크기, redirect 및 환경 proxy 차단), 모델 목록은 Console API 접근 가능 목록이며 CLI 지원/추론 자격 증명 아님. 키 해시 슬롯은 실제 조직·결제 계정 ID가 아니다.
- 모델 목록 문서: https://platform.claude.com/docs/en/api/models/list
- 공식 CLI 후보: https://code.claude.com/docs/en/cli-reference ; https://code.claude.com/docs/en/headless . --bare -p --output-format stream-json --verbose --include-partial-messages --model <id> --tools "" --strict-mcp-config --disallowedTools "*" --no-session-persistence --no-chrome --max-turns 1. 빈 임시 작업 폴더, 별도 config/home, 환경 allowlist, 사용자 API 키만 전달, stdin 요청, 공통 제한/취소/Job Object 사용. --bare는 OAuth를 읽지 않는다. 설정 및 이벤트 감시는 보안 sandbox가 아니다.
- production QUALIFIED_HASHES 비어 있음, UI 실행 gate false. 검증된 바이너리 무결성/공식 출처, 설정 및 tool/MCP/hook 제한, 실제 실행 정책/프로세스 격리 확인 후 별도 활성화 필요. 해시 검사만으로 충분하지 않다. fixture용 주입은 Python 내부 테스트에서만 가능하며 IPC 요청에서 실행 자격 지정 불가.
- stream-json: system/init 모델·도구 목록 확인, assistant/content/stream_event text delta, result success 및 is_error false, 최종 결과 확인, 도구/불완전/중복 terminal 차단. 실제 CLI 출력 스키마 호환성 미검증. 사용량 input_tokens(캐시 제외), output_tokens, cache_read_input_tokens, cache_creation_input_tokens 분리; 공식 총합/추론 토큰 미제공은 null. 총합을 추정해 예산에 적용하지 않는다. 잔여 쿼터/리셋 공식 조회 미구현, 미제공 표시.
- UI: ClaudeConnectionView.cs, AI 연결/모델 카드, 승인된 Console API 모델 조회, 연결 해제, 텍스트 대화 계정 슬롯, 작업 보고/이력, 공통 실행 및 협업 gate. 카드에 중립 C 표식 사용. CLI/구독 직접 로그인은 안내 링크만. 계정 변경 시 모델/보고 상태 초기화.
- provider catalog의 enabled=false 유지: 실제 실행 가능 공급자로 잘못 노출하지 않는다. 기존 공통 AgentExecution/ConversationStore 경로에 연결하되 생산 채팅/협업/모바일 실행 불가. 토큰 사용량은 fixture로 검증.

## 테스트
- tests/test_claude_adapter.py 7/7 PASS: model pagination, missing key, fixture subprocess stream Korean/usage, approval/hash/account gate, prelaunch cancellation, tool/error/incomplete/duplicate result, IPC history/approval. 실제 API 조회/CLI 추론 아님.
- WPF patched self-contained .NET 10.0.15 publish 성공, 1076 visuals/100 view transitions/100 quota renders. 다섯 모델 카드 및 계정 분리, Claude run/협업 gate, 대화 저장/문맥 fixture 확인. 초기 검사 실패는 기존 4개 카드 고정 조건을 5개로 변경하여 해결.
- 기존 모바일·협업 테스트 유지. 실제 IME/DPI, CLI 설치/인증/실행·취소·갱신·조직 자격·구독 한도 검증은 미실시.
- 개발 빌드 desktop/bin/t014-claude, 신규 설치 패키지 없음.

최종 전체 Python 회귀 113/113 PASS (153.729초). 실제 추론 없음.
