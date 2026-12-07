"""Automatic reCAPTCHA v2 solver (audio challenge) for ShardBrowser.

Playwright-side, free/open-source only, no API keys, no paid service:
the audio challenge MP3 is downloaded and transcribed locally with
OpenAI Whisper (base.en, CPU, fully offline), then the transcript is
typed into the challenge and verified. Google's free Web Speech API
(no key) is the fallback if Whisper is unavailable.

NOTE (verified 2026-12-07 on the demo page): current reCAPTCHA audio
challenges speak PHRASES ("a really good example", "history report,
providing..."), not digit strings. The digit-extraction approach is
dead; the solver submits the full cleaned transcript.

Wiring
------
* ``solve_recaptcha_v2(page, max_attempts=3)`` works on ANY Playwright
  page that already shows a reCAPTCHA v2 widget. It clicks the
  "I'm not a robot" checkbox, switches to the audio challenge, and
  solves it. Returns (ok, detail) where detail is a short string.
* Running this file directly launches a FRESH ShardBrowser test
  profile (it never reads or writes the repo's shard_profile_id.txt
  and never touches the live profile) and verifies the solver
  against Google's demo page, https://www.google.com/recaptcha/api2/demo.

Usage (demo test):
    /tmp/shardx-venv/bin/python recaptcha_audio_solver.py [--url URL] [--attempts N]

Usage (from another Playwright script, e.g. the resume flow):
    from recaptcha_audio_solver import solve_recaptcha_v2
    ok, detail = solve_recaptcha_v2(page)
"""

import argparse
import io
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

import speech_recognition as sr
from pydub import AudioSegment

# ---------------------------------------------------------------------------
# Transcription
# ---------------------------------------------------------------------------

def clean_answer(text):
    """Transcript -> the answer string to type: lowercase, no punctuation."""
    if not text:
        return ""
    text = text.lower()
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


_WHISPER_MODEL = None


def _whisper_transcribe(mp3_bytes):
    """Transcribe with local Whisper base.en. Returns (text, err)."""
    global _WHISPER_MODEL
    try:
        import whisper
    except Exception as e:
        return "", f"whisper unavailable: {e}"
    try:
        if _WHISPER_MODEL is None:
            _WHISPER_MODEL = whisper.load_model("base.en")
    except Exception as e:
        return "", f"whisper model load failed: {e}"
    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
        tmp.write(mp3_bytes)
        path = tmp.name
    try:
        r = _WHISPER_MODEL.transcribe(path, fp16=False, language="en")
        text = (r.get("text") or "").strip()
        if text:
            return text, ""
        r = _WHISPER_MODEL.transcribe(path, fp16=False)
        return (r.get("text") or "").strip(), ""
    except Exception as e:
        return "", f"whisper error: {e}"
    finally:
        try:
            Path(path).unlink(missing_ok=True)
        except Exception:
            pass


def _google_transcribe(mp3_bytes):
    """Fallback: SpeechRecognition + Google free Web Speech API (no key).

    Returns (raw_text, err). Tries English, then Polish.
    """
    recognizer = sr.Recognizer()
    try:
        audio = AudioSegment.from_file(io.BytesIO(mp3_bytes), format="mp3")
        audio = audio.set_frame_rate(16000).set_channels(1)
    except Exception as e:
        return "", f"mp3 decode failed: {e}"
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        wav_path = tmp.name
    try:
        audio.export(wav_path, format="wav")
        with sr.AudioFile(wav_path) as source:
            data = recognizer.record(source)
        last_err = "unintelligible"
        for lang in ("en-US", "pl-PL"):
            try:
                raw = recognizer.recognize_google(data, language=lang)
            except sr.UnknownValueError:
                last_err = "unintelligible"
                continue
            except sr.RequestError as e:
                return "", f"speech api request failed: {e}"
            if raw:
                return raw, ""
        return "", last_err
    except Exception as e:
        return "", f"transcribe error: {e}"
    finally:
        try:
            Path(wav_path).unlink(missing_ok=True)
        except Exception:
            pass


def transcribe_mp3(mp3_bytes):
    """Transcribe reCAPTCHA audio (MP3 bytes) -> (answer, raw, err, engine).

    The answer is the cleaned full transcript (phrases, not digits).
    Whisper base.en first (offline), Google Web Speech as fallback.
    """
    raw, err = _whisper_transcribe(mp3_bytes)
    if raw:
        return clean_answer(raw), raw, "", "whisper-base.en"
    raw, err = _google_transcribe(mp3_bytes)
    if raw:
        return clean_answer(raw), raw, "", "google-webspeech"
    return "", raw, err or "empty transcription", ""


# ---------------------------------------------------------------------------
# Solver (works on any Playwright page with a v2 widget)
# ---------------------------------------------------------------------------

