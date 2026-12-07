"""Finish onboarding for an account that has already passed the OTP screen.

Walks birthday -> disclosure -> card -> workspace -> invite redemption, acting
on whichever screen is actually showing and verifying each transition. Exits
non-zero when anything stalls so a batch driver can trust the status it records.
"""
import time
import random
import json
import os
import sys
import argparse
from datetime import date
from playwright.sync_api import sync_playwright

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

import accounts
from muse_bot import (
    log, wait_hydrated, type_verified,
    take_status_snapshot, OTP_SEL, _connect,
)

MONTHS = ["January", "February", "March", "April", "May", "June",
          "July", "August", "September", "October", "November", "December"]

CARD_SEL = 'input[placeholder*="Card number" i]'
EXP_SEL = 'input[placeholder*="MM/YY" i], input[placeholder*="MM / YY" i]'
CVV_SEL = 'input[placeholder*="CVV" i], input[placeholder*="CVC" i]'
ZIP_SEL = 'input[placeholder*="ZIP" i], input[aria-label*="ZIP" i], input[placeholder*="Postal" i]'
BIRTHDAY_BTN = 'button[data-pel-click="login_birthday_continue_click"]'
DISCLOSURE_BTN = 'button:has-text("Get started"), button:has-text("Continue"), button[data-pel-click*="disclosure"], button[data-pel-click="onboarding_disclosure_continue_click"]'
SETTINGS_BTN = 'button[aria-label="Settings"], button[data-pel-click="settings_menu_open_click"]'
SETTINGS_NAV = '[data-pel-click="settings_nav_click"]'
REDEEM_ENTRY = '[data-pel-click="invite_redeem_open_click"]'
LAST_ACCOUNT_NAME = None

# The form opens on today's date, which is age 0. Anything under 18 is rejected.
MIN_AGE = 18


def dismiss_dialog(page):
    """Radix dialogs cover the form; click OK and report the message."""
    dialog = page.locator('[role="dialog"]')
    if dialog.count() == 0:
        return None
    text = " ".join(dialog.first.inner_text().split())
    log(f"dialog: {text[:200]}")
    ok = page.locator('[role="dialog"] button:has-text("OK")')
    if ok.count() > 0:
        ok.first.click()
        time.sleep(1.5)
    return text


def rejected_dialog_present(page):
    """The server-side registration rejection: a Radix dialog whose
    impression id is login_registration_rejected_dialog_impression
    (Polish text "Wystąpił błąd. Spróbuj później."). Retrying the
    birthday behind it only burns attempts; the server already decided."""
    try:
        if page.locator('[data-pel-impression="login_registration_rejected_dialog_impression"]').count() > 0:
            return True
        dlg = page.locator('[role="dialog"]')
        if dlg.count() > 0:
            t = " ".join(dlg.first.inner_text().split())
            if "Spróbuj później" in t or "Registration Blocked" in t or "Wystąpił błąd" in t:
                return True
    except Exception:
        pass
    return False


def screen_of(page):
    def has(sel):
        try:
            return page.locator(sel).count() > 0
        except Exception:
            return False

    def has_text(t):
        try:
            return page.locator(f"text={t}").count() > 0
        except Exception:
            return False

    # Post-registration screens the bot must drive through (URL-specific).
    if "/checkpoints/" in page.url:
        return "checkpoint"
    if "auth.meta.com" in page.url and (has_text("Witamy w Muse") or has_text("Welcome to Muse")):
        return "chooser"

    if has('input[aria-label="Invite code"]'):
        return "redeem_input"
    if has(REDEEM_ENTRY):
        return "redeem_entry"
    if has(CARD_SEL):
        return "card"
    if has(DISCLOSURE_BTN):
        return "disclosure"
    if page.locator("select").count() >= 3:
        return "birthday"
    if has(OTP_SEL):
        return "otp"
    # The disclosure/access page also carries a Settings button, so /access must be excluded
    if (has(SETTINGS_BTN) or has('button:has-text("Chats")')) and "/access" not in page.url:
        return "workspace"
    if "/access" in page.url and has(DISCLOSURE_BTN):
        return "disclosure"
    if has('button:has-text("Zaloguj się")') or has('button:has-text("Log in")'):
        return "login"
    return "unknown"


