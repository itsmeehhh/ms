"""Resume a registered-but-unredeemed Muse account (ShardBrowser edition).

Relaunches the browser with the saved profile (session cookies survive),
clicks through the Meta account chooser if it appears, then runs the
repo's post-signup flow (disclosure/card/workspace/redeem) with the
invite code. The chooser screen is "unknown" to the bot's screen
detector, which is why the original run stalled there for 180s.
"""
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path("/tmp/muse-ai-automation")
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
INVITE = os.getenv("INVITE_CODE", "QY04DE")
ACCOUNT_NAME = os.getenv("ACCOUNT_NAME", "Morgan Miller")


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


env = dict(os.environ)
env["SHARD_DIRECT"] = "1"
env["HEADLESS"] = "1"
proc = subprocess.Popen(
    ["/tmp/shardx-venv/bin/python", "-u", str(SCRIPTS / "shard_launch.py")],
    cwd=str(ROOT),
    env=env,
    stdout=subprocess.PIPE,
    stderr=subprocess.STDOUT,
    text=True,
    encoding="utf-8",
    errors="replace",
)
cdp_url = None
deadline = time.time() + 300
while time.time() < deadline:
    line = proc.stdout.readline()
    if not line:
        if proc.poll() is not None:
            break
        time.sleep(0.2)
        continue
    print(line, end="", flush=True)
    if line.startswith("SHARD_CDP_URL="):
        cdp_url = line.strip().split("=", 1)[1]
        break
if not cdp_url:
    log("NO_CDP_URL")
    sys.exit(1)
port = urlparse(cdp_url).port
for _ in range(120):
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/json/version", timeout=3
        ) as r:
            if r.status == 200:
                break
    except Exception:
        time.sleep(1)

from playwright.sync_api import sync_playwright
from automate_account import run_all_after_email, screen_of

ok = False
try:
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(cdp_url)
        page = None
        for ctx in browser.contexts:
            for pg in ctx.pages:
                if "muse.ai" in pg.url or "meta.com" in pg.url:
                    page = pg
                    break
            if page:
                break
        if not page:
            page = browser.contexts[0].new_page()
        log(f"page at {page.url}")
        page.goto("https://muse.ai", wait_until="domcontentloaded", timeout=60000)
        # The post-registration sign-in is several clicks the bot does
        # not know: the muse.ai login card's "Zaloguj się" button, the
        # auth.meta.com account-chooser row, and the Meta checkpoint's
        # "Kontynuuj" (confirm-you-are-human) button. Loop until the
        # workspace appears, clicking whichever control is visible.
        login_clicks = 0
        for _ in range(120):
            if screen_of(page) in ("workspace", "redeem_entry", "redeem_input"):
                log("at workspace, no login needed")
                break
            clicked = False
            try:
                cont = page.locator(
                    'button:has-text("Kontynuuj"), button:has-text("Continue")'
                )
                visible_c = [
                    cont.nth(i)
                    for i in range(cont.count())
                    if cont.nth(i).is_visible()
                ]
                if visible_c and login_clicks < 6:
                    log("clicking checkpoint Continue button")
                    visible_c[0].click(timeout=5000)
                    login_clicks += 1
                    clicked = True
            except Exception:
                pass
            if not clicked:
                try:
                    btns = page.locator(
                        'button:has-text("Zaloguj się"), button:has-text("Log in")'
                    )
                    visible = [
                        btns.nth(i)
                        for i in range(btns.count())
                        if btns.nth(i).is_visible()
                    ]
                    if visible and login_clicks < 6:
                        # The card's submit is the WIDEST login button; the
                        # last in DOM order is a footer button that goes nowhere.
                        widest = max(visible, key=lambda b: b.bounding_box()["width"])
                        log("clicking widest login button")
                        widest.click(timeout=5000)
                        login_clicks += 1
                        clicked = True
                except Exception:
                    pass
            if not clicked:
                try:
                    row = page.locator(f"text={ACCOUNT_NAME}").first
                    if row.count() > 0 and row.is_visible() and login_clicks < 6:
                        log(f"account chooser found, clicking {ACCOUNT_NAME}")
                        try:
                            row.click(timeout=5000)
                        except Exception:
                            page.evaluate(
                                "() => { const els=[...document.querySelectorAll('*')].filter(e => e.children.length < 4 && e.textContent.includes('Morgan Miller')); if (els.length) els[els.length-1].click(); }"
                            )
                        login_clicks += 1
                        clicked = True
                except Exception:
                    pass
            if clicked:
                time.sleep(3)
                continue
            time.sleep(1)
        log(f"login_clicks={login_clicks} url={page.url}")
        ok = run_all_after_email(page, browser, INVITE)
        log(f"run_all_after_email returned {ok}")
        try:
            dlg = page.locator('[role="dialog"]')
            if dlg.count() > 0:
                log("dialog: " + " ".join(dlg.first.inner_text().split())[:300])
        except Exception:
            pass
finally:
    log("stopping launcher")
    proc.terminate()
    try:
        proc.wait(timeout=20)
    except Exception:
        proc.kill()
sys.exit(0 if ok else 1)
