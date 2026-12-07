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
ACCOUNT_NAME = os.getenv("ACCOUNT_NAME", "Morgan Smith")


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


env = dict(os.environ)
# The account was created through the HK proxy; the session is bound to
# that IP, so the resume must use the same proxy, not direct.
env["SHARD_PROXY"] = "http://45.155.226.177:3128"
env.pop("SHARD_DIRECT", None)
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
        # Go STRAIGHT to the checkpoint the registration flow stopped
        # at (full next-chain URL from the run-19b log) instead of
        # muse.ai: the login card there just loops (resume 19b), the
        # checkpoint is what must be completed first.
        page.goto(
            "https://auth.meta.com/checkpoints/675270400317265/?next=https%3A%2F%2Fauth.meta.com%2Frecover%2Fsuccess%2F%3Fredirect_uri%3Dhttps%253A%252F%252Fauth.meta.com%252Foidc%253Fapp_id%253D1302642031697155%2526scope%253Dopenid%25252Blinking%2526response_type%253Dcode%2526redirect_uri%253Dhttps%25253A%25252F%25252Fauth.muse.ai%25252Foidc%25252Fmuse%25252F%2526state%253DeyJjc3JmX3Rva2VuIjoidzVVd1ZHM0JrSkVrMXlCZ1A1WW1TSjVaZUFLdTM3YlJINEwydkRoek5layIsInJlZGlyZWN0X3RvIjoiaHR0cHM6Ly9tdXNlLmFpL29pZGMvY2FsbGJhY2sifQ%25253D%25253D%2526prompt%253Dlogin%2526code_challenge%253DkIHBczws3nnnzgZLdAIpeGKEa7FG_LQNxwXGwVOQleY%2526code_challenge_method%253DS256",
            wait_until="domcontentloaded",
            timeout=60000,
        )
        log(f"at checkpoint url: {page.url}")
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
                # The checkpoint Continue is NOT a <button> (the button
                # locator times out while the control is visibly on the
                # page), so try an exact text match first, then a
                # substring match, then the button locator, then the
                # ARIA role.
                cont = None
                for sel in (
                    'text="Kontynuuj"',
                    'text=Kontynuuj',
                    'text=Continue',
                    'button:has-text("Kontynuuj"), button:has-text("Continue")',
                ):
                    try:
                        els = page.locator(sel)
                        vis = [
                            els.nth(i)
                            for i in range(els.count())
                            if els.nth(i).is_visible()
                        ]
                        if vis:
                            cont = vis
                            break
                    except Exception:
                        continue
                if not cont:
                    try:
                        role = page.get_by_role("button", name="Kontynuuj")
                        if role.count() > 0 and role.first.is_visible():
                            cont = [role.first]
                    except Exception:
                        pass
                if cont and login_clicks < 6:
                    log("clicking checkpoint Continue button")
                    cont[0].click(timeout=5000)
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