def _anchor(page, anchor_frame=None):
    # anchor_frame: a Playwright Frame object found by walking the frame
    # tree (needed when the widget is nested inside another iframe, e.g.
    # Meta's referer_frame, or served as reCAPTCHA Enterprise).
    if anchor_frame is not None:
        return anchor_frame
    return page.frame_locator("iframe[src*='api2/anchor']")


def _challenge(page, challenge_frame=None):
    if challenge_frame is not None:
        return challenge_frame
    return page.frame_locator("iframe[src*='api2/bframe']")


def _checkbox_checked(page, anchor_frame=None):
    try:
        state = _anchor(page, anchor_frame).locator(".recaptcha-checkbox").get_attribute(
            "aria-checked", timeout=3000
        )
        return state == "true"
    except Exception:
        return False


def _challenge_text(page, challenge_frame=None):
    try:
        return _challenge(page, challenge_frame).locator("body").inner_text(timeout=3000)
    except Exception:
        return ""


def _audio_src(page, challenge_frame=None):
    try:
        return _challenge(page, challenge_frame).locator("#audio-source").get_attribute(
            "src", timeout=3000
        )
    except Exception:
        return None


def _wait_audio_src(page, timeout=15, different_from=None, challenge_frame=None):
    for _ in range(timeout):
        src = _audio_src(page, challenge_frame)
        if src and src != different_from:
            return src
        time.sleep(1)
    return None


def solve_recaptcha_v2(page, max_attempts=3, log=print, save_dir=None,
                       anchor_frame=None, challenge_frame=None):
    """Solve a reCAPTCHA v2 widget on `page` via the audio challenge.

    Returns (ok, detail). ok=True means the checkbox is checked.
    save_dir, if given, keeps each downloaded challenge MP3 for diagnosis.
    anchor_frame/challenge_frame: Playwright Frame objects for the widget
    when it is nested (found by walking the frame tree); otherwise the
    standard top-level api2/anchor + api2/bframe iframes are used.
    """
    log("[solver] clicking the checkbox")
    try:
        _anchor(page, anchor_frame).locator(".recaptcha-checkbox-border").click(timeout=10000)
    except Exception as e:
        return False, f"checkbox click failed: {e}"

    # Either it passes straight away, or the challenge iframe appears.
    for _ in range(20):
        if _checkbox_checked(page, anchor_frame):
            return True, "passed without challenge"
        try:
            if _challenge(page, challenge_frame).locator("#recaptcha-audio-button").count() > 0:
                break
        except Exception:
            pass
        time.sleep(1)
    if _checkbox_checked(page, anchor_frame):
        return True, "passed without challenge"
    try:
        if _challenge(page, challenge_frame).locator("#recaptcha-audio-button").count() == 0:
            return False, "no challenge iframe appeared"
    except Exception as e:
        return False, f"challenge wait failed: {e}"

    last_audio_url = None
    for attempt in range(1, max_attempts + 1):
        log(f"[solver] attempt {attempt}/{max_attempts}")
        audio_url = _audio_src(page, challenge_frame)
        if not audio_url:
            # Not in audio mode yet: switch from the image challenge.
            # (Once the audio UI is open the audio button is hidden, so
            # it must NOT be clicked again on later attempts.)
            log("[solver] opening audio challenge")
            try:
                _challenge(page, challenge_frame).locator("#recaptcha-audio-button").click(timeout=8000)
            except Exception as e:
                return False, f"audio button click failed: {e}"
            audio_url = _wait_audio_src(page, timeout=15, challenge_frame=challenge_frame)
            if not audio_url:
                text = _challenge_text(page, challenge_frame)
                log(f"[solver] no audio source; challenge text: {text[:300]!r}")
                lowered = text.lower()
                if ("try again later" in lowered or "automated queries" in lowered
                        or "spróbuj ponownie" in lowered or "ponownie później" in lowered
                        or "zautomatyzowane zapytania" in lowered):
                    return False, "google is withholding the audio challenge on this IP/browser"
                return False, "no audio source appeared"
        if audio_url == last_audio_url:
            # Same audio as last time (empty transcription or a failed
            # verify did not rotate it): force a fresh one.
            log("[solver] same audio as before, reloading for a fresh one")
            try:
                _challenge(page, challenge_frame).locator("#recaptcha-reload-button").click(timeout=5000)
            except Exception:
                pass
            time.sleep(2)
            audio_url = _wait_audio_src(page, timeout=15, different_from=last_audio_url, challenge_frame=challenge_frame)
            if not audio_url:
                return False, "no fresh audio after reload"
        last_audio_url = audio_url
        log(f"[solver] downloading audio ({len(audio_url)}-char url)")
        try:
            resp = page.context.request.get(audio_url, timeout=30000)
            if resp.status != 200:
                return False, f"audio download http {resp.status}"
            mp3 = resp.body()
        except Exception as e:
            return False, f"audio download failed: {e}"
        if save_dir:
            try:
                Path(save_dir).mkdir(parents=True, exist_ok=True)
                (Path(save_dir) / f"attempt_{attempt}.mp3").write_bytes(mp3)
            except Exception:
                pass
        log(f"[solver] audio {len(mp3)} bytes, transcribing")
        answer, raw, err, engine = transcribe_mp3(mp3)
        log(f"[solver] transcription engine={engine} raw={raw!r} answer={answer!r} err={err!r}")
        if not answer:
            log("[solver] empty transcription, next attempt gets fresh audio")
            time.sleep(1)
            continue
        try:
            _challenge(page, challenge_frame).locator("#audio-response").fill(answer, timeout=8000)
            _challenge(page, challenge_frame).locator("#recaptcha-verify-button").click(timeout=8000)
        except Exception as e:
            return False, f"answer submit failed: {e}"
        time.sleep(4)
        if _checkbox_checked(page, anchor_frame):
            return True, f"solved via audio on attempt {attempt} (answer={answer!r}, engine={engine})"
        text = _challenge_text(page, challenge_frame)
        if "try again" in text.lower():
            log("[solver] wrong answer, new audio next attempt")
            continue
        # Challenge may still be open (new audio) or the widget reloaded.
        if _challenge(page, challenge_frame).locator("#audio-response").count() > 0:
            log("[solver] still challenged, new audio next attempt")
            continue
        return False, "challenge closed without success"
    return False, f"all {max_attempts} audio attempts failed"


