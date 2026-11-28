"""Exercise redesigned controls through a real browser on the synthetic entry point."""
from playwright.sync_api import expect

from smoke_http import require


def keyboard_focus(page, target):
    target.focus()
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")
    expect(target).to_be_focused()
    visible = target.evaluate("""el => el.matches(':focus-visible') &&
        parseFloat(getComputedStyle(el).outlineWidth) >= 2""")
    require(visible, "The keyboard focus indicator is missing.")


def check_redesign(page, base):
    for width in (1440, 390):
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(base)
        expect(page.locator(".summary dt")).to_have_count(5)
        expect(page.locator(".weeks li")).to_have_count(12)
        expect(page.locator(".this-week")).to_contain_text("so far")
        expect(page.locator(".weeks")).to_contain_text("No data")
        expect(page.locator(".summary dd").first).to_have_text("12")
        page.locator(".genre-picker summary").click()
        small = page.evaluate("""() => Array.from(document.querySelectorAll(
            'a, button, input:not([type=hidden]), select, summary')).filter(e => e.checkVisibility())
            .filter(e => { const r = e.getBoundingClientRect(); return r.width < 43.95 || r.height < 43.95; })
            .map(e => e.getAttribute('aria-label') || e.textContent.trim() || e.name)""")
        require(not small, f"Undersized controls at {width}px: {small}")
        require(page.evaluate("document.documentElement.scrollWidth === innerWidth"), "Page overflow.")
        page.locator(".genre-picker summary").click()

        toggle = page.get_by_role("link", name="Unplayed share", exact=True)
        keyboard_focus(page, toggle)
        toggle.press("Enter")
        expect(page.locator(".toggle [aria-current]")).to_have_text("Unplayed share")
        bucket = page.locator(".histogram a").first
        keyboard_focus(page, bucket)
        bucket.press("Enter")
        expect(page.locator("tbody .game-title")).to_have_count(3)
        chip = page.locator(".chips a[aria-label]").first
        keyboard_focus(page, chip)
        chip.press("Enter")
        expect(page.locator("tbody .game-title")).to_have_count(12)
        # On narrow screens the sort header becomes visible when reached by keyboard.
        header = page.locator("thead a").nth(2)
        keyboard_focus(page, header)
        require(page.evaluate("document.documentElement.scrollWidth === innerWidth"), "Focused header overflow.")
        header.press("Enter")
        expect(page.locator('th[aria-sort="descending"] a')).to_contain_text("Hours")
        expect(page.locator("tbody .game-title").first).to_have_text("Cinder Circuit")
        page.locator(".signal").filter(has_text="Dormant").click()
        expect(page.locator("tbody .game-title")).to_have_text(["Cinder Circuit"])
        expect(page.locator("tbody .flag")).to_have_text("Dormant")

        page.get_by_role("link", name="Clear all", exact=True).click()
        page.get_by_role("searchbox").fill("103")
        page.get_by_role("button", name="Apply").click()
        expect(page.locator("tbody .game-title")).to_have_text(["Paper Comet"])
        title = page.locator("#play-next h4").inner_text()
        page.get_by_role("link", name="Suggest another").click()
        expect(page.locator("#play-next h4")).not_to_have_text(title)
        expect(page.locator("tbody .game-title")).to_have_text(["Paper Comet"])
        expect(page.locator(".summary dd").first).to_have_text("12")
        if width == 390:
            require(page.locator("tbody tr").first.evaluate("row => getComputedStyle(row).display === 'grid'"),
                    "The phone list did not render as cards.")
        print(f"Redesign {width}px: 44px targets, keyboard focus, sorting, signals, App ID search, "
              "suggestions, history, and full-snapshot counts verified.")
