# T013 — Native mobile companion implementation

2026-11-29 KST. This is a development preview, not a store release or a completed mobile security assessment.

## Architecture
- Existing WPF + ASP.NET Core Kestrel loopback server and mobile web client retained.
- Native MAUI project: mobile-app/YongLink.Mobile. Android target net10.0-android (minimum API 26); iOS target selectable with -p:EnableIOS=true on a compatible Mac/.NET MAUI/Xcode environment. iOS target has not been compiled.
- Native app uses HTTPS .ts.net origin only, ordinary OS TLS validation, no cleartext or redirect-following REST requests. Tailscale private Serve must be set up by user. PC binding remains 127.0.0.1; public Funnel and router forwarding are not configured.
- PC diagnostic reads Tailscale status/Serve configuration only. NoState was observed; real account/device pairing across network unavailable.

## Pairing and credentials
- PC starts server explicitly, then generates one 256-bit one-time invitation valid 5 minutes. QR encodes version, HTTPS origin, invitation (not persistent token); QRCoder 1.9.0. Native ZXing.Net.Maui.Controls 0.10.4 scans QR or accepts manually entered address/code. Camera permission requested on explicit scan.
- App generates independent random access/refresh credentials; server records pending registration and PC explicitly approves selected device within 5 minutes. Access expires after 15 minutes; refresh has fixed 7-day device lifetime. Refresh rotates both tokens and rejects old refresh; no silent refresh reuse after lost response. Device credentials stored as hashes in DPAPI-encrypted atomic PC records and in native SecureStorage on app. Server start does not auto-pair or expose tokens. Max 32 device records, explicit PC revoke; revoke cuts off status and stream, cancels owned pending/running text task on best effort. Stopping server disables connections and clears invitation/grants, registered device credentials persist until revoke/expiry. App local disconnect clears its own stored credentials; server device can be revoked from PC.
- Legacy web temporary bearer key remains separate; it cannot retrieve paired-device history/approval data. Native REST authentication and server-scoped ownership; no query-string bearer token. Origin checks retained; native WebSocket header authentication and per-snapshot recheck, no browser-origin hub access.
- Expiration/rotation/revocation/persistence fixture and real local HTTP registration/approval/SignalR streaming/revocation tests passed. Full adversarial security assessment, rate-limit audit and multi-device load tests pending.

## Native tasks and synchronization
- REST /api/v1/pair, /refresh, /status, /request, /cancel, /history, /collaboration/approve. Current task/result/tokens, connected models/observed quotas, latest 20 own history summaries. PC owns original state. No AI credentials/account ID, project files or other device history exposed.
- Hub /hubs/jobs Watch uses SignalR authenticated WebSocket, streams state snapshots at 1-second intervals (not durable event deltas); native app obtains REST snapshot on connect and falls back to REST/polling on failure. Foreground resumption reopens stream; background stops client polling. No guaranteed event replay or always-on mobile background connection.
- DPAPI encrypted mobile journal stores latest 40 jobs globally, per-device ownership, usage IDs, original prompt and final response. Persist before execution; restart/stop mark outstanding jobs interrupted, no automatic AI retry. Within retained journal scope client-generated request IDs with payload digest avoid duplicate execution, same ID/different payload rejected. App retains request ID for uncertain send while process alive, not a durable outbox across restarts.
- Optional follow-up references own completed job from same provider/account/model, quotes original question and response; 8000-character outgoing context limit. Existing PC conversation store is not globally synchronized. Default PC approval shows exact payload.
- PC can explicitly grant one registered device a selected ChatGPT model/account for 15 min/max 3 independent text requests. No CLI, files, previous context or collaboration/merge authority under this grant. Grant is memory only, expires, can be revoked. No live inference performed in this development turn.
- PC may explicitly share current collaboration step metadata or delegate the next actual payload to one selected registered device for 5 minutes. Mobile displays entire outgoing text and asks for approval. One-time digest binds plan ID/updated revision/indices/agent account/model/payload, recomputed before execution. The existing collaboration schedule and budget checks are retained. No remote project write, patch sharing, Git merge or arbitrary command API. No actual collaboration inference in this turn; hash and state policy checked with fixtures.
- Foreground-only Android completion notifications (permission requested on explicit opt-in), generic status only. No FCM/APNs service, background delivery, or iOS notification build. Native app is a basic vertically scrolling interface, not yet tablet split view.

## Build and testing
- Android tools on F:/YongLink-Mobile-Tools, source under mobile-app/YongLink.Mobile, debug APK com.yonglink.mobile-Signed.apk. Build:
  source /f/YongLink-Mobile-Tools/env.sh
  dotnet build mobile-app/YongLink.Mobile/YongLink.Mobile.csproj -c Debug -f net10.0-android -p:AndroidSdkDirectory=F:/YongLink-Mobile-Tools/android-sdk -p:JavaSdkDirectory=F:/YongLink-Mobile-Tools/jdk
- Android debug APK 16,010,991 bytes; SHA256 28b99f1ac0a2fc4909850fc3752fc8ecc2c3688e8d7df56484f22e72dd0fce70. apksigner verified v2/v3; this is not release signing.
- SignalR client pinned 10.0.15 after NuGet flagged GHSA-334f-vvp4-7g6p in 10.0.0; final Android build 0 warnings/0 errors. PC refuses mobile server startup on ASP.NET Core SignalR <10.0.13 or different major. For desktop development use patched self-contained publish:
  dotnet publish desktop/YongLink.Desktop.csproj -c Release -r win-x64 --self-contained true -p:RuntimeFrameworkVersion=10.0.15 -o desktop/bin/t013-native-secure
- Runtime packs .NET Core/WindowsDesktop/ASP.NET Core all 10.0.15. WPF self-test passed 1039 visuals, 100 page transitions, 100 quota renders plus mobile pairing/rotation/revocation/SignalR and journal/idempotency/owner/context/grant checks. Existing global .NET installation unchanged.
- Official materials: https://learn.microsoft.com/aspnet/core/signalr/streaming?view=aspnetcore-10.0 ; https://learn.microsoft.com/dotnet/maui/fundamentals/app-lifecycle?view=net-maui-10.0 ; https://github.com/dotnet/aspnetcore/security/advisories/GHSA-334f-vvp4-7g6p ; https://www.nuget.org/packages/ZXing.Net.Maui.Controls/0.10.4 ; https://www.nuget.org/packages/QRCoder/1.9.0
- No live device, remote TLS/Serve, native camera/UI/secure storage runtime, mobile AI execution, iOS build or store distribution verified. No payment, provider quota use, system network configuration, new Windows installer or release APK signing.

## First physical device connection
1. Log in to Tailscale on PC and own Android device using the same private tailnet; check ACL and HTTPS/MagicDNS configuration.
2. Run the patched YongLink desktop build. Mobile connection -> diagnostic -> confirm actual HTTPS origin and start server. Verify existing Serve mapping is not used by another service. Configure private foreground Tailscale Serve for the displayed loopback URL, never Funnel.
3. Transfer development APK to Android through trusted local USB/file transfer, install only on owned test device (debug signing). Open app. Generate PC QR, scan it or enter origin and invite manually, request registration, then approve on PC.
4. Verify own model/status/quotas, pending request and cancel. Only send a synthetic AI request after user approval. Test network changes, lock/resume, access rotation, revoke, history isolation, and collaboration grant on a safe fixture.
5. Disable mobile server and private proxy when done; revoke device if no longer needed. No production release before real-device security/UX tests.

Final existing Python regression: 106/106 PASS (102.584 seconds). Runtime and APK verification remain development-only.
