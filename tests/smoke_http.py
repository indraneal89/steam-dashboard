"""Exercise the Windows entry point via real HTTP without loading the Steam credential."""
import csv
import html
import io
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import requests


PROJECT = Path(__file__).resolve().parents[1]


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def listener_owner(launcher_pid, port):
    result = subprocess.run(["netstat", "-ano"], check=True,
                            stdout=subprocess.PIPE, encoding="ascii", errors="replace")
    listeners = []
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) == 5 and fields[0] == "TCP" and fields[3].upper() == "LISTENING":
            listeners.append((fields[1], int(fields[4])))
    target = f"127.0.0.1:{port}"
    owners = [pid for address, pid in listeners if address == target]
    require(len(owners) == 1, "Expected one Windows listener on the selected loopback port.")
    pid = owners[0]
    if pid != launcher_pid:
        # The Windows venv launcher may run Python in a direct child process.
        query = f'(Get-CimInstance Win32_Process -Filter "ProcessId = {pid}").ParentProcessId'
        parent = subprocess.check_output(["powershell.exe", "-NoProfile", "-Command", query],
                                         text=True, timeout=10).strip()
        require(parent == str(launcher_pid), "The socket owner is unrelated to the test launcher.")
    endpoints = [address for address, owner in listeners if owner == pid]
    require(endpoints == [target], f"Unexpected test-process listeners: {endpoints}")
    return pid


@contextmanager
def running(*mode, local_appdata=None):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    env = {**os.environ, "LOCALAPPDATA": str(local_appdata)} if local_appdata is not None else None
    process = subprocess.Popen([sys.executable, "-B", str(PROJECT / "dashboard.py"),
                                *mode, "--port", str(port)], cwd=PROJECT, env=env,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
    try:
        with requests.Session() as client:
            client.trust_env = False
            deadline = time.monotonic() + 12
            while True:
                if process.poll() is not None:
                    raise RuntimeError("The synthetic Waitress instance exited before serving.")
                try:
                    page = client.get(base + "/", timeout=1)
                    break
                except requests.ConnectionError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError("The synthetic Waitress instance did not start.") from None
                    time.sleep(0.1)
            require(page.status_code == 200, "The landing page failed.")
            server_pid = listener_owner(process.pid, port)
            print(f"Waitress PID {server_pid}: 127.0.0.1:{port} was its only TCP listener.", flush=True)
            yield client, base, page
    finally:
        if process.poll() is None:
            # Terminate the test-owned venv launcher and its Python child together.
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], check=True,
                           stdout=subprocess.DEVNULL)
        process.wait(timeout=8)


def token(page):
    return re.search(r'name="token" value="([a-f0-9]+)"', page.text).group(1)


