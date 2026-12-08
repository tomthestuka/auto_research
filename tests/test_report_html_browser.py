"""report.html in a browser: an open popover lies inside the window, beside its value (module report_polish,
row P3; main's rulings D6, D10).

The page is production's (``render_html`` over receipts minted through ``guard_toolkit_call``, the
``tests.test_value_boxes`` unit); the browser is Playwright's Chromium (``tests/ui_e2e.py``), skipped,
naming why, without it. At 1440 and 1024 px wide a value's popover opens beside its value, above or
below; under 640 px it is a sheet along the window's bottom; the full chain it leads to is a panel inside
the window; the keyboard opens each (focus on its close button) and Esc closes each (focus back on the
value).
"""

from pathlib import Path

import pytest

from tests.ui_e2e import browser  # noqa: F401 - the shared Chromium fixture

pytestmark = pytest.mark.slow

WIDTHS = ((1440, 900), (1024, 768), (390, 844))


@pytest.fixture(scope="module")
def page_file(tmp_path_factory) -> Path:
    """A report with values from its first line to its last (built before the browser opens: an open
    sync Playwright stops asyncio.run on this thread)."""
    from auto_research.provenance import ScopedLookup
    from auto_research.report.html import render_html
    from auto_research.schemas.review import ReviewerReport, ReviewerSection
    from tests.fixtures.reach import close_openers
    from tests.test_value_boxes import FIT_ROLES, RECORD, _fit, _Unit

    tmp = tmp_path_factory.mktemp("report_browser")
    unit = _Unit(tmp)
    try:
        unit.backend.returns["fit"] = FIT_ROLES
        unit.backend.answers["fit"] = _fit
        r1 = unit.call("fit", {"src": RECORD}).handle
    finally:
        close_openers()
    value = f"{{{{{r1}#/fit/kT}}}}"
    filler = " ".join(["The fit describes the spectrum across the band."] * 6)
    report = ReviewerReport(
        accepted=True, rationale=f"r {{{{{r1}}}}}.", title="Popover placement",
        abstract=f"kT = {value} keV. {filler} The last value of the line, kT = {value}.",
        sections=[ReviewerSection(heading=f"Part {k}", body=f"{filler}\n\n{filler} kT = {value} keV.") for k in range(4)],
        key_findings=[f"kT is {value} keV."])
    lookup = ScopedLookup(unit.store, own_source="rev", admitted=[r1])
    result = render_html(report, lookup, tmp / "report", run_id="run1", ledger=None)
    assert result.problems == [] and result.errors == [], (result.problems, result.errors)
    return result.html_path


def _inside(box: dict, width: int, height: int) -> bool:
    return box["x"] >= -0.5 and box["y"] >= -0.5 and box["x"] + box["width"] <= width + 0.5 \
        and box["y"] + box["height"] <= height + 0.5


@pytest.mark.xfail(strict=True, reason="report_polish P3: popovers placed beside their value, inside the window")
@pytest.mark.parametrize("width,height", WIDTHS)
def test_an_open_popover_lies_inside_the_window_beside_its_value(page_file, browser, width, height):  # noqa: F811
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()
    try:
        page.goto(page_file.as_uri())
        boxes = page.locator("main button.num.box")
        for which in (0, boxes.count() - 1):  # the first value, and the last one, scrolled to the window's bottom
            box = boxes.nth(which)
            box.scroll_into_view_if_needed()
            if which:
                page.evaluate("b => window.scrollBy(0, b.getBoundingClientRect().bottom - innerHeight + 6)",
                              box.element_handle())
            box.focus()
            page.keyboard.press("Enter")
            opened = page.locator("[popover]:popover-open")
            # The popover's toggle event, which places it and moves focus, comes after the key press.
            page.wait_for_function("() => document.activeElement.classList.contains('close') && "
                                   "!!document.activeElement.closest('[popover]:popover-open')", timeout=3000)
            assert opened.count() == 1, f"value {which}: one popover opens"
            placed = opened.bounding_box()
            assert _inside(placed, width, height), (which, placed)
            at = box.bounding_box()
            if width >= 640:  # beside its value: just below it or just above it, never over it
                below = placed["y"] - (at["y"] + at["height"])
                above = at["y"] - (placed["y"] + placed["height"])
                assert 0 <= below <= 12 or 0 <= above <= 12, (placed, at)
            else:  # a sheet along the window's bottom
                assert abs(placed["y"] + placed["height"] - height) <= 1 and placed["x"] <= 0.5 \
                    and placed["width"] >= width - 1, placed
            # The full chain, one click further, is a panel inside the window too.
            more = opened.locator("button.more")
            more.focus()
            page.keyboard.press("Enter")
            chain = page.locator("[popover]:popover-open")
            page.wait_for_function("() => document.querySelectorAll('[popover]:popover-open').length === 2 && "
                                   "document.activeElement.closest('[popover]:popover-open') !== null", timeout=3000)
            assert chain.count() == 2
            assert all(_inside(chain.nth(k).bounding_box(), width, height) for k in range(2))
            page.keyboard.press("Escape")
            page.keyboard.press("Escape")
            page.wait_for_function("b => document.activeElement === b", arg=box.element_handle(), timeout=3000)
            assert page.locator("[popover]:popover-open").count() == 0
    finally:
        context.close()