# ---------------------------------------------------------------------------
# Demo harness: fresh ShardBrowser profile, Google demo page
# ---------------------------------------------------------------------------

LIVE_PROFILE_ID = "1a02b6c28d6d41f18bbe3b9d744d6211"  # never touch this one
DEMO_URL = "https://www.google.com/recaptcha/api2/demo"


def run_demo(url=DEMO_URL, attempts=3):
    """Launch a fresh-profile ShardBrowser, solve the demo, report."""
    from shardx import ShardX
    from playwright.sync_api import sync_playwright

    sdk = ShardX()
    profile = sdk.create_profile(platform="Windows")
    assert profile.id != LIVE_PROFILE_ID, "refusing to use the live profile"
    print(f"[demo] fresh test profile: {profile.id}")
    bsess = None
    try:
        bsess = sdk.launch(
            profile,
            cdp=True,
            headless=True,
            proxy=None,
            extra_args=[
                "--window-size=1440,900",
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ],
        )
        if not bsess.cdp_url:
            print("[demo] CDP endpoint unavailable")
            return False
        print(f"[demo] browser pid {bsess.pid}")
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(bsess.cdp_url)
            page = browser.contexts[0].pages[0]
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            time.sleep(3)
            print(f"[demo] page: {page.url} | title: {page.title()}")
            t0 = time.time()
            ok, detail = solve_recaptcha_v2(
                page, max_attempts=attempts, save_dir="/tmp/captcha_audio"
            )
            dt = time.time() - t0
            print(f"[demo] solver: ok={ok} detail={detail} ({dt:.1f}s)")
            # The demo shows "Verification Success" once the widget is
            # solved and the form submitted.
            success = False
            if ok:
                try:
                    submit = page.locator("#recaptcha-demo-submit")
                    n = submit.count()
                    en = submit.is_enabled() if n else False
                    print(f"[demo] submit button: count={n} enabled={en}")
                    if n > 0:
                        submit.click(timeout=5000)
                        time.sleep(3)
                        print(f"[demo] after submit url={page.url}")
                except Exception as e:
                    print(f"[demo] demo submit click: {e}")
                try:
                    body = page.locator("body").inner_text(timeout=5000)
                    # The demo localizes the success line (Polish here,
                    # from the VPS IP geo): "Weryfikacja przebiegła
                    # pomyślnie" == "Verification Success".
                    low = body.lower()
                    success = ("verification success" in low) or (
                        "weryfikacja przebieg" in low and "pomy" in low
                    )
                    if success:
                        i = body.lower().find("verification success")
                        print(f"[demo] success context: {body[max(0, i - 60):i + 60]!r}")
                    else:
                        print(f"[demo] body tail: {body[-300:]!r}")
                except Exception as e:
                    print(f"[demo] body read: {e}")
            print(f"[demo] RESULT widget_ok={ok} page_success={success} solved={ok and success}")
            return ok
    finally:
        if bsess is not None:
            try:
                bsess.stop()
            except Exception:
                pass
        # Remove only the test profile we created, never anything else.
        prof_dir = Path.home() / ".cache" / "shardx-sdk" / "profiles" / profile.id
        if prof_dir.name == profile.id and prof_dir.exists():
            shutil.rmtree(prof_dir, ignore_errors=True)
            print(f"[demo] removed test profile dir {prof_dir}")
        print("[demo] browser stopped")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=DEMO_URL)
    ap.add_argument("--attempts", type=int, default=3)
    args = ap.parse_args()
    sys.exit(0 if run_demo(args.url, args.attempts) else 1)
