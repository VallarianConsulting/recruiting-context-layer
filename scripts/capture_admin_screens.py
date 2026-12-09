"""Photograph the admin screens with a real (headed) browser and compare them with the approved design images.

    xvfb-run -a python scripts/capture_admin_screens.py --url http://127.0.0.1:8800 --password ... --out docs/screenshots \\
        [--compare-png DIR_WITH_s1_s2_s3_PNGS] [--compare-html screens.html] [--with-proof]

It signs in, opens Sync health, Review queue and Search & match at 1280x800 and saves them. The design images are
1280x800 frames with a scrollbar down the right edge and a grey divider along the bottom, so the compared box is the
left 1265 columns and the top 785 rows. For each screen it prints
the share of pixels that differ at all, and the share that differ by more than a visible amount (any channel off by
more than 32 of 255). With ``--compare-html`` the design's own HTML is rendered in the same browser too, which
separates what the fonts of the machine change from what the build changes.

``--with-proof`` also saves People, a person, Privacy requests and the proof screen (it deletes the first person it
finds: use a scratch database).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PIL import Image, ImageChops
from playwright.sync_api import sync_playwright

SCREENS = (("s1", "/sync", "sync-health"), ("s2", "/review", "review-queue"), ("s3", "/search", "search-match"))
W, H = 1280, 800
BOX = (0, 0, 1265, 785)   # the design images carry a scrollbar at the right and a grey divider at the bottom: leave both out


def diff_stats(a: Image.Image, b: Image.Image) -> tuple[float, float]:
    a, b = a.convert("RGB").crop(BOX), b.convert("RGB").crop(BOX)
    d = ImageChops.difference(a, b)
    mx = d.convert("L")   # luminance of the difference
    px = (BOX[2] - BOX[0]) * (BOX[3] - BOX[1])
    any_diff = sum(1 for v in mx.getdata() if v) / px
    strong = sum(1 for r, g, bl in d.getdata() if max(r, g, bl) > 32) / px
    return 100 * any_diff, 100 * strong


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", required=True)
    p.add_argument("--password", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--compare-png", help="directory holding the design images s1.png, s2.png, s3.png")
    p.add_argument("--compare-html", help="the design's HTML file (sections #s1 #s2 #s3)")
    p.add_argument("--run-lever", action="store_true", help='press "Run now" on the Lever row first (a Lever server must be configured)')
    p.add_argument("--with-proof", action="store_true")
    a = p.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    report = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False)       # headed: run under xvfb-run when there is no display
        page = browser.new_page(viewport={"width": W, "height": H})
        page.goto(a.url + "/login")
        page.fill("input[name=password]", a.password)
        page.click("button")
        page.wait_for_url("**/sync")
        if a.run_lever:
            page.locator("tr", has_text="Lever").get_by_role("button", name="Run now").click()
            page.wait_for_selector("text=Lever sync ok", timeout=120_000)
        shots = {}
        for sid, path, name in SCREENS:
            page.goto(a.url + path)
            page.wait_for_load_state("networkidle")
            dest = out / f"{name}.png"
            page.screenshot(path=str(dest))
            shots[sid] = dest
        if a.with_proof:
            page.goto(a.url + "/people?q=a")
            page.screenshot(path=str(out / "people.png"))
            page.get_by_role("link", name="Open").first.click()
            page.wait_for_load_state("networkidle")
            page.screenshot(path=str(out / "person.png"))
            page.goto(a.url + "/privacy")
            page.screenshot(path=str(out / "privacy.png"))
            page.goto(a.url + "/people?q=a")
            page.get_by_role("link", name="Open").first.click()
            page.get_by_role("link", name="Delete everywhere").click()
            page.wait_for_load_state("networkidle")
            page.screenshot(path=str(out / "privacy-confirm.png"))
            code = page.locator("input[name=confirm]").get_attribute("placeholder").replace("Type ", "").replace(" to confirm", "")
            page.fill("input[name=confirm]", code)
            page.get_by_role("button", name="Delete everywhere").click()
            page.wait_for_selector("text=Deleted. Here is the proof.")
            page.screenshot(path=str(out / "privacy-proof.png"), full_page=True)
        html_shots = {}
        if a.compare_html:
            page.goto("file://" + str(Path(a.compare_html).resolve()))
            for sid, _, _ in SCREENS:
                dest = out / f".design-render-{sid}.png"
                page.locator("#" + sid).screenshot(path=str(dest))
                html_shots[sid] = dest
        browser.close()
    for sid, _, name in SCREENS:
        mine = Image.open(shots[sid])
        if a.compare_png:
            any_d, strong = diff_stats(mine, Image.open(Path(a.compare_png) / f"{sid}.png"))
            report.append(f"{name}: vs design image  differs {any_d:.2f}% of pixels, strongly (>32/255) {strong:.2f}%")
        if a.compare_html:
            any_d, strong = diff_stats(mine, Image.open(html_shots[sid]))
            report.append(f"{name}: vs design HTML rendered here  differs {any_d:.2f}% of pixels, strongly (>32/255) {strong:.2f}%")
    if a.compare_png and a.compare_html:
        for sid, _, name in SCREENS:
            any_d, strong = diff_stats(Image.open(html_shots[sid]), Image.open(Path(a.compare_png) / f"{sid}.png"))
            report.append(f"(baseline) {name}: design HTML rendered here vs design image  differs {any_d:.2f}%, strongly {strong:.2f}%")
    for sid in html_shots:
        html_shots[sid].unlink(missing_ok=True)
    print("\n".join(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
