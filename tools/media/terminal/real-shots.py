"""Stills of a REAL update, from the instance make-real.sh runs: one small model archived at an older commit, with
the newer upstream commit found by the app's own check. Nothing here is demo data.

    python tools/media/terminal/real-shots.py http://ml-real:8770 tools/media/work

Writes post-real-updates.png and post-real-what-changed.png (1600x900) to the folder given.
"""
import pathlib
import sys

from playwright.sync_api import sync_playwright

base, out = sys.argv[1].rstrip("/"), pathlib.Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
with sync_playwright() as p:
    browser = p.chromium.launch()
    ctx = browser.new_context(viewport={"width": 1280, "height": 720}, device_scale_factor=1.25, color_scheme="light",
                              reduced_motion="reduce")
    page = ctx.new_page()
    for name, path in (("post-real-updates.png", "/model/1"), ("post-real-what-changed.png", "/model/1/changes")):
        page.goto(base + path, wait_until="networkidle")
        page.evaluate("document.fonts.ready")
        page.wait_for_timeout(300)
        page.screenshot(path=str(out / name))
        print("saved", out / name)
    browser.close()
