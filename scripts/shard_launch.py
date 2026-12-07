"""ShardBrowser launcher for the muse-ai-automation repo.

Drop-in replacement for scripts/launch_profile.js (CloakBrowser).
Launches a saved ShardBrowser profile (patched Chromium 157, engine-level
fingerprint spoofing) with CDP enabled and prints its CDP endpoint for
muse_bot.py, which connects over CDP exactly as before.

First run downloads the engine + Widevine + fingerprint library (~683 MB
measured on Linux, etag-cached afterwards). No registration attempt is made here; this process
only keeps the browser alive until the runner stops it.

Env (same names as the repo where they exist):
  PROXY_URL, proxies.txt in repo root, HEADLESS=1, WINDOW_SIZE,
  SHARD_PLATFORM (default Windows), SHARD_PROFILE_ID (reuse a profile).
"""
import os
import random
import signal
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROFILE_ID_FILE = ROOT / "shard_profile_id.txt"
PROXIES_FILE = ROOT / "proxies.txt"


def log(msg):
    print(msg, flush=True)


def pick_proxy():
    override = os.getenv("SHARD_PROXY", "").strip()
    if override:
        return override
    if os.getenv("SHARD_DIRECT", "").strip() in ("1", "true"):
        return None
    proxy = os.getenv("PROXY_URL", "").strip()
    if PROXIES_FILE.exists():
        lines = [
            ln.strip()
            for ln in PROXIES_FILE.read_text(encoding="utf-8").splitlines()
        ]
        lines = [ln for ln in lines if ln and not ln.startswith("#")]
        if lines:
            chosen = random.choice(lines)
            parts = chosen.split(":")
            if len(parts) == 4:
                proxy = f"http://{parts[2]}:{parts[3]}@{parts[0]}:{parts[1]}"
            elif chosen.startswith(
                ("http://", "https://", "socks4://", "socks5://")
            ):
                proxy = chosen
    return proxy or None


def main():
    from shardx import ShardX

    proxy = pick_proxy()
    headless = os.getenv("HEADLESS", "1") in ("1", "true")
    platform = os.getenv("SHARD_PLATFORM", "Windows")
    window_size = os.getenv("WINDOW_SIZE") or random.choice(
        ["1920,1080", "1536,864", "1680,1050", "1440,900"]
    )

    sdk = ShardX()
    profile_id = os.getenv("SHARD_PROFILE_ID", "").strip()
    if not profile_id and PROFILE_ID_FILE.exists():
        profile_id = PROFILE_ID_FILE.read_text(encoding="utf-8").strip()
    if profile_id:
        profile = sdk.open_profile(profile_id)
        log(f"[*] Reusing ShardBrowser profile: {profile_id}")
    else:
        profile = sdk.create_profile(platform=platform)
        PROFILE_ID_FILE.write_text(profile.id, encoding="utf-8")
        log(f"[*] Created ShardBrowser profile: {profile.id} ({platform})")

    extra_args = [f"--window-size={window_size}"]
    sdk_proxy = proxy
    if proxy and proxy.startswith("socks4://"):
        # The SDK proxy parser only handles http/https/socks5; Chromium
        # itself speaks SOCKS4, so pass it as a raw Chromium flag.
        extra_args.append(f"--proxy-server={proxy}")
        sdk_proxy = None
    if sys.platform.startswith("linux"):
        extra_args += ["--no-sandbox", "--disable-dev-shm-usage"]

    log(f"[*] Launching ShardBrowser (headless={headless})...")
    log(f"[*] Proxy: {proxy or 'direct'}")
    bsess = sdk.launch(
        profile,
        cdp=True,
        headless=headless,
        proxy=sdk_proxy,
        extra_args=extra_args,
    )
    if not bsess.cdp_url:
        log("[!] CDP endpoint unavailable, aborting")
        bsess.stop()
        return 1
    log(f"[*] Browser PID: {bsess.pid}")
    # The bot never navigates: it expects the browser to already be on
    # muse.ai. A fresh profile opens on the engine's own start page
    # (chrome://shardx/), so steer the first tab to muse.ai here, before
    # the runner hands the browser to the bot.
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as _pw:
            _br = _pw.chromium.connect_over_cdp(bsess.cdp_url)
            _pages = []
            for _ctx in _br.contexts:
                _pages.extend(_ctx.pages)
            if _pages:
                _pages[0].goto(
                    "https://muse.ai",
                    wait_until="domcontentloaded",
                    timeout=60000,
                )
                log("[*] Navigated to https://muse.ai")
            _br.close()
    except Exception as e:
        log(f"[!] initial navigation failed ({e}), continuing anyway")
    log(f"SHARD_CDP_URL={bsess.cdp_url}")

    stop = {"flag": False}

    def _handler(signum, frame):
        stop["flag"] = True

    try:
        signal.signal(signal.SIGTERM, _handler)
        signal.signal(signal.SIGINT, _handler)
    except (ValueError, OSError):
        pass

    try:
        while not stop["flag"]:
            if bsess.process.poll() is not None:
                log(f"[!] Browser exited on its own (rc={bsess.process.returncode})")
                return 1
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        log("[*] Stopping ShardBrowser...")
        try:
            bsess.stop()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