def main():
    require(os.name == "nt", "This smoke recipe verifies Windows listeners with netstat.")
    with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
        path = Path(directory) / "games.csv"
        with running("--demo") as (client, base, page):
            require("Synthetic demo" in page.text and "Northbound" in page.text, "Demo library missing.")
            css = client.get(base + "/static/library.css", timeout=3)
            require(css.status_code == 200 and "@media" in css.text, "Responsive CSS unavailable.")
            charts_css = client.get(base + "/static/charts.css", timeout=3)
            require(charts_css.status_code == 200 and ".histogram" in charts_css.text, "Chart CSS unavailable.")
            selected = client.get(base + "/", params={"q": "comet", "status": "played", "sort": "hours"},
                                  timeout=3)
            overview, table = selected.text.split("<tbody>", 1)
            require("Paper Comet" in table and "Northbound" not in table, "Table filters failed.")
            require("Northbound" in overview and 'class="histogram"' in overview and "87.5%" in overview
                    and "33.3%" in overview and "22.9 h" in overview, "Library-wide charts or totals failed.")
            require("1 of 12 titles" in selected.text and "1 min" in selected.text, "Minutes or count incorrect.")
            link = html.unescape(re.search(r'href="([^"]*export\.csv[^"]*)"', selected.text).group(1))
            download = client.get(base + link, timeout=3)
            require(download.status_code == 200 and "attachment" in download.headers["Content-Disposition"],
                    "Export download failed.")
            rows = list(csv.reader(io.StringIO(download.content.decode("utf-8-sig"))))
            require(len(rows) == 2 and rows[0] == ["appid", "title", "playtime_status", "minutes", "hours",
                                                   "last_played", "minutes_2weeks"] and
                    rows[1][:5] == ["103", "Paper Comet", "played", "1", "0.02"] and rows[1][6] == "0",
                    "Filtered CSV mismatch.")
            path.write_bytes(download.content)
            genres = [("genre","g:adventure"), ("genre","g:indie"), ("status","zero"), ("sort","title_desc")]
            enriched = client.get(base + "/", params=genres, timeout=3)
            summary, table = enriched.text.split("<tbody>", 1)
            require("8 of 12" in summary and "2 of 3 with known playtime" in summary
                    and "66.7% unplayed" in summary and "Library by genre" in summary
                    and 'aria-label="Indie: 1 unknown"' in summary, "Library-wide genre breakdown failed.")
            require("Quiet Harbor" in table and "Lantern Ferry" in table and "Amber Relay" in table
                    and "Where Maps End" not in table, "Multi-genre selection failed.")
            href = html.unescape(re.search(r'href="([^"]*export\.csv[^"]*)"', enriched.text).group(1))
            exported = client.get(base + href, timeout=3).content.decode("utf-8-sig")
            require([r[1] for r in list(csv.reader(io.StringIO(exported)))[1:]]
                    == ["Quiet Harbor","Lantern Ferry","Amber Relay"], "Genre-filtered CSV mismatch.")
            css = client.get(base + "/static/genres.css", timeout=3)
            require(css.status_code == 200 and ".genre-bars" in css.text, "Genre CSS unavailable.")
            rejected = client.post(base + "/refresh", headers={"Origin": "https://untrusted.invalid"},
                                   data={"token": token(page)}, timeout=3)
            require(rejected.status_code == 403, "Foreign-origin refresh was accepted.")
            success = client.post(base + "/refresh", headers={"Origin": base},
                                  data={"token": token(page), "status": "zero"}, timeout=3)
            refreshed_table = success.text.split("<tbody>", 1)[1]
            require(success.history[0].status_code == 303 and "Quiet Harbor" in refreshed_table
                    and "Paper Comet" not in refreshed_table, "Refresh lost filter state.")
            require(client.get(base, headers={"Host": "untrusted.invalid"}, timeout=3).status_code == 400,
                    "Untrusted host accepted.")
            print("Demo HTTP passed: playtime and genre charts, multi-genre table and CSV, refresh, and origin/host checks.", flush=True)
        with running("--csv", str(path), local_appdata=directory) as (client, base, page):
            require("Local CSV" in page.text and "1 of 1 titles" in page.text and "Paper Comet" in page.text,
                    "CSV fallback did not load the downloaded selection.")
            path.write_text("unusable header\n", encoding="utf-8")
            # The real entry point debounces repeated refreshes for ten seconds.
            time.sleep(10.1)
            failed = client.post(base + "/refresh", headers={"Origin": base},
                                 data={"token": token(page)}, timeout=3)
            deadline = time.monotonic() + 5
            while "Could not read this CSV" not in failed.text and time.monotonic() < deadline:
                time.sleep(.05)
                failed = client.get(base, timeout=3)
            require("Stale" in failed.text and "Could not read this CSV" in failed.text
                    and "Paper Comet" in failed.text, "Failed refresh did not retain the snapshot.")
            print("CSV HTTP passed: imported the export and retained the last snapshot after a failed refresh.",
                  flush=True)
    print("Synthetic processes stopped. Smoke passed.")


if __name__ == "__main__":
    main()
