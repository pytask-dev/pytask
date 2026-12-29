"""Browser regression tests for the documentation replays."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("engine", ["chromium", "firefox", "webkit"])
def test_missing_replay_script(engine, monkeypatch):
    """The prompt must give way to the transcript if replay.js never loads."""
    playwright = pytest.importorskip("playwright.sync_api")
    if sys.platform == "win32":
        # nbmake selects a loop that cannot launch Playwright's subprocess.
        monkeypatch.setattr(asyncio, "new_event_loop", asyncio.ProactorEventLoop)
    static = Path(__file__).parents[1] / "docs/source/_static"
    with playwright.sync_playwright() as pw:
        browser_type = getattr(pw, engine)
        if not Path(browser_type.executable_path).exists():
            pytest.skip(f"{engine} is not installed")
        browser = browser_type.launch()
        page = browser.new_page(reduced_motion="no-preference")
        page.set_content((static / "md/capture.html").read_text(encoding="utf-8"))
        page.add_style_tag(path=static / "css/replay.css")
        transcript = page.locator(".transcript")
        assert transcript.evaluate("e => getComputedStyle(e).clipPath") != "none"
        playwright.expect(transcript).to_have_css("clip-path", "none")
        assert (
            page.locator(".pytask-replay").evaluate(
                "e => getComputedStyle(e, '::before').visibility"
            )
            == "hidden"
        )
        browser.close()
