# YongLink

Local-first, open-source AI workspace and usage monitor for Windows.

[프로젝트 포트폴리오 · 개발 현황 (한국어)](docs/PROJECT_PORTFOLIO.md)

[Public source repository](https://github.com/Seyongski/YongLink)

YongLink is a Windows WPF / .NET desktop application with a Python backend. It connects explicitly authorized official AI clients, tracks reported usage and task tokens, and supports independent per-user installation.

## Current development snapshot — 0.1.0-alpha.7

The T023 Plan Request TF corrections and alpha.7 manual-review UI improvements are integrated for manual acceptance testing. Ordinary linked Codex/Antigravity/ChatGPT chat sends directly (Alt+Enter); text-only drafts can be prepared without Git, and code drafts can read the current Git branch and full commit SHA. Native Codex/Antigravity automatic collaboration and production Runtime Host registration are still blocked/unverified. Local WPF/SQLite/DPAPI and synthetic-provider Planner tests passed; final full corrected regression and actual AI collaboration remain pending. This is not a stable or signed release. See [manual acceptance guide (한국어)](docs/MANUAL_ACCEPTANCE_ALPHA7.md).

## Features

- Codex and Antigravity CLI: installation detection, explicit account connection, official quota snapshots, model selection and task execution.
- OpenAI usage card: Codex-reported remaining percentages and reset times, distinguished from ChatGPT-wide plan usage. Direct ChatGPT plan integration via official Sign in with ChatGPT (OAuth PKCE); account authorization, model listing, and one live text response verified. Compact connection card opens a separate saved/new account picker. No unsupported subscription quota estimates.
- Usage history in local SQLite, mini monitor, local settings, and signed stable release update preparation.
- First run has no connected AI. CLI credentials remain under the official clients' control. Direct ChatGPT authorization uses the system browser and per-account Windows DPAPI-protected local records; it does not reuse Codex credentials or silently fall back to API-key billing.

## Build and test

Windows 11 x64, .NET 10 SDK and Python 3.14 are required for a development build. Official provider CLI installation and sign-in are separate. From the repository root:

```sh
dotnet build desktop/YongLink.Desktop.csproj -c Release
python -m unittest discover -s tests -v
python desktop/launch_dev.py
```

Standalone packages: `python packaging/build_release.py --version 0.1.0-alpha.3` and `python packaging/build_installer.py --version 0.1.0-alpha.3 --compiler <ISCC.exe>`. Use a fresh version or a fresh build directory. The Windows runtime is bundled in the portable and installer builds; building requires the pinned official runtime packages.

## Downloads and status

[GitHub Releases](https://github.com/Seyongski/YongLink/releases) — no approved stable binaries yet. Code-signing and final clean-machine validation remain pending. This repository provides the source; development snapshots are not approved stable releases.

## Privacy and limitations

Credentials, personal usage snapshots, local databases and build products are not part of the repository. Reported quota and token usage are not estimates of all ChatGPT activity. Check [ChatGPT usage settings](https://chatgpt.com/settings/usage) for plan and app limits. No silent API-key billing fallback.

## License

YongLink's original source is MIT-licensed (see [LICENSE](LICENSE)). Third-party artwork and runtime components remain under their respective licenses and notices. Provider names/logos identify third-party services and do not imply endorsement. Do not include keys, account details or usage databases in issue reports.

## Local conversations

Conversation history is stored encrypted for the current Windows user, separated by provider, account slot and workspace. Recent completed exchanges may be included in the next approved request within the input limit. Interrupted prompts can be restored manually; no automatic replay. Gemini CLI has a compatibility connection, explicit API-key model discovery through the official Gemini Developer API, a model picker, and a headless stream/usage adapter verified with offline fixture processes. Personal Google AI plan CLI access moved to Antigravity in June 2026. The card directs each user's Free/Pro/Ultra plan to the existing Antigravity connection. Gemini CLI live execution is blocked until runtime isolation is qualified; enterprise authorization/model discovery remains pending. Set GEMINI_API_KEY externally and restart the app before selecting the API-key connection; the app does not request or store the raw key. Never paste a key into the chat.

Provider support does not depend on the developer purchasing a subscription. All integrations distinguish installation, authorization, model discovery, actual execution, usage, and fixture versus live validation. No silent billing-mode fallback.

## Multi-AI collaboration

Open AI 협업 (AI Collaboration), select distinct connected providers and their models, and save a task. The writer creates a draft, the independent reviewer critiques it, and the writer revises it. Each stage requires confirmation of the exact outgoing text, including any previous provider output. Local plans are encrypted with Windows DPAPI, and completed stages are not replayed on reopening. Failed or interrupted stages require a new explicit approval. Each stage links its own usage record.

The current implementation is sequential and text-focused. It does not edit or merge project files, execute tests automatically, or schedule parallel agents. CLI stages use temporary working directories and the existing read-only/plan execution paths; these are not a complete security sandbox. Live multi-provider validation remains pending. Gemini CLI's live execution gate is unchanged.

The collaboration page also supports a fixed two-branch DAG (solution and independent risk/test analysis followed by synthesis), quota-signal recommendations and attempt/reported-token stopping budgets. Parallel execution is limited to ChatGPT + Antigravity without a token stopping budget; live concurrency remains unverified. An explicitly approved text patch can be staged in a detached Git worktree for review without changing the original working tree. No automatic code execution, build, test, or merge is performed; use only trusted repositories.

T012 adds approved AI-generated bounded dependency graphs, user-supplied hypothetical model-rate budgets, and exact-edit JSON-to-Git patch generation. A Windows Sandbox configuration can be prepared for offline validation, with separate final AI review and explicit human-approved fast-forward merge. Sandbox availability, trusted runtime/dependencies and independent log inspection are required; guest reports are not attestations. Live synthetic sequential and parallel collaboration succeeded with ChatGPT and Antigravity (6/6); live dynamic graph/patch/sandbox/merge remains unverified.

## Mobile companion (T013 preview)

The Windows desktop app has an opt-in mobile web companion using an ephemeral loopback-only Kestrel server and a random session bearer key. It displays connected models and reported quotas, accepts one pending text request at a time, requires explicit desktop approval before inference, and shows the current response, official token total when available, and job-scoped cancellation. Remote access is intended through a manually configured private Tailscale Serve HTTPS proxy, never Funnel or automatic port forwarding. Actual mobile/HTTPS and live mobile inference tests are pending. The current client is a responsive web page, not a native app; device-specific pairing, persistent mobile conversations and unattended remote execution are not enabled. Stop the mobile connection to revoke its key. See [Tailscale Serve documentation](https://tailscale.com/docs/features/tailscale-serve).

### Native mobile companion (Android development preview)

The MAUI app under `mobile-app/YongLink.Mobile` adds device-scoped QR enrollment, rotating authentication, local encrypted job history, SignalR state streaming and explicit PC-scoped remote text/collaboration approval. Android debug build and PC loopback tests passed; actual mobile network, camera/secure storage runtime, live mobile inference, iOS build, push service and remote code merge are not verified or not implemented. Use ASP.NET Core 10.0.13+ (development publish uses 10.0.15). See [native mobile setup and verification](docs/T013_MOBILE_NATIVE.md).

### Claude Code integration preview (T014)

Claude Code has an opt-in Console API-key model catalog and a fixture-tested native CLI stream adapter. Production execution remains disabled pending official executable and isolation qualification. No third-party Claude subscription OAuth, credential collection or automatic billing fallback. The official CLI login is managed by the user outside YongLink. Actual model queries/inference and quota reporting have not been verified. See [T014 Claude Code](docs/T014_CLAUDE_CODE.md).

### Desktop design refresh (T015)

Charcoal and porcelain themes, embedded Pretendard (OFL), collapsible navigation, slim scrollbars, role-based chat with basic safe Markdown/code display, provider cards, official token comparison and themed approvals. WPF self-tests and the final Python regression passed. Physical IME/DPI/mouse and accessibility testing remain; this is a development preview, not a signed release. See [T015 UI redesign](docs/T015_UI_REDESIGN.md).
