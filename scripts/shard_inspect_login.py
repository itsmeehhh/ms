"""Inspect the muse.ai login card DOM and try the real submit element.

Dumps every element containing 'Zaloguj' (tag/type/href/role/visibility),
the card container HTML, and all forms. Then clicks the best candidate
(the card's submit, not the header nav button) and reports the URL and
screen 10s later. Diagnostic only -- does not redeem.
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
    print("NO_CDP_URL")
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
from automate_account import screen_of

try:
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(cdp_url)
        page = browser.contexts[0].pages[0]
        print(f"[inspect] page at {page.url}")
        page.goto("https://muse.ai", wait_until="domcontentloaded", timeout=60000)
        time.sleep(3)
        info = page.evaluate("""() => {
            const out = [];
            for (const el of document.querySelectorAll('a, button, [role="button"], input')) {
                const t = (el.textContent || el.value || '').trim();
                if (!t.includes('Zaloguj') && !t.includes('Log in')) continue;
                const r = el.getBoundingClientRect();
                out.push({ tag: el.tagName, type: el.getAttribute('type'), role: el.getAttribute('role'),
                    href: el.getAttribute('href'), text: t.slice(0, 40),
                    visible: r.width > 0 && r.height > 0, x: Math.round(r.x), y: Math.round(r.y),
                    w: Math.round(r.width), cls: (el.getAttribute('class') || '').slice(0, 60) });
            }
            const forms = [...document.querySelectorAll('form')].map(f => ({ action: f.getAttribute('action'), method: f.getAttribute('method'), html: f.outerHTML.slice(0, 300) }));
            return { loginEls: out, forms, url: location.href, screen: document.title };
        }""")
        print(f"[inspect] login elements: {info['loginEls']}")
        print(f"[inspect] forms: {info['forms']}")
        print(f"[inspect] url={info['url']} title={info['screen']}")
        # Try the card submit: the widest visible login element (the card
        # button is ~400px wide; the nav button is ~100px).
        cands = [e for e in info["loginEls"] if e["visible"]]
        if cands:
            target = max(cands, key=lambda e: e["w"])
            print(f"[inspect] clicking widest login element: {target}")
            page.evaluate(
                """(x, y) => { const el = document.elementFromPoint(x, y); if (el) el.click(); }""",
                target["x"] + target["w"] // 2,
                target["y"] + 5,
            )
            time.sleep(10)
            print(f"[inspect] after click: url={page.url} screen={screen_of(page)}")
            time.sleep(5)
            print(f"[inspect] after +5s: url={page.url} screen={screen_of(page)}")
        else:
            print("[inspect] no visible login elements found")
finally:
    print("[inspect] stopping launcher")
    proc.terminate()
    try:
        proc.wait(timeout=20)
    except Exception:
        proc.kill()
