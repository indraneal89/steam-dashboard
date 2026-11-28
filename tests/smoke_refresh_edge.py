"""Optional Windows browser regression. Install playwright in the project venv; uses installed Edge."""
import csv
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from browser_genre_checks import check_genre_chart
from browser_redesign_checks import check_redesign
from smoke_http import require, running


EXPECTED = ["Quiet Harbor", "Lantern Ferry", "Amber Relay"]


def check_view(page):
    rows = page.locator("tbody th[scope=row]")
    expect(rows).to_have_count(3)
    titles = rows.evaluate_all("(rows) => rows.map(row => row.querySelector('.game-title').textContent.trim())")
    require(titles == EXPECTED, "The filtered game order changed.")
    query = parse_qs(urlsplit(page.url).query)
    require(query.get("status") == ["zero"] and query.get("sort") == ["title_desc"]
            and set(query.get("genre", [])) == {"g:adventure", "g:indie"}, "Filter URL changed.")


def main():
    with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
        temp = Path(directory)
        with running("--demo") as (_, base, _), sync_playwright() as playwright:
            with playwright.chromium.launch_persistent_context(
                    str(temp / "profile"), channel="msedge", headless=True, accept_downloads=True,
                    downloads_path=str(temp / "downloads"),
                    args=["--disable-background-networking", "--no-proxy-server",
                          "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1"]) as browser:
                page = browser.new_page()
                page.set_default_timeout(8000)
                page.goto(base)
                page.locator(".filters select[name=status]").select_option("zero")
                page.locator(".filters select[name=sort]").select_option("title_desc")
                page.locator(".genre-picker summary").click()
                for name in ("g:adventure", "g:indie"):
                    page.locator(f'.genre-picker input[value="{name}"]').check()
                page.get_by_role("button", name="Apply", exact=True).click()
                check_view(page)

                button = page.get_by_role("button", name="Refresh", exact=True)
                for activation in ("click", "Enter"):
                    with page.expect_response(lambda r: r.url == base + "/refresh"
                                              and r.request.method == "POST") as submitted:
                        if activation == "click":
                            button.click()
                        else:
                            button.focus()
                            page.keyboard.press("Enter")
                    response = submitted.value
                    origin = response.request.header_value("origin")
                    print(f"Edge {activation}: POST /refresh returned {response.status}, Origin={origin}", flush=True)
                    require(response.status == 303 and origin == base, "Expected a genuine same-origin redirect.")
                    expect(button).to_be_visible()
                    check_view(page)

                with page.expect_download() as result:
                    page.get_by_role("link", name="Export CSV").click()
                path = temp / "filtered.csv"
                result.value.save_as(path)
                with path.open(encoding="utf-8-sig", newline="") as source:
                    rows = list(csv.reader(source))
                require(rows[0] == ["appid", "title", "playtime_status", "minutes", "hours", "last_played", "minutes_2weeks"]
                        and [row[1] for row in rows[1:]] == EXPECTED, "Browser CSV download differs from the table.")
                print("Both browser submissions retained the filters and the downloaded CSV matched all three rows.")
                check_genre_chart(page, base, temp)
                check_redesign(page, base)


if __name__ == "__main__":
    main()