def pick_adult_birthday():
    """A date that is unambiguously at least 18, by calendar arithmetic.

    Ages are sampled from 19 up so that a birthday later in the year cannot
    land at 17 (the flow only exposes month/day/year, not an age check).
    """
    today = date.today()
    age = random.randint(MIN_AGE + 1, 35)
    month = random.randint(1, 12)
    if month == 2:
        day = random.randint(1, 28)
    elif month in (4, 6, 9, 11):
        day = random.randint(1, 30)
    else:
        day = random.randint(1, 31)

    year = today.year - age
    if (month, day) > (today.month, today.day):
        year -= 1
    return month, day, year


def select_number(select_loc, target):
    try:
        for opt in select_loc.locator("option").all():
            raw = (opt.get_attribute("value") or "").strip()
            text = (opt.inner_text() or "").strip()
            for cand in (raw, text):
                if cand.isdigit() and int(cand) == target:
                    select_loc.select_option(value=raw or text)
                    return True
    except Exception:
        pass
    return False


def fill_field(page, locator, text, delay=35):
    target = str(text).replace(" ", "").replace("/", "")
    for _ in range(4):
        try:
            locator.click()
            locator.fill("")
            for ch in str(text):
                locator.type(ch, delay=delay)
            time.sleep(0.3)
            got = locator.input_value().replace(" ", "").replace("/", "")
            if got == target:
                return True
        except Exception:
            pass
        time.sleep(1)
    return False


def get_zip_from_ip(browser):
    try:
        temp = browser.contexts[0].new_page()
        temp.goto("https://ipinfo.io/json", timeout=25000, wait_until="domcontentloaded")
        data = json.loads(temp.locator("body").inner_text())
        temp.close()
        log(f"egress {data.get('ip')} | {data.get('city')} | postal {data.get('postal')}")
        return data.get("postal") or None
    except Exception as e:
        log(f"could not resolve postal from IP: {e}")
        return None


