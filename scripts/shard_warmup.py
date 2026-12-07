"""Warm up the run-7 profile: dwell on muse.ai, reload once, do ONE
email+OTP cycle and stop at the birthday screen. NO register submit.
Builds the session history run 7's profile had (page loads + OTP cycles)
before the real attempt runs on the same profile.

Usage (launcher already running, CDP URL in env):
    SHARD_CDP_URL=ws://127.0.0.1:PORT/devtools/browser/UUID \
        python scripts/shard_warmup.py
Exit 0 = birthday screen reached. The browser is left running under the
launcher; killing the launcher stops it cleanly (session persists).
"""
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

EMAIL_SEL = (
    'input[placeholder*="Mobile number or email"], '
    'input[aria-label*="Mobile number or email"], input[inputmode="email"]'
)
OTP_SEL = 'input[autocomplete="one-time-code"]'
CONTINUE_SEL = 'button:has-text("Continue"), button[type="submit"]'
CONFIRM_SEL = 'button:has-text("Confirm"), button[type="submit"]'


def log(msg):
    print(f"[warmup] {msg}", flush=True)


def main():
    from playwright.sync_api import sync_playwright
    from accounts import login, new_inbox, wait_for_otp

    cdp = os.environ["SHARD_CDP_URL"]
    inbox = new_inbox()
    log(f"inbox: {inbox['address']}")
    token = login(inbox["address"], inbox["password"])

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(cdp)
        page = browser.contexts[0].pages[0]

        # Dwell on the landing like a returning visitor, then reload once.
        time.sleep(random.uniform(8, 14))
        try:
            page.mouse.move(random.randint(300, 900), random.randint(200, 600))
            page.mouse.wheel(0, 400)
            time.sleep(1.5)
            page.mouse.wheel(0, -400)
        except Exception:
            pass
        time.sleep(random.uniform(8, 14))
        # No reload: it hangs/resets on this engine (run 12 timeout,
        # run 13 ERR_CONNECTION_RESET on reload AND goto). The landing is
        # already loaded; the OTP cycle is the real warm-up.
        time.sleep(random.uniform(10, 16))

        page.wait_for_selector(EMAIL_SEL, state="visible", timeout=90000)
        page.locator(EMAIL_SEL).first.click()
        page.keyboard.type(inbox["address"], delay=35)
        time.sleep(1)
        if page.locator(EMAIL_SEL).first.input_value() != inbox["address"]:
            page.locator(EMAIL_SEL).first.fill("")
            page.keyboard.type(inbox["address"], delay=35)
            time.sleep(1)
        log("email typed, clicking Continue")
        page.locator(CONTINUE_SEL).first.click()
        page.wait_for_selector(OTP_SEL, state="attached", timeout=50000)
        log("OTP screen reached")
        otp = wait_for_otp(token, timeout=180)
        log(f"OTP received: {otp}")
        page.locator(OTP_SEL).first.click()
        page.keyboard.type(otp, delay=50)
        time.sleep(1)
        page.evaluate(
            """() => { const i = document.querySelector('input[autocomplete="one-time-code"]');
            if (i) { i.dispatchEvent(new Event('input', {bubbles: true}));
            i.dispatchEvent(new Event('change', {bubbles: true})); } }"""
        )
        page.locator(CONFIRM_SEL).first.click(force=True)
        log("Confirm clicked, waiting for birthday screen")
        page.wait_for_function(
            "() => document.querySelectorAll('select').length >= 3", timeout=60000
        )
        log("BIRTHDAY REACHED — warm-up done, NOT submitting")
        time.sleep(3)
    log("WARMUP_OK")


if __name__ == "__main__":
    main()
