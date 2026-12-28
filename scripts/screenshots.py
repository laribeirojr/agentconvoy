"""Regenerate the screenshots in docs/images from the demo.

Run with ``uv run python scripts/screenshots.py``. The PNG files are made only when the
Python Playwright package and its Chromium are installed; the SVG files always are.
"""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from agentconvoy.i18n import set_language
from agentconvoy.ui.app import Dashboard

IMAGES = Path(__file__).resolve().parents[1] / "docs" / "images"
SIZE = (132, 36)


async def capture(name: str, steps) -> Path:
    with tempfile.TemporaryDirectory() as folder:
        app = Dashboard(Path(folder), Path(folder))
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            await steps(app, pilot)
            await pilot.pause(0.3)
            path = IMAGES / f"{name}.svg"
            path.write_text(app.export_screenshot(title="AgentConvoy"), encoding="utf-8")
    return path


async def dashboard(app, pilot):
    app.demo.advance(15)  # a moment with all three agents busy
    app.refresh_state()


async def new_task(app, pilot):
    await dashboard(app, pilot)
    await pilot.press("n", *"Add rate limiting to the login endpoint", "tab")


def to_png(svgs: list[Path]) -> None:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Playwright is not installed: only the SVG files were updated.")
        return

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(device_scale_factor=2)
        for svg in svgs:
            page.goto(svg.as_uri())
            page.locator("svg").screenshot(path=str(svg.with_suffix(".png")))
        browser.close()


async def main() -> list[Path]:
    set_language("en")
    IMAGES.mkdir(parents=True, exist_ok=True)
    return [await capture("dashboard", dashboard), await capture("new-task", new_task)]


if __name__ == "__main__":
    to_png(asyncio.run(main()))
