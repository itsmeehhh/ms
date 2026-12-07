"""Single-account end-to-end runner, ShardBrowser edition.

Same flow as run_one.py, but the browser is launched by shard_launch.py
(ShardBrowser stealth engine) instead of launch_profile.js (CloakBrowser).
The launcher prints SHARD_CDP_URL=<ws endpoint>; this runner waits for
that line, hands it to muse_bot.py as CDP_URL, and stops the launcher
when the bot finishes.

Direct connection by default (SHARD_DIRECT=1): the PC test runs on the
home IP with only the browser changed vs the 2026-12-06 stock-Chrome run.
Set SHARD_PROXY to force one proxy. PROXY_URL / proxies.txt are ignored
unless SHARD_PROXY is set: .env already carries a PROXY_URL for the
original launcher, and letting it leak in here once launched the browser
through a random dead proxy from proxies.txt (run 3, 2026-12-07).

First run downloads the ShardBrowser engine once (~683 MB, cached after).
"""
import os
import sys
import time
import subprocess
import urllib.request
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

try:
    from dotenv import load_dotenv

    load_dotenv(str(ROOT / ".env"))
except ImportError:
    pass


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def wait_cdp_url(proc, timeout=600):
    deadline = time.time() + timeout
    buf = ""
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            if proc.poll() is not None:
                break
            time.sleep(0.2)
            continue
        print(line, end="", flush=True)
        if line.startswith("SHARD_CDP_URL="):
            return line.strip().split("=", 1)[1]
    return None


def cdp_ready(cdp_url, timeout=120):
    # The launcher prints the CDP URL once the engine process exists, but
    # the DevTools HTTP endpoint may still be unresponsive (slow proxy
    # startup probes). Poll /json/version like the original runner did.
    from urllib.parse import urlparse

    port = urlparse(cdp_url).port
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/json/version", timeout=3
            ) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(1)
    return False


def run_one(headless=True):
    env = dict(os.environ)
    if os.getenv("SHARD_PROXY"):
        env["SHARD_PROXY"] = os.environ["SHARD_PROXY"]
    else:
        # Direct unless a proxy is explicitly forced: .env carries a
        # PROXY_URL for the original launcher, which must not leak in.
        env["SHARD_DIRECT"] = "1"
    env["HEADLESS"] = "1" if headless else "0"

    launch_py = SCRIPTS / "shard_launch.py"
    log("Launching ShardBrowser (first run downloads the engine, ~683 MB)...")

    browser_proc = subprocess.Popen(
        [sys.executable, "-u", str(launch_py)],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    try:
        cdp_url = wait_cdp_url(browser_proc, timeout=600)
        if not cdp_url:
            log("ShardBrowser CDP endpoint timed out!")
            return False
        log(f"CDP URL: {cdp_url}")
        if not cdp_ready(cdp_url, timeout=120):
            log("CDP endpoint never served /json/version!")
            return False
        log("CDP ready, starting muse_bot.py --one...")

        env["CDP_URL"] = cdp_url
        bot_py = SCRIPTS / "muse_bot.py"
        log("Starting muse_bot.py --one...")
        bot_proc = subprocess.Popen(
            [sys.executable, "-u", str(bot_py), "--one"],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        for line in bot_proc.stdout:
            print(line, end="", flush=True)
        bot_proc.wait()
        log(f"muse_bot exited with return code {bot_proc.returncode}")
        return bot_proc.returncode == 0
    finally:
        log("Cleaning up ShardBrowser launcher...")
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(browser_proc.pid)],
                    capture_output=True,
                )
            else:
                browser_proc.terminate()
                try:
                    browser_proc.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    browser_proc.kill()
        except Exception:
            pass


if __name__ == "__main__":
    headless_mode = "--headed" not in sys.argv
    sys.exit(0 if run_one(headless=headless_mode) else 1)