def do_birthday(page):
    """Set an adult birthday with human-like behavioral pauses and React state sync."""
    global LAST_ACCOUNT_NAME
    month, day, year = pick_adult_birthday()
    time.sleep(random.uniform(2.5, 4.0))

    for attempt in range(1, 4):
        sels = page.locator("select")
        if sels.count() < 3:
            log("  birthday selects not present yet")
            time.sleep(2)
            continue

        if rejected_dialog_present(page):
            log("  registration rejected dialog present, stopping")
            take_status_snapshot(page, "muse_registration_rejected.png")
            return False

        log(f"birthday {MONTHS[month - 1]} {day}, {year} (age {date.today().year - year})")

        # The name fields render in the profile locale (Polish Imię /
        # Nazwisko here), so take the first two visible text inputs on
        # this screen instead of matching English placeholders.
        try:
            _inputs = page.locator('input[type="text"], input:not([type])')
            _visible = [_inputs.nth(i) for i in range(_inputs.count()) if _inputs.nth(i).is_visible()]
        except Exception:
            _visible = []
        if len(_visible) >= 2:
            first_names = ["Alex", "Jordan", "Taylor", "Morgan", "Casey", "Riley", "Sam", "Chris"]
            last_names = ["Smith", "Johnson", "Williams", "Brown", "Jones", "Miller", "Davis"]
            fn = random.choice(first_names)
            ln = random.choice(last_names)
            LAST_ACCOUNT_NAME = f"{fn} {ln}"
            log(f"  filling name: {fn} {ln}")
            try:
                _visible[0].fill(fn)
                _visible[1].fill(ln)
                page.evaluate("""() => {
                    const ins = [...document.querySelectorAll('input[type="text"], input:not([type])')].filter(e => e.offsetParent !== null).slice(0, 2);
                    for (const el of ins) { el.dispatchEvent(new Event('input', { bubbles: true })); el.dispatchEvent(new Event('change', { bubbles: true })); }
                }""")
            except Exception as e:
                log(f"  name fill error: {e}")

        # Set the birthday option-aware: the selects' DOM order and option
        # values vary by locale (here: [day, month, year], month names in
        # Polish, form defaulting to today). Identify each select by its
        # options, set via select_option, then verify what landed.
        MONTHS_PL = ["styczeń", "luty", "marzec", "kwiecień", "maj", "czerwiec",
                     "lipiec", "sierpień", "wrzesień", "październik", "listopad", "grudzień"]
        try:
            info = page.evaluate("""() => [...document.querySelectorAll('select')].map(s => ({
                visible: s.offsetParent !== null,
                value: s.value,
                n: s.options.length,
                opts: [...s.options].map(o => ({ v: o.value, t: o.textContent.trim() })),
            }))""")
            log("  select layout: " + str([(s["n"], s["value"], s["opts"][0] if s["opts"] else None, s["opts"][-1] if s["opts"] else None) for s in info]))
            sels = page.locator("select")
            targets = {}
            for i, sel in enumerate(info):
                texts = [o["t"] for o in sel["opts"]]
                if any(t.isdigit() and len(t) == 4 for t in texts):
                    for o in sel["opts"]:
                        if o["t"] == str(year) or o["v"] == str(year):
                            targets[i] = o["v"]
                            break
                elif len(sel["opts"]) in (12, 13):
                    # Prefer the exact 1-indexed value, then the localized
                    # month name; only fall back to a 0-indexed value if
                    # neither matches (a single mixed check once picked May
                    # for June, because '5' precedes '6' in option order).
                    names = {MONTHS[month - 1].lower(), MONTHS_PL[month - 1]}
                    for o in sel["opts"]:
                        if o["v"] == str(month) or o["t"].lower() in names:
                            targets[i] = o["v"]
                            break
                    else:
                        for o in sel["opts"]:
                            if o["v"] == str(month - 1):
                                targets[i] = o["v"]
                                break
                elif 28 <= len(sel["opts"]) <= 32:
                    for o in sel["opts"]:
                        if o["t"] == str(day) or o["v"] == str(day):
                            targets[i] = o["v"]
                            break
            log(f"  birthday targets: {targets}")
            for i, val in targets.items():
                try:
                    sels.nth(i).select_option(val, timeout=5000)
                except Exception as e:
                    log(f"  select {i} set error: {e}")
                time.sleep(0.3)
            res = page.evaluate("""() => {
                const sels = [...document.querySelectorAll('select')];
                const btn = document.querySelector('button[data-pel-click="login_birthday_continue_click"]');
                return { values: sels.map(s => s.value), btnDisabled: btn ? btn.disabled : null };
            }""")
        except Exception as e:
            log(f"  birthday set error: {e}")
            time.sleep(1.5)
            continue

        time.sleep(random.uniform(1.0, 1.8))
        # The evaluate returns the values that actually landed plus the
        # button state; a force-click on a disabled button is a silent
        # no-op, so never click blind.
        log(f"  birthday state: values={res.get('values')} btnDisabled={res.get('btnDisabled')}")
        btn = page.locator(BIRTHDAY_BTN).first
        if btn.count() > 0:
            try:
                btn.hover()
                time.sleep(0.5)
            except Exception:
                pass
            # Wait for the button to become enabled (hydration / form
            # validation can lag the selects); only click once it is.
            enabled = False
            for _ in range(20):
                try:
                    if not btn.is_disabled():
                        enabled = True
                        break
                except Exception:
                    break
                time.sleep(0.5)
            if not enabled:
                log("  birthday button never enabled, dumping form state")
                try:
                    state = page.evaluate("""() => {
                        const sels = [...document.querySelectorAll('select')].map(s => s.value);
                        const b = document.querySelector('button[data-pel-click="login_birthday_continue_click"]');
                        const err = [...document.querySelectorAll('*')].filter(e => e.children.length === 0 && /wrong|invalid|required|try again/i.test(e.textContent || '')).slice(0, 3).map(e => e.textContent.trim());
                        return { sels, btnDisabled: b ? b.disabled : null, btnText: b ? b.textContent.trim() : null, err };
                    }""")
                    log(f"  form state: {state}")
                    take_status_snapshot(page, "muse_birthday_stuck.png")
                except Exception as e:
                    log(f"  state dump error: {e}")
                return False
            try:
                btn.click(timeout=5000)
            except Exception as e:
                log(f"  normal click failed ({e}), trying JS click")
                page.evaluate("""() => { const b = document.querySelector('button[data-pel-click="login_birthday_continue_click"]'); if (b) b.click(); }""")
            log("birthday submitted")
            try:
                page.wait_for_function(
                    "() => document.querySelectorAll('select').length < 3 || window.location.pathname.includes('/access') || document.querySelector('button[data-pel-click*=\"disclosure\"]')",
                    timeout=15000,
                )
            except Exception:
                pass
            time.sleep(2)
            popup = page.locator("text=Something went wrong").first
            if popup.count() > 0:
                try:
                    if popup.is_visible():
                        log("  popup: Something went wrong (registration blocked)")
                        take_status_snapshot(page, "muse_birthday_blocked.png")
                        return False
                except Exception:
                    pass
            if rejected_dialog_present(page):
                log("  popup: registration rejected (server 403)")
                take_status_snapshot(page, "muse_registration_rejected.png")
                return False
            if page.locator("select").count() < 3 or "/access" in page.url or page.locator(DISCLOSURE_BTN).count() > 0:
                return True
            log("  birthday form still present, retrying...")

        time.sleep(1.5)

    log("could not set an adult birthday")
    return False


