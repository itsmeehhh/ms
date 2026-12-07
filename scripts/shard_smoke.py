"""Smoke test: ShardBrowser launcher mechanics only.

Starts shard_launch.py, waits for its CDP URL, connects over CDP with
plain Playwright (same as muse_bot.py), loads the muse.ai home page and
screenshots it. No OTP, no registration, no account attempt.
"""
import subprocess
import sys
import time
import urllib.request

LAUNCHER = "/tmp/muse-ai-automation/scripts/shard_launch.py"
PY = "/tmp/shardx-venv/bin/python"
URL_TIMEOUT = 600


def main():
    proc = subprocess.Popen(
        [PY, LAUNCHER],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={
            "PATH": "/usr/bin:/bin:/usr/local/bin",
            "HOME": "/home/ubuntu",
            "HEADLESS": "1",
            "SHARD_DIRECT": "1",
        },
    )
    cdp_url = None
    deadline = time.time() + URL_TIMEOUT
    try:
        while time.time() < deadline:
            line = proc.stdout.readline()
            if not line:
                break
            print("[launcher]", line, end="", flush=True)
            if line.startswith("SHARD_CDP_URL="):
                cdp_url = line.strip().split("=", 1)[1]
                break
        if not cdp_url:
            print("SMOKE FAIL: no CDP URL within timeout, rc=", proc.poll())
            return 1

        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(cdp_url)
            print("SMOKE: connected over CDP, contexts:", len(browser.contexts))
            page = browser.contexts[0].new_page()
            page.goto("https://muse.ai", timeout=60000)
            page.wait_for_timeout(5000)
            print("SMOKE: title =", page.title())
            print("SMOKE: url =", page.url)
            print("SMOKE: userAgent =", page.evaluate("navigator.userAgent"))
            print("SMOKE: webdriver =", page.evaluate("navigator.webdriver"))
            print("SMOKE: platform =", page.evaluate("navigator.platform"))
            page.screenshot(path="/tmp/shard_smoke.png")
            print("SMOKE: screenshot saved /tmp/shard_smoke.png")
            browser.close()
        print("SMOKE PASS")
        return 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        print("launcher rc =", proc.returncode)


if __name__ == "__main__":
    sys.exit(main())
