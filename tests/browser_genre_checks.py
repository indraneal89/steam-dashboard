"""Browser checks for the genre chart using the existing local demo and an isolated Edge page."""
import csv
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect

from smoke_http import require


# The demo uses explicit title order under the descending title sort.
SEGMENTS = [
    ("Indie", "played", ["Paper Comet"]),
    ("Indie", "zero", ["Quiet Harbor", "Amber Relay"]),
    ("Indie", "unknown", ["Signal Garden"]),
    ("Action", "played", ["Paper Comet", "Cinder Circuit"]),
    ("Action", "zero", ["Amber Relay"]),
    ("Adventure", "played", ["Northbound"]),
    ("Adventure", "zero", ["Quiet Harbor", "Lantern Ferry"]),
    ("Simulation", "played", ["Tidal Almanac", "Northbound"]),
    ("Strategy", "played", ["Tidal Almanac"]),
]


def check_drilldown(page, base, directory, segment, activation, search=""):
    genre, status, expected = segment
    page.goto(base + "/?sort=title_desc&q=" + search)
    status_label = "unplayed" if status == "zero" else status
    chart_label = f"{genre}, {status_label}, {len(expected)} " + ("title" if len(expected) == 1 else "titles")
    link = page.get_by_role("link", name=chart_label, exact=True)
    if activation == "keyboard":
        link.focus()
        page.keyboard.press("Enter")
    else:
        link.locator(".stack-strip").click()
    # Keyboard activation can return before the browser commits its GET navigation.
    page.wait_for_url(lambda url: urlsplit(url).fragment == "game-list")
    expected = [name for name in expected if search.casefold() in name.casefold()]
    parsed = urlsplit(page.url)
    query = parse_qs(parsed.query)
    require(query.get("genre") == ["g:" + genre.casefold()] and query.get("status") == [status]
            and query.get("sort") == ["title_desc"] and query.get("q", [""]) == [search]
            and parsed.fragment == "game-list", f"Unexpected {genre}/{status} drilldown: {page.url}")
    rows = page.locator("tbody th[scope=row]")
    expect(rows).to_have_count(len(expected))
    names = rows.evaluate_all("(rows) => rows.map(row => row.firstChild.textContent.trim())")
    require(names == expected, "Segment titles or sort order differed.")
    with page.expect_download() as result:
        page.get_by_role("link", name="Export CSV").click()
    path = directory / "segment.csv"
    result.value.save_as(path)
    with path.open(encoding="utf-8-sig", newline="") as source:
        exported = list(csv.DictReader(source))
    require([(r["title"], r["playtime_status"]) for r in exported] == [(n, status) for n in expected],
            "Segment CSV differs from the displayed filtered titles.")


def check_genre_chart(page, base, directory):
    for width in (1200, 390, 320):
        page.set_viewport_size({"width": width, "height": 850})
        page.goto(base + "/?sort=title_desc")
        rows = page.locator(".genre-row")
        expect(rows).to_have_count(5)
        indie = rows.first
        expect(indie.locator("h4")).to_have_text("Indie 4 titles")
        expect(indie.locator(".genre-rate")).to_contain_text("66.7% unplayed")
        expect(indie.locator(".genre-rate")).to_contain_text("2 of 3 with known playtime")
        require(indie.locator(".segment-count").all_text_contents() == ["1", "2", "1"], "Missing exact counts.")
        fits = page.evaluate("""() => document.documentElement.scrollWidth <= innerWidth &&
            [...document.querySelectorAll('.genre-stack')].every(svg => {
              const bounds = svg.getBoundingClientRect();
              return [...svg.querySelectorAll('text')].every(label => {
                const r = label.getBoundingClientRect();
                return r.width > 0 && r.left >= bounds.left && r.right <= bounds.right + 1 &&
                       r.bottom <= bounds.bottom + 1;
              });
            })""")
        require(fits, f"Genre layout or SVG labels overflowed at {width}px.")
        links = page.locator(".genre-stack a")
        expect(links).to_have_count(len(SEGMENTS))
        links.first.focus()
        page.keyboard.press("Shift+Tab")
        for i in range(len(SEGMENTS)):
            page.keyboard.press("Tab")
            expect(links.nth(i)).to_be_focused()
        if width == 1200:
            for i, segment in enumerate(SEGMENTS):
                check_drilldown(page, base, directory, segment, "keyboard" if i % 2 == 0 else "mouse")
        else:
            check_drilldown(page, base, directory, SEGMENTS[1], "mouse", search="harbor")
            check_drilldown(page, base, directory, SEGMENTS[2], "keyboard")
        print(f"Genre chart {width}px: labels fit, all nine segments keyboard reachable, filtered CSV verified.")
