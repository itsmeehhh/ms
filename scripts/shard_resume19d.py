"""Resume 19d: solve the Meta checkpoint's reCAPTCHA, then redeem.

The checkpoint page holds a reCAPTCHA Enterprise checkbox (nested inside
Meta's referer_frame, not a top-level api2/anchor iframe) and the
Kontynuuj button stays inert until the CAPTCHA is solved — that is why
the plain clicks in 19b/19c timed out. Flow: relaunch the same profile
through the HK proxy -> checkpoint URL -> walk the frame tree (DOM
iframes + content_frame, so nested/shadow frames are found) -> solve
the checkbox via the audio challenge (solver takes Frame objects now)
-> JS-click Kontynuuj -> hand over to run_all_after_email for
workspace + QY04DE redeem.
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

CHECKPOINT_URL = (
    "https://auth.meta.com/checkpoints/675270400317265/?next=https%3A%2F%2Fauth.meta.com%2Frecover%2Fsuccess%2F%3Fredirect_uri%3Dhttps%253A%252F%252Fauth.meta.com%252Foidc%253Fapp_id%253D1302642031697155%2526scope%253Dopenid%25252Blinking%2526response_type%253Dcode%2526redirect_uri%253Dhttps%25253A%25252F%25252Fauth.muse.ai%25252Foidc%25252Fmuse%25252F%2526state%253DeyJjc3JmX3Rva2VuIjoidzVVd1ZHM0JrSkVrMXlCZ1A1WW1TSjVaZUFLdTM3YlJINEwydkRoek5layIsInJlZGlyZWN0X3RvIjoiaHR0cHM6Ly9tdXNlLmFpL29pZGMvY2FsbGJhY2sifQ%25253D%25253D%2526prompt%253Dlogin%2526code_challenge%253DkIHBczws3nnnzgZLdAIpeGKEa7FG_LQNxwXGwVOQleY%2526code_challenge_method%253DS256"
)


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def walk_frames(page):
    """All frames, via DOM iframes + content_frame() (finds nested and
    shadow-DOM frames that page.frames can miss) plus the frame tree."""
    seen = []

    def visit(fr):
        if fr is None or fr in seen:
            return
        seen.append(fr)
        try:
            els = fr.locator("iframe").element_handles()
        except Exception:
            els = []
        for el in els:
            try:
                cf = el.content_frame()
            except Exception:
                cf = None
            if cf is not None:
                visit(cf)
        try:
            for ch in fr.child_frames or []:
                visit(ch)
        except Exception:
            pass

    visit(page.main_frame)
    try:
        for fr in page.frames:
            visit(fr)
    except Exception:
        pass
    return seen


env = dict(os.environ)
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
from automate_account import run_all_after_email
from recaptcha_audio_solver import solve_recaptcha_v2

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
        page.goto(CHECKPOINT_URL, wait_until="domcontentloaded", timeout=60000)
        time.sleep(10)
        log(f"URL now: {page.url}")

        frames = walk_frames(page)
        log(f"frames found: {len(frames)}")
        for fr in frames:
            log(f"  FRAME url={fr.url}")
        anchor = next(
            (fr for fr in frames if "recaptcha" in fr.url and "anchor" in fr.url),
            None,
        )
        if anchor is None:
            for fr in frames:
                try:
                    if fr.locator(".recaptcha-checkbox").count() > 0:
                        anchor = fr
                        break
                except Exception:
                    continue
        bframe = next(
            (fr for fr in frames if "recaptcha" in fr.url and "bframe" in fr.url),
            None,
        )
        log(f"anchor={'FOUND ' + anchor.url if anchor else 'NOT FOUND'}")
        log(f"bframe={'FOUND ' + bframe.url if bframe else 'NOT FOUND'}")
        if anchor is None:
            log("no anchor frame: cannot solve, snapshotting")
            page.screenshot(path=str(ROOT / "artifacts" / "muse_checkpoint_nocaptcha.png"))
            sys.exit(1)

        solved, detail = solve_recaptcha_v2(
            page, max_attempts=4, log=log, save_dir="/tmp/captcha_audio",
            anchor_frame=anchor, challenge_frame=bframe,
        )
        log(f"solver returned ok={solved} detail={detail}")
        if not solved:
            page.screenshot(path=str(ROOT / "artifacts" / "muse_checkpoint_solvefail.png"))
            sys.exit(1)

        # CAPTCHA solved: the Kontynuuj button should now be live.
        time.sleep(3)
        try:
            clicked = page.evaluate(
                """() => {
                const el = [...document.querySelectorAll('div')].find(e => e.innerText && e.innerText.trim() === 'Kontynuuj');
                if (!el) return 'not found';
                el.click();
                return 'js-clicked';
                }"""
            )
            log(f"Kontynuuj JS click: {clicked}")
        except Exception as e:
            log(f"Kontynuuj JS click error: {e}")
        time.sleep(10)
        log(f"URL after Continue: {page.url}")
        if "/checkpoints/" in page.url:
            log("still on checkpoint, snapshotting")
            page.screenshot(path=str(ROOT / "artifacts" / "muse_checkpoint_still.png"))
            sys.exit(1)
        ok = run_all_after_email(page, browser, INVITE)
        log(f"run_all_after_email returned {ok}")
finally:
    log("stopping launcher")
    proc.terminate()
    try:
        proc.wait(timeout=20)
    except Exception:
        proc.kill()
sys.exit(0 if ok else 1)
