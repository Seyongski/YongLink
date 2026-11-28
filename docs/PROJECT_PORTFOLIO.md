# YongLink | AI 통합 작업 환경

**개인 프로젝트 · Windows 데스크톱 · MIT 오픈소스 · 개발 진행 중**

2026-11-28 기준. 기능 검증 기준 소스: [77c802c](https://github.com/Seyongski/YongLink/commit/77c802cf2df9fdec1bae597829ccd259f7d79512).

## 프로젝트 배경 및 목표

여러 AI 서비스의 모델, 사용량, 작업 기록과 대화를 하나의 Windows 환경에서 관리하기 위해 개발하는 Local-first AI 작업 플랫폼이다. 서비스별 공식 인증과 사용량 단위를 존중하고, 서로 다른 모델을 독립적인 작성자와 검수자로 활용하는 것이 목표다. 한도 우회나 무제한 이용을 목표로 하지 않는다.

개인 프로젝트로 요구사항 정의, 아키텍처 설계, 공급자 연동, GUI, 실행 및 저장 구조, 테스트 기준, 배포 기반과 오픈소스 관리를 진행했다. AI 개발 도구를 이용해 구현과 회귀 검증을 수행하고 실제 검증 범위와 미확인 기능을 구분한다.

## 기술 스택 및 구조

C# / WPF / .NET 10, Python 3.14, SQLite, JSONL IPC, OAuth PKCE, Windows DPAPI, Windows Job Object, Git, Inno Setup.

```text
Windows WPF Main Window / Mini Widget
  |-- AgentExecution: shared execution + cancellation
  |     |-- ChatGPT: official authorization / model / stream
  |     +-- JSONL Bridge -> Python execution adapters
  |           |-- Codex / Antigravity CLI
  |           +-- Gemini CLI adapter (live gate closed)
  |-- UsageManager -> SQLite usage / task history
  |-- ConversationStore -> DPAPI encrypted conversations
  +-- CollaborationStore -> DPAPI encrypted review plans
```

| 구성 | 구현 |
| --- | --- |
| UI | 메인 창, 미니 위젯, 트레이, 공급자별 연결/모델 카드, 작업 이력, AI 협업 |
| 공급자 | 공식 계정 인증·모델 목록·스트리밍·취소, 계정별 연결 상태 |
| 사용량 | 공식 쿼터/리셋, 작업별 토큰, 캐시, SQLite 이력, 미제공 값 명시 |
| 실행 안정성 | 공통 실행 인터페이스, 시간 제한, CLI 작업 잠금, 프로세스 정리, 명시 승인 |
| 영속 저장 | DPAPI 대화/협업 계획 암호화, 완료 문맥 전달, 중단 요청 수동 복원 |

## 공급자별 검증 범위

| 공급자 | 현재 상태 |
| --- | --- |
| Codex | 공식 CLI 사용량 조회와 실계정 단일 응답 검증 |
| Antigravity | 공식 CLI 사용량 조회와 실계정 단일 응답 검증 |
| ChatGPT | 독립 공식 OAuth PKCE 로그인, 모델 목록, 실계정 스트리밍 응답 및 사용량 기록 검증. 전체 구독 잔여량/리셋 API 미확인 |
| Gemini CLI | 설치 감지, API 키 모델 조회 코드, 선택 UI, stream-json/토큰 어댑터 및 fixture 검증. 실제 계정/CLI 격리 미검증으로 실행 차단; 기업 인증 구현 대기 |
| Claude Code | 후속 연동 예정 |

개발자 개인의 구독 유무에 따라 지원 대상을 제한하지 않는다. 공식 권한을 보유한 각 사용자의 연결을 지원하며, 개인 Google AI 구독은 Antigravity 연결 경로를 안내한다. 별도 유료 API로 자동 전환하지 않는다.

## 핵심 기술 문제와 해결

1. **서로 다른 사용량 단위:** 공급자별 공식 수치를 정규화하고 한도, 작업 토큰, 캐시, 초기화 시각을 분리한다. 전후 한도 변화량은 관측값이며 개별 작업의 정확한 귀속을 보장하지 않는다.
2. **실행 중단 및 중복:** 공통 실행 인터페이스와 취소 토큰, CLI 단일 활성 작업 인덱스 및 worker lease를 사용한다. Windows Job Object kill-on-close로 소속 하위 프로세스 정리를 보강했다. 실제 모든 CLI 프로세스 격리가 검증된 것은 아니다.
3. **대화 복원과 계정 분리:** 현재 Windows 사용자 DPAPI로 암호화한 대화, 공급자/계정 슬롯/작업 폴더 분리, 실행 전 pending 저장과 완료 문맥 전달. 중단 시 원문을 복원하며 자동 재실행하지 않는다. 원격 프로세스 체크포인트 복원이 아니다.
4. **AI 교차 검수:** 서로 다른 두 공급자를 작성자/검수자로 지정하고 작성 -> 교차 검수 -> 최종 수정. 단계별 전송 내용을 사용자 승인 후 전달하고, 실패·취소 시 진행을 중단한다. 각 단계 결과 및 사용량 ID를 저장한다. 현재 텍스트 중심 순차 MVP로 실제 코드 편집/병렬 실행은 미구현이다.

## 검증 결과

| 항목 | 결과 |
| --- | --- |
| Python 전체 회귀 | 92/92 통과 (111.209초) |
| 신규 실행 안정화 | 5/5 통과, Windows fixture 자식 프로세스 종료 포함 |
| WPF 빌드 | 오류 0, 경고 0 |
| WPF 자체 테스트 | 화면 전환 100회, 사용량 갱신 100회, 775 visuals 안정 |
| 대화 및 협업 | 암호화, 재열기, 문맥 분리, 단계 전진 제한, 실패 복구 fixture 통과 |
| 공개 소스 독립 빌드 | 통과 |

실제 계정 다중 턴, 전체 협업 추론, 공식 CLI 도구 격리 및 장시간/물리 IME/다중 DPI 검증은 남아 있다. 테스트용 데이터에 대한 통과를 실계정 검증으로 표기하지 않는다.

## 다음 단계

- 실제 3단계 협업과 취소/계정 변경/강제 종료 후 복구 검증
- 작업 그래프, 사용량 기반 공급자 추천, 독립 작업 병렬 실행, Git Worktree 및 코드 검수
- Gemini CLI 실제 자격 계정·런타임 검증, 모바일 원격 연결, Claude Code
- 자체 포함 설치/포터블 및 업데이트 기반은 구현했으나 정식 서명, 신규 PC 전체 검증, 안정 릴리스는 보류

## 주요 소스

- [공통 실행](../desktop/AgentExecution.cs) / [CLI 실행 관리자](../tools/execution_manager.py) / [프로세스 제어](../tools/process_guard.py)
- [사용량 관리자](../tools/usage_manager.py) / [대화 저장](../desktop/ConversationStore.cs)
- [협업 화면](../desktop/CollaborationView.cs) / [협업 저장](../desktop/CollaborationStore.cs)
- [Gemini 어댑터](../tools/gemini_adapter.py) / [안정화 테스트](../tests/test_execution_stability.py)
- [README](../README.md) / [라이선스](../LICENSE)

## T012 확장 (2026-11-28)

고정 2분기 DAG와 결과 통합, ChatGPT+Antigravity에 제한한 병렬 실행 경로, 최근 공식 쿼터 기반 추천 및 요청 횟수/보고 토큰 중단선, 승인된 Git 패치의 detached worktree 적용을 추가했다. 실제 순차·병렬 실계정 실행, 동적 작업 분할, 격리 빌드/테스트/병합은 남아 있다. 전체 백엔드 회귀 98/98(57.002초), Worktree 6/6, WPF 빌드 오류·경고 0 및 100회 화면 전환/갱신 자체 검사(821 visuals) 통과. 이전 표의 92/92는 이전 기능 스냅샷의 검증 기록이다.

## T012 실계정 및 코드 후보 확장

ChatGPT·Antigravity 실제 순차/병렬 합성 협업 6/6 성공, 병렬 실행 구간 중첩과 단계별 사용량 기록 확인. AI 동적 DAG, 사용자 입력 가정 단가에 따른 예산·제한적 자동 배정, 정확한 텍스트 편집을 Git 패치로 변환, Windows Sandbox 검증 설정 및 독립 AI 검수·명시 승인 로컬 fast-forward 병합 경로 구현. 실제 동적 실행/AI 패치·Sandbox 실행·사용자 프로젝트 병합은 아직 검증하지 않았고, Windows Sandbox 미감지 상태다.

최종 전체 백엔드 106/106 통과(176.596초), WPF 872 visuals 및 100회 화면 전환/갱신, 빌드 오류·경고 0.
