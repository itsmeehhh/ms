"""Dump the Meta checkpoint page's full frame tree (nested included).

The reCAPTCHA widget is not a top-level iframe (only referer_frame.php
shows there), so walk every frame and report URL + whether it holds the
reCAPTCHA checkbox. Read-only: clicks nothing.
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

CHECKPOINT_URL = (
    "https://auth.meta.com/checkpoints/675270400317265/?next=https%3A%2F%2Fauth.meta.com%2Frecover%2Fsuccess%2F%3Fredirect_uri%3Dhttps%253A%252F%252Fauth.meta.com%252Foidc%253Fapp_id%253D1302642031697155%2526scope%253Dopenid%25252Blinking%2526response_type%253Dcode%2526redirect_uri%253Dhttps%25253A%25252F%25252Fauth.muse.ai%25252Foidc%25252Fmuse%25252F%2526state%253DeyJjc3JmX3Rva2VuIjoidzVVd1ZHM0JrSkVrMXlCZ1A1WW1TSjVaZUFLdTM3YlJINEwydkRoek5layIsInJlZGlyZWN0X3RvIjoiaHR0cHM6Ly9tdXNlLmFpL29pZGMvY2FsbGJhY2sifQ%25253D%25253D%2526prompt%253Dlogin%2526code_challenge%253DkIHBczws3nnnzgZLdAIpeGKEa7FG_LQNxwXGwVOQleY%2526code_challenge_method%253DS256"
)


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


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
        for i, fr in enumerate(page.frames):
            try:
                n_cb = fr.locator(".recaptcha-checkbox").count()
            except Exception:
                n_cb = -1
            try:
                n_if = fr.locator("iframe").count()
            except Exception:
                n_if = -1
            log(f"FRAME {i}: parent={fr.parent_frame.url if fr.parent_frame else None}")
            log(f"  url={fr.url}")
            log(f"  recaptcha-checkbox count={n_cb} child-iframes={n_if}")
        # Also check the Kontynuuj div's state: class / aria-disabled /
        # pointer-events, and whether it is covered.
        try:
            info = page.evaluate(
                """() => {
                const el = [...document.querySelectorAll('div')].find(e => e.innerText && e.innerText.trim() === 'Kontynuuj');
                if (!el) return 'Kontynuuj div NOT FOUND';
                const cs = getComputedStyle(el);
                const r = el.getBoundingClientRect();
                const at = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
                return JSON.stringify({tag: el.tagName, cls: el.className, ariaDisabled: el.getAttribute('aria-disabled'), pointerEvents: cs.pointerEvents, opacity: cs.opacity, rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)], topElement: at ? (at.tagName + '.' + (at.className || '')) : null, topText: at ? (at.innerText || '').trim().slice(0, 40) : null});
                }"""
            )
            log(f"KONTYNUUJ DIV: {info}")
        except Exception as e:
            log(f"div inspect error: {e}")
finally:
    log("stopping launcher")
    proc.terminate()
    try:
        proc.wait(timeout=20)
    except Exception:
        proc.kill()