def do_disclosure(page):
    log("accepting the disclosure")
    time.sleep(random.uniform(1.5, 2.5))
    for attempt in range(1, 4):
        if page.locator(CARD_SEL).count() > 0 or "/verification" in page.url:
            log("  already on card verification screen")
            return True
        btn = page.locator(DISCLOSURE_BTN).first
        try:
            if btn.count() == 0 or not btn.is_visible():
                return True
            btn.hover()
            time.sleep(0.3)
            btn.click(force=True, timeout=5000)
        except Exception as e:
            log(f"  disclosure click handled: {e}")
            if page.locator(CARD_SEL).count() > 0 or "/verification" in page.url:
                return True
            time.sleep(1)
            continue

        try:
            page.wait_for_function(
                "() => !document.querySelector('button:has-text(\"Get started\")') || window.location.pathname.includes('/card') || window.location.pathname.includes('/verification') || document.querySelector('input[placeholder*=\"Card number\" i]')",
                timeout=12000,
            )
        except Exception:
            pass
        time.sleep(1.5)
        if page.locator(CARD_SEL).count() > 0 or "/verification" in page.url:
            return True
    return True


def do_card(page, browser, card, expiry, cvv, zip_code):
    log("card verification")
    if not wait_hydrated(page, CARD_SEL, 30):
        log("card field never hydrated")
        return False

    if not zip_code:
        zip_code = get_zip_from_ip(browser)
    if not zip_code:
        log("no ZIP available")
        return False

    for sel, val, name in ((CARD_SEL, card, "card"),
                           (EXP_SEL, str(expiry).replace("/", ""), "expiry"),
                           (CVV_SEL, cvv, "cvv"),
                           (ZIP_SEL, zip_code, "zip")):
        loc = page.locator(sel)
        if loc.count() == 0:
            if name == "zip":
                log("no ZIP field, skipping")
                continue
            log(f"{name} field missing")
            return False
        if not fill_field(page, loc.first, val):
            log(f"could not fill {name}")
            return False
        log(f"  {name} filled")

    btn = page.locator('button:has-text("Confirm")').first
    if btn.count() == 0:
        log("card confirm missing")
        return False
    btn.click()
    log("card submitted, awaiting authorisation")
    return True


