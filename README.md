# SteamDashboard

A read-only Steam library dashboard for Windows. It runs Flask under Waitress and listens on IPv4 loopback. The default local address is `http://127.0.0.1:8765`. The desktop must be awake while using it from another device.

## Run the synthetic demo

Use PowerShell in the project directory with Python 3.10 or newer. For a fresh install, create the project environment and install its dependencies.

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

```powershell
.\.venv\Scripts\python.exe dashboard.py --demo
```

Open the local address in your browser. The demo uses twelve synthetic games with fixed Store genres and lookup states entirely in memory. The **Apply** button searches, filters, and sorts. **Export CSV** downloads the full filtered selection in its current order, across all pages. Stop the manual server with Ctrl+C. If the default port is occupied, add `--port 8766` and use that port in the browser and any Serve target.

## Use your own library

1. Sign in to Windows as the account that will run the dashboard. On that computer, open **Credential Manager → Windows Credentials → Add a generic credential**. Enter `SteamDashboard/SteamWebAPI` for the address, a descriptive username such as `SteamDashboard`, and your Steam Web API user key in the password field. The app reads that exact Generic Credential at refresh time. Keep the key out of chat, source, command arguments, environment files, browser forms, and logs.
2. Set your **SteamID64**, a nonsecret 17-digit account identifier, in the current PowerShell session and start the app.

   ```powershell
   $env:STEAM_ID64 = Read-Host 'SteamID64'
   .\.venv\Scripts\python.exe dashboard.py
   ```

3. Open the local page with your existing Steam privacy settings. Compare the returned count and a few familiar games with the Steam client. Valve's `GetOwnedGames` supplies visible owned titles. Played free games are excluded by default. The result can also depend on game-detail visibility. A structurally valid reply cannot establish full coverage. If coverage is insufficient, use the CSV option below.

