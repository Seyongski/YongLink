# T015 — YongLink UI/UX Redesign
2026-11-29. 사용자 선정: Linear 50% / Raycast 30% / Codex 20%, Dark + Light, Pretendard. 비율은 디자인 방향이며 정량적 유사도 측정이 아니다. 원본 제품의 코드를 복제하지 않고 WPF 기존 기능을 유지한다.

## Design system
- Linear: 차콜/포슬린 팔레트, 좌측 그룹화된 벡터 네비게이션, 명확한 활성 상태, 낮은 시각적 소음, 정제된 테두리.
- Raycast: 컴팩트한 라운드 버튼/선택 메뉴, 통합 composer, 공통 팝업 및 미니 위젯 폰트·테마.
- Codex: 작업 중심의 넓은 대화 영역, 하단 요청 입력 및 실행/취소, 우측 사용량 유지.
- Dark: background #111113, surface #19191C, primary #6754C5, accent #B0A5FF.
- Light: background #F6F6F8, surface #FFFFFF, primary #5E4ABB, accent #5844B5.
- Pretendard v1.3.9 Regular/Medium/SemiBold/Bold, 앱 내 pack URI 리소스. 공식 Git blob SHA1 및 로컬 SHA256 기록 assets/fonts/source.json, SIL OFL 전문 assets/fonts/OFL-Pretendard.txt. 사용자 OS 폰트/전역 테마 미변경.
- ThemeDesign.cs: 공유 색상 브러시에 INotifyPropertyChanged 기반 Color 바인딩(동결 방지), 기존 화면 객체 유지. 설정 및 타이틀 바에서 즉시 변경. appearance.json 별도 저장, 기존 미저장 업무 설정을 저장하지 않음. 기본 dark.

## Verified
- Patched .NET 10.0.15 self-contained publish: desktop/bin/t015-design-final.
- Pretendard 실제 한글 글리프 및 SemiBold, 10회 실시간 테마 전환, 8개 주요 텍스트/배경 쌍 양쪽 테마 4.5:1 이상, 초안/커서 보존.
- 초기 공유 brush 동결 오류 수정; WPF 첫 좁은 레이아웃에서 18 visual 추가 관측 후 정확한 resize/navigation warmup 3회로 안정화 확인, 이후 기존 엄격한 100회 전환 검사 1139 visuals 동일 및 quota render 100회 통과. 기존 모바일 인증·SignalR·협업·대화·공급자 차단 self-test 유지.
- 테스트용 실제 대시보드 및 채팅 렌더 PNG: theme-dark-preview.png, theme-light-preview.png, theme-dark-chat.png, theme-light-chat.png (개발 빌드 폴더). 실제 계정 데이터 없음. Dark/light 대시보드와 dark 채팅 눈으로 확인.
- 실제 키보드 한국어 IME, cross-monitor DPI, 실제 사용자 계정 화면 및 장시간 작업은 미검증. Python 전체 테스트 재실행하지 않음(백엔드 변경 없음). 모바일/정식 설치 패키지 보류 유지. 사용자 디자인 확인 후 공개 소스 반영.

## Scrollbar refinement
- 사용자 화면 피드백: 콘텐츠에 붙은 두꺼운 중앙 스크롤바 개선.
- 투명 트랙, 4 DIP 기본 thumb / hover 또는 drag 6 DIP, 둥근 모서리, 독립 색상 토큰(다크·라이트), 넓은 실제 조작 영역(최소 16 DIP), native Track 유지. 가로 스크롤 별도 orientation 및 페이지 이동 명령.
- 페이지 ScrollViewer에 스크롤 표시 중에만 오른쪽 8 DIP 여백을 추가. 합성 3개 공급자 대시보드에서 콘텐츠와 thumb 간격 12 DIP 이상 확인, 양쪽 테마 scroll-to-end/home 통과. 실제 hover/drag 및 물리 마우스 입력은 추가 사용자 확인.
- 개발 빌드 desktop/bin/t015-scroll, 실제 fixture 렌더 scroll-dark-preview.png / scroll-light-preview.png. WPF 전체 self-test PASS (1206 visuals stable, 100회 화면 전환 및 quota render, 테마 10회). Python 미변경, 전체 백엔드 재실행 없음.

## UI polish — final development preview
- Native WPF sidebar expanded 192 DIP / collapsed 64 DIP, accessible names/tooltips, state in appearance.json. Toggle without recreating prompt or losing draft/caret.
- Chat: user/assistant role sections in read-only RichTextBox; basic headings, bold, bullets, quote, inline and fenced code blocks; selectable text; no HTML, XAML, image fetch, hyperlink activation or code execution. Bounded visible messages and characters; dense line input falls back to plain text. Existing provider output limits and conversation persistence unchanged. Not full CommonMark implementation (tables/links/rendered images unsupported).
- Activity badge updates waiting/response generation/execution/cancel, not private reasoning. Five existing provider assets (including Claude) in uniform dark identity tiles, existing MIT artwork notice retained; trademark review needed for distribution. Buttons updated for theme contrast. Token chart uses reported independent numeric fields, labels missing fields, no summed inference; existing quota progress remains.
- Mini widget title/status/refresh and theme, status strip, themed app YesNo/OK dialogs (close/default cancel; affirmative explicit). System folder picker, native OS chrome and pre-app singleton notice remain. Existing project/AI approval checks retained.
- Final self-contained build desktop/bin/t015-complete. WPF self-test PASS: 1221 visuals stable, 100 view transitions, 100 quota renders, 10 theme switches, 6 sidebar switches, Korean draft/caret and native IME enabled, keyboard focus traversal, safe Markdown structure, actual token graph, dialog default-denial/close, existing mobile/collaboration/provider fixtures. Chat and mini renders for both palettes saved in build directory. Physical Korean composition, cross-monitor DPI, physical scroll hover/drag, screen reader, live provider and long-duration user tests remain.
- Full Python regression rerun 113/113 PASS (144.321 s). Earlier full run 112/113 and targeted stability 4/5 had Windows temporary directory cleanup WinError32 in oversize event test; standalone reproduction 3/3 immediate cleanup. No backend or test weakened/modified; intermittent cause remains unknown. Revisit during T016/T017. No new inference, network changes, package release, purchase, mobile work.