def do_redeem(page, invite_code):
    entry = None
    for attempt in range(1, 4):
        log(f"opening settings (attempt {attempt}/3)")
        btn = page.locator(SETTINGS_BTN).first
        if btn.count() == 0:
            log("settings button missing")
            time.sleep(2)
            continue
        try:
            btn.click()
            time.sleep(2)
        except Exception:
            pass

        nav = page.locator(SETTINGS_NAV)
        if nav.count() > 0 and nav.first.is_visible():
            try:
                nav.first.click()
                time.sleep(2.5)
            except Exception:
                pass

        back = page.locator('button[aria-label="Go back"]')
        if back.count() > 0 and back.first.is_visible():
            log("unwinding settings sub-page")
            try:
                back.first.click()
                time.sleep(1.5)
            except Exception:
                pass

        # Wait up to 15s for settings content / token usage skeleton loader to resolve
        deadline = time.time() + 15
        while time.time() < deadline:
            cand = page.locator(REDEEM_ENTRY)
            if cand.count() > 0 and cand.first.is_visible():
                entry = cand.first
                break
            cand_alt = page.locator('button:has-text("Redeem a code"), [role="button"]:has-text("Redeem a code")')
            if cand_alt.count() > 0 and cand_alt.first.is_visible():
                entry = cand_alt.first
                break
            time.sleep(0.5)
        
        if entry:
            break
        time.sleep(1)

    if not entry:
        log("redeem entry point not present")
        return False
    entry.click()
    time.sleep(2.5)

    if not wait_hydrated(page, 'input[aria-label="Invite code"]', 15):
        log("invite field never appeared")
        return False

    log(f"entering invite code {invite_code}")
    inp = page.locator('input[aria-label="Invite code"]').first
    try:
        inp.focus()
        page.keyboard.type(invite_code, delay=60)
    except Exception:
        pass
    page.evaluate(
        f"""() => {{
            const el = document.querySelector('input[aria-label="Invite code"]');
            if (el) {{
                el.value = "{invite_code}";
                el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                el.dispatchEvent(new Event('change', {{ bubbles: true }}));
            }}
        }}"""
    )
    time.sleep(1)

    conf = page.locator('[role="dialog"] button:has-text("Confirm"), button:has-text("Confirm")').first
    if conf.count() == 0:
        log("no confirm in the redeem dialog")
        return False
    conf.click(force=True)
    time.sleep(6)

    dialog = page.locator('[role="dialog"]')
    if dialog.count() > 0:
        result = " ".join(dialog.first.inner_text().split())
        log("result: " + result[:200])
        return "successful" in result.lower() or "tokens" in result.lower()
    return True


