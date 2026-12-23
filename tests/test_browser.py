"""Checks the browser driver against a real (hidden) Chrome and the made-up shop in shop_site.py. No model needed.

    python -I tests\\test_browser.py          (from the app's folder)
"""
import os
import re
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import browser  # noqa: E402
from shop_site import Site  # noqa: E402

FAILED = []


def expect(label, ok, saw=""):
    print(("ok   " if ok else "FAIL ") + label + ("" if ok else f"\n       SAW: {str(saw)[:500]}"))
    if not ok:
        FAILED.append(label)


def number_of(text, pattern):
    """The [n] of the first listed thing whose line matches."""
    for line in text.splitlines():
        m = re.match(r"\[(\d+)\] (.*)", line)
        if m and re.search(pattern, m.group(2)):
            return int(m.group(1))
    return None


def main():
    site = Site()
    profile = tempfile.mkdtemp(prefix="studio-chrome-")
    b = browser.Browser("private", headless=True, profile=profile)
    try:
        page = b.open(site.base + "/")
        expect("1. opens a page and reports its title and address", "Page title: Widget Shop" in page and site.base in page, page[:300])
        expect("1. reads the text on the page", "We sell widgets in six colours" in page, page[:600])
        expect("1. hidden text is not reported", site.secret not in page, page)
        expect("1. lists links, the text box, buttons, the dropdown and the checkbox with numbers",
               all(number_of(page, p) for p in (r'^link "All widgets"', r'^text box "Search widgets" \(empty\)', r'^button "Search"',
                                                r'^dropdown .*now "Newest".*"Cheapest"', r'^checkbox .*\(off\)')), page)
        expect("1. says there is more below", "more below" in page, page[:400])

        after = b.click(number_of(page, r'^button "Show today\'s code"'))
        expect("2. a click on a button changes the page and the new text is returned", site.secret in after, after[:800])

        after = b.type(number_of(after, r"^dropdown"), "cheapest")
        expect("3. choosing in a dropdown by its words", "Sorted by: Cheapest" in after and 'now "Cheapest"' in after, after[:900])

        after = b.click(number_of(after, r"^checkbox"))
        expect("4. ticking a checkbox", "Subscribed" in after and "Not subscribed" not in after and "(ON)" in after, after[:900])

        after = b.click(number_of(after, r'^button "Opening hours"'))
        expect("5. a pop-up message does not hang the browser and is reported", "Shop closes at 9pm" in after and "closed with OK" in after, after[:500])

        after = b.type(number_of(after, r'^text box "Search widgets"'), "blue", press_enter=True)
        expect("6. typing in a text box and pressing Enter submits the search", "Results for \"blue\"" in after and site.searches == ["blue"],
               (site.searches, after[:400]))

        after = b.click(number_of(after, r'^link "Blue widget"'))
        expect("7. following a link shows the product and its price", f"${site.prices['Blue']}" in after and "/product/blue" in after, after[:500])

        after = b.back()
        expect("8. back returns to the results", "Results for" in after, after[:300])

        page = b.open(site.base + "/")
        found = b.find("warehouse")
        expect("9. find locates a link far down the page by its words", bool(number_of(found, r'^link "Warehouse details"')), found)
        bottom = b.scroll("bottom")
        expect("9. scrolling to the bottom shows the footer and says it is the end", "the warehouse is in Lincoln" in bottom and "end of the page" in bottom, bottom[:500])
        after = b.click(number_of(bottom, r'^link "Warehouse details"'))
        expect("9. a link that needed scrolling can be clicked", "Dock 4" in after, after[:300])

        page = b.open(site.base + "/")
        after = b.click(number_of(page, r'^link "About us"'))
        expect("10. a link that opens a new tab is followed into that tab", "Founded in 1987" in after and "new tab" in after, after[:400])
        tabs = b.tabs()
        expect("10. both tabs are listed and the working one is marked", tabs.count("127.0.0.1") >= 2 and "<- the tab you are working in" in tabs, tabs)
        first = next(i for i, line in enumerate(tabs.splitlines()) if "Widget Shop" in line)
        after = b.use_tab(first)
        expect("10. switching back to the first tab", "Page title: Widget Shop" in after, after[:200])

        stale = None
        try:
            b.click(9999)
        except browser.BrowserError as exc:
            stale = str(exc)
        expect("11. a number that is not on the page gets a plain explanation and the current page", stale and "not on the page any more" in stale and "Widget Shop" in stale, stale)

        refused = None
        try:
            b.open("file:///C:/Windows/win.ini")
        except browser.BrowserError as exc:
            refused = str(exc)
        expect("12. only web addresses can be opened (a file address is refused)", bool(refused) and "http" in refused, refused)

        shot = b.screenshot()
        expect("13. a picture of the page is a JPEG of a sensible size", shot[:3] == b"\xff\xd8\xff" and 8_000 < len(shot) < 900_000, len(shot))

        page = b.open(site.base + "/product/green")
        after = b.type(number_of(page, r'^text box "How many\?'), "3")
        after = b.click(number_of(after, r'^button "Order now"'))
        expect("14. typing replaces what was in the box (1 -> 3) and the form is sent", site.orders == [("Green", "3")] and "Order placed" in after, site.orders)

        # 2026-12-22: Brave Search, Hugging Face and GitHub came back with little or no text. Their content sits in
        # wrappers styled display: contents, and the reader threw those away as "not visible" with everything in them.
        page = b.open(site.base + "/wrapped")
        expect("16. text inside display: contents wrappers is read", "Every widget on this page sits inside a wrapper" in page, page[:700])
        expect("16. a link and a button inside such wrappers are listed",
               bool(number_of(page, r'^link "Wrapped warehouse link"')) and bool(number_of(page, r'^button "Wrapped button"')), page)
        expect("16. what is hidden inside such a wrapper stays unreported (display none, visibility hidden, a hidden wrapper, a closed box)",
               site.secret not in page, page)
        link = number_of(page, r'^link "Wrapped warehouse link"')
        after = b.click(link) if link else ""
        expect("16. a link inside such wrappers can be clicked", "Dock 4" in after, after[:300])

        b.close()
        page = b.open(site.base + "/account")
        expect("15. after the connection is dropped, the next open reconnects to the same browser", "test-user-7" in page, page[:300])
        expect("15. the page text never includes the hidden form field", "hidden" not in page.lower(), page)
    finally:
        b.close(quit_browser=True)
        site.stop()
        shutil.rmtree(profile, ignore_errors=True)
    print(f"\n{'ALL PASSED' if not FAILED else str(len(FAILED)) + ' FAILED'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
