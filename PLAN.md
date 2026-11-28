# SteamDashboard implementation plan

## Goal
Build a read-only, local Steam library dashboard on the host desktop. View Steam-owned games and lifetime hours from desktop, phone or laptop over private Tailscale HTTPS. Use the official Steam Web API, not a custom Steam collection or an MCP. This file is the plan; no code or deployment is part of this step.

## 1. Build and test the local app
- Use Flask with server-rendered HTML and Waitress on Windows. Bind to `127.0.0.1:8765` if free. Disable debug mode. Start manually first and use a project virtual environment.
- Show app ID, title, lifetime hours, and playtime status. Classify the raw minutes before rounding: 0 means no recorded playtime, positive means played, and missing or invalid means unknown. Never infer completion. Provide title search, status filters, and sorting by title or hours.
- Export the filtered list as CSV: app ID, title, playtime status, minutes and hours. Leave unknown numbers blank and guard against spreadsheet formulas in titles. Do not export account identifiers, authorization headers, or credentials.
- Test against synthetic data first, including positive values under one hour, unknown and zero values, search, sorting and CSV.

## 2. Connect Steam and configure the key privately
- Put SteamID64 in local non-secret configuration. The owner enters the key in Windows Credential Manager as a Generic Credential named `SteamDashboard/SteamWebAPI`. Read it only at refresh time under the same Windows user that saved it. No browser form, plaintext environment file, chat, source, command-line argument, or logging for the key. Never capture or print it in a diagnostic. For rotation, replace the credential and test one refresh.
- Call Valve's `IPlayerService/GetOwnedGames/v1/` over HTTPS on `api.steampowered.com` with `include_appinfo=true`. Send the API key in the `x-webapi-key` header; do not follow redirects. Don't include played free titles by default if the view is meant to show owned games. Set bounded timeouts and retry only transient errors with backoff and rate-limit awareness. Do not expose raw upstream errors or response headers.
- Keep the last successful normalized snapshot outside the repository in the user's local application data. Show the sync time and stale state. Cache for 15 minutes and provide a manual refresh with debounce and same-origin/CSRF protection. Fail clearly for missing credentials, authorization errors, an ambiguous empty response, or a detectable partial result. Do not replace a good snapshot with those results; a structurally valid response is not proof of full account coverage.
- Do one live refresh under the actual Windows user with Steam privacy unchanged. Compare game count and several known playtimes against the Steam client; document exclusions or mismatches. If the API can't see enough data, retain CSV import as a fallback rather than automatically making the profile public.

## 3. Verify and enable private access
- Check existing Tailscale Serve routes and effective tailnet policy before making any change. Preserve other services. Use a dedicated unused HTTPS port (candidate: 8443) on the host Tailscale hostname if supported and available. Tailscale Serve proxies to loopback; keep Funnel off, open no public/LAN listener or router port, and verify that broader grants do not expose the dashboard to unintended identities or devices.
- Verify local use first. From authorized phone and laptop clients, exercise HTTPS, search, refresh, and CSV download. Verify unauthorized tailnet and LAN-only clients cannot reach it. Check that any existing routes still works. If restricted access cannot be verified, leave the app on loopback and report why.
- After successful manual operation, use Task Scheduler at the owner's Windows sign-in if automatic startup is wanted. Test startup and credential access under that identity; the app won't be available immediately after reboot until sign-in. Treat pre-login service setup as a separate change.
- Rollback: stop the dashboard and remove only its own Serve route or scheduled task if added; leave other services and existing credentials untouched unless the owner explicitly requests removal.

## References
- [Valve: GetOwnedGames](https://partner.steamgames.com/doc/webapi/IPlayerService#GetOwnedGames) and [API key authentication](https://partner.steamgames.com/doc/webapi_overview/auth)
- [Flask: Waitress deployment](https://flask.palletsprojects.com/en/stable/deploying/waitress/)
- [Tailscale Serve](https://tailscale.com/docs/reference/tailscale-cli/serve) and [access grants](https://tailscale.com/docs/features/access-control/grants)


## 4. Enrich with Steam Store genres

- Join each visible library row to public Steam Store metadata by numeric App ID. Start with genre, not custom Steam collections, community tags, or an external taxonomy. Steam's app-details endpoint is public and undocumented; only send the App ID and locale. Never send SteamID64, the Steam Web API key, cookies, or any playtime to this endpoint. Keep the Store client separate from authenticated Valve requests.
- Queue the visible library and fetch one App ID at a time with bounded timeouts and rate-limit backoff. Enforce a shared daily budget of 1,500 attempts, with at least two seconds between requests. Prioritize unplayed games, then played games by decreasing playtime, then titles with unknown playtime. Use a local per-App-ID cache outside the repo; refresh positives infrequently, retry unavailable metadata later, and never discard a good record on transient failure. Don’t hold the page or library refresh open on Store requests. Demo and tests use fixtures and make no Store calls.
- Display metadata coverage and distinguish pending or unavailable metadata. Expose a multi-label genre filter and an Uncategorized option. Show titles per Store genre as a stacked bar of played, unplayed, and unknown playtime. Report each genre total and its unplayed share among titles with known minutes. Each nonempty segment opens its corresponding filtered game list. A game can appear in multiple bars. Label counts accordingly, do not imply a partition, and distinguish the full visible library from the filtered table.
- Keep playtime filters, search, sorting, graph logic, and game-only export working. Validate known, multiple, missing and delisted genres; partial data; cache hits and expiry; throttling; and no key or account identifier in metadata requests. Smoke-test localhost on an unused port; leave the running dashboard and Tailscale unchanged until verified. After implementation, run separate desktop and phone-width browser usability tests.
- Source: [Steam Store App Details example](https://store.steampowered.com/api/appdetails?appids=620). Treat upstream schema and availability as optional, not core library requirements.