def run_all_after_email(page, browser, invite_code, card=None, expiry=None,
                        cvv=None, zip_code=None):
    """Birthday -> card -> workspace -> redeem on an already signed-up page.

    Runs inside the signup browser session, since the signup cookie dies the
    moment the browser that created it is gone.
    """
    card = card or os.getenv("CARD_NUMBER")
    expiry = expiry or os.getenv("CARD_EXPIRY")
    cvv = cvv or os.getenv("CARD_CVV")
    zip_code = zip_code or os.getenv("ZIP_CODE")

    if not card or not expiry or not cvv:
        log("TEST MODE: no card - continuing without card, will stop at card screen")

    log(f"continuing at {page.url}")
    last = None
    birthday_done = False
    disclosure_done = False
    card_done = False
    nav_clicks = {"checkpoint": 0, "login": 0, "chooser": 0}
    captcha_tries = 0

    # Card authorisation alone took ~25s in testing; allow generous headroom.
    for _ in range(120):
        current = screen_of(page)

        dialog_text = dismiss_dialog(page)
        if dialog_text and (
            "aren’t able" in dialog_text
            or "can’t create a new account right now" in dialog_text
            or "unable to add card" in dialog_text.lower()
            or "associated with too many" in dialog_text.lower()
            or "Spróbuj później" in dialog_text
            or "Registration Blocked" in dialog_text
            or "Wystąpił błąd" in dialog_text
        ):
            log(f"terminal dialog encountered: {dialog_text[:120]}")
            take_status_snapshot(page, "muse_rejected.png")
            return False

        # A reCAPTCHA v2 widget can appear on any screen (e.g. the Meta
        # checkpoint). Solve it via the audio challenge before anything else.
        try:
            if page.locator('iframe[title="reCAPTCHA"]').count() > 0:
                if captcha_tries >= 3:
                    log("captcha solve already tried 3x, not retrying")
                else:
                    captcha_tries += 1
                    log("reCAPTCHA widget present, solving via audio")
                    from recaptcha_audio_solver import solve_recaptcha_v2
                    ok, detail = solve_recaptcha_v2(page, max_attempts=4)
                    log(f"captcha solve: ok={ok} detail={detail}")
                    time.sleep(2)
                    continue
        except Exception as e:
            log(f"captcha check error: {e}")

        if current != last:
            log(f"screen: {current}")
            last = current

        if current == "birthday":
            if not do_birthday(page):
                return False
        elif current == "disclosure":
            if not do_disclosure(page):
                return False
        elif current == "card":
            if not card:
                log("CARD SCREEN REACHED - stopping here (no card available)")
                take_status_snapshot(page, "muse_card_screen.png")
                return False
            if not card_done:
                if not do_card(page, browser, card, expiry, cvv, zip_code):
                    return False
                card_done = True
            else:
                time.sleep(1.5)
        elif current == "checkpoint":
            if nav_clicks["checkpoint"] >= 6:
                log("checkpoint Continue clicked 6x without progress")
                take_status_snapshot(page, "muse_checkpoint_stuck.png")
                return False
            nav_clicks["checkpoint"] += 1
            try:
                # The checkpoint Continue is NOT a <button> (the button
                # locator times out while the control is visibly on the
                # page, see muse_checkpoint_stuck.png), so try an exact
                # text match first, then a substring match, then the
                # button locator, then the ARIA role.
                clicked = False
                for sel in (
                    'text="Kontynuuj"',
                    'text=Kontynuuj',
                    'text=Continue',
                    'button:has-text("Kontynuuj"), button:has-text("Continue")',
                ):
                    try:
                        el = page.locator(sel).first
                        if el.is_visible():
                            el.click(timeout=5000)
                            clicked = True
                            break
                    except Exception:
                        continue
                if not clicked:
                    page.get_by_role("button", name="Kontynuuj").first.click(timeout=5000)
            except Exception as e:
                log(f"checkpoint click error: {e}")
            time.sleep(3)
        elif current == "login":
            if nav_clicks["login"] >= 6:
                log("login button clicked 6x without progress")
                take_status_snapshot(page, "muse_login_stuck.png")
                return False
            nav_clicks["login"] += 1
            try:
                btns = page.locator('button:has-text("Zaloguj się"), button:has-text("Log in")')
                visible = [btns.nth(i) for i in range(btns.count()) if btns.nth(i).is_visible()]
                if visible:
                    widest = max(visible, key=lambda b: b.bounding_box()["width"])
                    widest.click(timeout=5000)
            except Exception as e:
                log(f"login click error: {e}")
            time.sleep(3)
        elif current == "chooser":
            if nav_clicks["chooser"] >= 6:
                log("chooser clicked 6x without progress")
                take_status_snapshot(page, "muse_chooser_stuck.png")
                return False
            nav_clicks["chooser"] += 1
            try:
                if LAST_ACCOUNT_NAME:
                    page.locator(f"text={LAST_ACCOUNT_NAME}").first.click(timeout=5000)
                else:
                    log("chooser: no account name known, cannot click")
            except Exception as e:
                log(f"chooser click error: {e}")
            time.sleep(3)
        elif current in ("workspace", "redeem_entry", "redeem_input"):
            break
        time.sleep(1.5)

    if screen_of(page) not in ("workspace", "redeem_entry", "redeem_input"):
        log(f"workspace never loaded (url {page.url})")
        take_status_snapshot(page, "muse_no_workspace.png")
        return False
    log("workspace loaded")

    if not invite_code:
        log("no invite code configured, stopping here")
        return True

    if not do_redeem(page, invite_code):
        take_status_snapshot(page, "muse_redeem_failed.png")
        return False

    log("redeemed")
    return True