The Steam request goes directly to `api.steampowered.com` over HTTPS. It carries the user key in the `x-webapi-key` header, with redirects disabled. For rotation, replace the saved credential after rotating the key at Steam, then use **Refresh**. The browser never needs the key. [Valve method](https://partner.steamgames.com/doc/webapi/IPlayerService#GetOwnedGames) · [Authentication](https://partner.steamgames.com/doc/webapi_overview/auth)

## Playtime, refresh, and CSV

The overview summarizes the full snapshot, including when the table is filtered. The ring counts all available titles by status. The ranked bars show up to ten games with positive recorded hours. The duration histogram opens the corresponding game list. Recently played ranks two-week activity. Top titles show their share of known lifetime playtime. Unknown minutes are excluded from hours and shares. Partial and stale snapshots are labeled on the page.

- **Unplayed** means zero recorded lifetime minutes. **Played** includes a single minute. **Unknown** means Steam omitted playtime or returned an invalid value. Sorting uses minutes, with unknowns last in either direction.
- A validated live snapshot is saved under `%LOCALAPPDATA%\SteamDashboard\library-<SteamID64>.json`. Page requests reuse it for 15 minutes. Refresh can fetch sooner, with a 10-second debounce. Requests use 3-second connection and 8-second read timeouts. Transient failures get at most two retries. After a failed attempt, refresh waits at least one minute and honors any longer Steam rate-limit delay.
- A failed refresh shows a warning and retains the last successful snapshot and timestamp. Without a previous snapshot, verifiable rows from a partial reply appear as a labeled preview. A partial download has a distinct filename. An unavailable library with no usable rows cannot be exported.
- CSV exports `appid,title,playtime_status,minutes,hours,last_played,minutes_2weeks`. Last played uses ISO 8601 UTC and missing activity stays blank. Legacy five-column files remain importable. Status values are `zero`, `played`, and `unknown`. Missing numbers stay blank. Export escapes spreadsheet-formula prefixes and quotes commas, quotes, and line breaks. The file contains game data only.
- For offline use, pass a local CSV in this format. Use an earlier export or supply the same columns from your own records. The app reads the file, recomputes hours from minutes, and checks the status. CSV mode operates separately from the live cache and credential. Refresh rereads the file.

  ```powershell
  .\.venv\Scripts\python.exe dashboard.py --csv 'C:\path\to\steam-games.csv'
  ```

## Steam Store genres

Live mode looks up public Steam Store genres in a background worker. Requests send one numeric App ID and the English locale. A separate SQLite cache in `%LOCALAPPDATA%\SteamDashboard\store-genres.sqlite3` retains genres for 30 days and retries unavailable listings after a day. The worker permits one lookup at a time, at least two seconds apart, with a persistent budget of 1,500 lookups per local calendar day shared across instances. The whole library can queue. Unplayed games are checked first, followed by played games from most to least time, then unknown playtime. Temporary failures keep a previous good record and honor Store backoff. Reopen the page or use **Reload coverage** to see completed lookups. CSV mode uses cached genres offline and demo mode uses fixed fixtures.

**Genres** matches any selected label and combines with title search and playtime status. **Uncategorized** means the Store returned a listing without genres. Pending and unavailable lookups have their own filters. **Library by genre** counts played, unplayed, and unknown-playtime titles for each listed Store genre across the snapshot. A title contributes once to every genre it belongs to. The unplayed percentage uses only titles with known minutes and is unavailable when all playtime is unknown. Select a colored segment or its count label to drill into that genre and playtime state with the current title search and sort. **Reload coverage** shows background lookup progress on the usual Store cache and retry schedule. CSV uses the same filters and the seven game-data columns.

## Private phone and laptop access

Set up remote access only after checking the local page. The app has no LAN binding option. Tailscale Serve provides HTTPS and the tailnet access policy controls remote access. Other processes on the same computer can reach its local listener.

1. Inspect `tailscale serve status`, `tailscale funnel status`, and the effective tailnet access policy. Identify the actual full `.ts.net` hostname. Preserve all existing routes. Choose a dedicated unused HTTPS port (8443 is an example) with access limited to your approved devices. Grants are additive, so check existing broad grants as well. If this restriction cannot be verified, keep using localhost.
2. Start the dashboard with its exact private browser origin, substituting the hostname and port you verified. For a fixture-only rehearsal, append `--demo` to the command.

   ```powershell
   .\.venv\Scripts\python.exe dashboard.py --tailnet-origin 'https://YOUR-NODE.YOUR-TAILNET.ts.net:8443'
   ```

3. If the verified port is 8443, the private Serve configuration is shown below. Run it in another terminal only when ready to enable access. Use the URL printed by Serve. Keep Funnel off and leave LAN firewall and router ports closed.

   ```powershell
   tailscale serve --bg --https=8443 http://127.0.0.1:8765
   ```

4. On each approved phone and laptop, test the HTTPS page, a title search, refresh, and CSV download. Check that an unauthorized tailnet device and a LAN-only device cannot reach the dashboard. Recheck any previously configured service. To remove only this dedicated route, use `tailscale serve --https=8443 off` with the port actually selected. [Serve CLI](https://tailscale.com/docs/reference/tailscale-cli/serve) · [Access grants](https://tailscale.com/docs/features/access-control/grants)

For optional auto-start, configure a Task Scheduler **At log on** trigger for the same Windows user after manual testing. Use the absolute project venv Python path as the program, the absolute `dashboard.py` path and nonsecret `--steamid` as arguments, and the project directory as **Start in**. Include the exact `--tailnet-origin` if using Serve. Test it after sign-in. Pre-login startup would need a separate runtime identity, its own credential setup, and a separate test. To roll back, stop the app and remove only its own task and dedicated Serve route if you created them.

## Verify on Windows

From the project folder:

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -B tests\smoke_http.py
```

For the optional real-browser dashboard regressions, install Playwright in the project environment and run `.\.venv\Scripts\python.exe -B tests\smoke_refresh_edge.py`. It uses the installed Edge browser, a temporary profile, and demo data to exercise mouse and keyboard submissions and filtered CSV downloads. It checks genre drilldowns, dashboard filters and suggestions, keyboard focus, and touch-target dimensions at desktop and phone widths.

The tests mock Credential Manager and Steam. The HTTP smoke launches the actual entry point on temporary loopback ports in demo and CSV modes. It checks the Windows listener owner, exercises web filters, export, refresh protection, and stale-data recovery, then stops its processes. Live Steam visibility and access from physical tailnet devices require the separate checks above.

The first library load waits for a result. Later refreshes show the saved snapshot immediately and recheck the page every three seconds while syncing.

Search by title or numeric App ID prefix, sort with the column links, and remove individual filter chips. The list shows 100 games per page. CSV downloads include every matching game. Phone layouts use a card per game.

Backlog signals link to games with zero recorded minutes, short sessions abandoned over a year ago, and games with at least 20 hours last played over 182 days ago. Play next rotates daily among up to ten unplayed games whose Store genres you have played most.

Genre bars show the composition within each genre. Switch between most titles and highest unplayed share, or expand the list beyond the first eight genres.

### Weekly play history

After a successful live sync the refresh worker stores known lifetime minutes in a per-account SQLite file named `history-<SteamID64>.sqlite3` under the dashboard's local application data directory. It keeps 400 local calendar days. The first observation of an app is its baseline. A later positive difference belongs to the week of the later observation, even when play may have occurred during a gap. Decreases contribute zero. Weeks without comparable samples show “No data” and are excluded from the average. Tiles compare to the earliest prior sample within 60 days.

Failed syncs and partial previews never enter history. Empty or all-unknown results and newly hidden previously known playtimes are skipped. When the visible library shrinks, history waits for the reduced membership to recur on a later day. A skipped day remains a gap. CSV mode has no history; the demo uses in-memory fixtures.