def run_automation(card, expiry, cvv, invite_code, zip_code=None):
    playwright, browser, page = _connect()
    try:
        log(f"starting at {page.url}")
        last = None
        birthday_done = False
        disclosure_done = False
        card_done = False

        # Card authorisation alone took ~25s in testing; allow generous headroom.
        for _ in range(60):
            current = screen_of(page)

            if dismiss_dialog(page):
                # A rejection here kills the run; anything else is transient.
                if "aren’t able" in (page.locator('[role="dialog"]').first.inner_text()
                                     if page.locator('[role="dialog"]').count() else ""):
                    return False

            if current != last:
                log(f"screen: {current}")
                last = current

            if current == "birthday":
                if not birthday_done:
                    if not do_birthday(page):
                        return False
                    birthday_done = True
                else:
                    time.sleep(1.5)
            elif current == "disclosure":
                if not do_disclosure(page):
                    return False
            elif current == "card":
                if not card_done:
                    if not do_card(page, browser, card, expiry, cvv, zip_code):
                        return False
                    card_done = True
                else:
                    time.sleep(1.5)
            elif current in ("workspace", "redeem_entry", "redeem_input"):
                break
            time.sleep(1.5)

        if screen_of(page) == "otp":
            log("never got past the OTP screen")
            take_status_snapshot(page, "muse_stuck_otp.png")
            return False
        if "/access/" in page.url or screen_of(page) not in ("workspace", "redeem_entry", "redeem_input"):
            log(f"workspace never loaded (url {page.url})")
            take_status_snapshot(page, "muse_no_workspace.png")
            return False
        log("workspace loaded")

        if not invite_code:
            log("no invite code configured, stopping here")
            return True

        if not do_redeem(page, invite_code):
            take_status_snapshot(page, "muse_redeem_failed.png")
            return False

        log("redeemed")
        return True
    finally:
        playwright.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="End-to-End Muse.ai Provisioning")
    parser.add_argument("--card", default=os.getenv("CARD_NUMBER"))
    parser.add_argument("--expiry", default=os.getenv("CARD_EXPIRY"))
    parser.add_argument("--cvv", default=os.getenv("CARD_CVV"))
    parser.add_argument("--zip", default=os.getenv("ZIP_CODE"))
    parser.add_argument("--invite", default=os.getenv("INVITE_CODE"))
    parser.add_argument("--account", default=None, help="Ledger address to mark active")

    args = parser.parse_args()
    if not args.card or not args.expiry or not args.cvv:
        log("--card, --expiry and --cvv (or env vars) are required")
        sys.exit(1)

    if run_automation(args.card, args.expiry, args.cvv, args.invite, args.zip):
        if args.account:
            accounts.set_status(args.account, "active")
            log(f"marked {args.account} active")
        sys.exit(0)

    if args.account:
        accounts.set_status(args.account, "failed:onboarding")
    sys.exit(1)
