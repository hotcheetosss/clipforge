"""Post through the real website using a saved browser login (no API keys, no developer apps).

Linking: a normal browser window opens with a dedicated profile, you sign in yourself,
close the window. The session stays in data/browser/<profile>. Posting re-opens that
profile with Playwright and clicks through the site's own upload form.
"""
import os
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path

from .config import DATA, load_settings

PROFILES = DATA / "browser"
DEBUG = DATA / "debug"
PROFILES.mkdir(parents=True, exist_ok=True)
DEBUG.mkdir(parents=True, exist_ok=True)

LOGIN = {
    "instagram": {"url": "https://www.instagram.com/accounts/login/",
                  "site": "https://www.instagram.com", "cookies": ["sessionid"]},
    "tiktok": {"url": "https://www.tiktok.com/login",
               "site": "https://www.tiktok.com", "cookies": ["sessionid", "sessionid_ss"]},
    "youtube": {"url": "https://accounts.google.com/ServiceLogin?service=youtube&continue="
                       "https%3A%2F%2Fstudio.youtube.com%2F",
                "site": "https://www.youtube.com", "cookies": ["SAPISID", "__Secure-3PAPISID", "LOGIN_INFO"]},
}

BROWSERS = {
    "msedge": [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
               r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"],
    "chrome": [r"C:\Program Files\Google\Chrome\Application\chrome.exe",
               os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe")],
}

_locks = {}
_locks_guard = threading.Lock()
PENDING = {}  # token -> {"status","platform","name","profile","error","account_id"}


def _lock(profile):
    with _locks_guard:
        return _locks.setdefault(profile, threading.Lock())


def browser_exe(name):
    for p in BROWSERS.get(name, []):
        if os.path.exists(p):
            return p
    for n, paths in BROWSERS.items():
        for p in paths:
            if os.path.exists(p):
                return p
    raise RuntimeError("Не найден Microsoft Edge или Google Chrome")


def _channel(exe):
    return "chrome" if "chrome.exe" in exe.lower() else "msedge"


# ------------------------------------------------------------------ linking
def start_login(platform, name, on_done):
    """Open a plain browser window for the user to sign in. Returns a token to poll."""
    if platform not in LOGIN:
        raise RuntimeError("Для этой платформы вход через браузер не поддерживается")
    s = load_settings()
    exe = browser_exe(s.get("browser", "msedge"))
    profile = PROFILES / f"{platform}-{uuid.uuid4().hex[:8]}"
    profile.mkdir(parents=True)
    token = uuid.uuid4().hex
    PENDING[token] = {"status": "waiting", "platform": platform, "name": name, "profile": str(profile),
                      "browser": _channel(exe)}

    def run():
        try:
            proc = subprocess.Popen([exe, f"--user-data-dir={profile}", "--no-first-run",
                                     "--no-default-browser-check", "--new-window", LOGIN[platform]["url"]])
            proc.wait()  # user closes the window when done
            time.sleep(1.5)
            PENDING[token]["status"] = "checking"
            ok = check_login(platform, str(profile), _channel(exe))
            if not ok:
                PENDING[token].update(status="error", error="Вход не обнаружен. Войдите в аккаунт и только потом закройте окно.")
                return
            PENDING[token]["account_id"] = on_done(PENDING[token])
            PENDING[token]["status"] = "done"
        except Exception as e:
            PENDING[token].update(status="error", error=str(e)[:400])

    threading.Thread(target=run, daemon=True).start()
    return token


def _launch(p, profile, channel, headless):
    return p.chromium.launch_persistent_context(
        profile, channel=channel, headless=headless, viewport={"width": 1366, "height": 900},
        ignore_default_args=["--enable-automation"],
        args=["--disable-blink-features=AutomationControlled", "--no-first-run",
              "--no-default-browser-check"])


def check_login(platform, profile, channel="msedge"):
    from playwright.sync_api import sync_playwright
    with _lock(profile), sync_playwright() as p:
        ctx = _launch(p, profile, channel, True)
        try:
            names = {c["name"] for c in ctx.cookies(LOGIN[platform]["site"])}
        finally:
            ctx.close()
    return any(n in names for n in LOGIN[platform]["cookies"])


# ------------------------------------------------------------------ helpers
def _rx(*words):
    return re.compile(r"^\s*(" + "|".join(re.escape(w) for w in words) + r")\s*$", re.I)


def _click_if(page, locator, timeout=2500):
    try:
        locator.first.wait_for(state="visible", timeout=timeout)
        locator.first.click()
        return True
    except Exception:
        return False


def _btn(page, *words):
    return page.get_by_role("button", name=_rx(*words))


def _guard_login(page, platform):
    u = page.url
    if "login" in u or "accounts.google.com" in u or "signin" in u:
        raise RuntimeError("Сессия истекла — переподключите аккаунт (войдите заново)")


# ------------------------------------------------------------------ Instagram
def _instagram(page, path, title, caption, opts):
    page.goto("https://www.instagram.com/", wait_until="domcontentloaded")
    page.wait_for_timeout(3000)
    _guard_login(page, "instagram")
    for _ in range(2):
        _click_if(page, _btn(page, "Not Now", "Не сейчас"), 1500)
    create = page.locator('svg[aria-label="New post"], svg[aria-label="Новая публикация"], '
                          'svg[aria-label="Create"], svg[aria-label="Создать"]')
    create.first.wait_for(timeout=20000)
    create.first.click()
    _click_if(page, page.get_by_text(_rx("Post", "Публикация")), 2500)
    fin = page.locator('input[type="file"]')
    fin.first.wait_for(state="attached", timeout=20000)
    fin.first.set_input_files(path)
    _click_if(page, _btn(page, "OK", "ОК"), 6000)
    # crop: keep original 9:16
    try:
        crop = page.locator('svg[aria-label="Select crop"], svg[aria-label="Выбрать размер и обрезку"]')
        crop.first.click(timeout=8000)
        page.get_by_text(_rx("Original", "Оригинал")).first.click(timeout=3000)
    except Exception:
        pass
    for _ in range(2):
        _btn(page, "Next", "Далее").first.click(timeout=30000)
        page.wait_for_timeout(2000)
    box = page.locator('div[contenteditable="true"][role="textbox"]')
    box.first.click(timeout=20000)
    page.keyboard.insert_text(caption[:2200])
    page.wait_for_timeout(800)
    _btn(page, "Share", "Поделиться").first.click(timeout=20000)
    page.get_by_text(re.compile(r"(has been shared|been shared|опубликован|размещен|поделились)", re.I)) \
        .first.wait_for(timeout=10 * 60 * 1000)
    return {"status": "shared"}


# ------------------------------------------------------------------ TikTok
def _tiktok(page, path, title, caption, opts):
    page.goto("https://www.tiktok.com/tiktokstudio/upload?from=upload", wait_until="domcontentloaded")
    page.wait_for_timeout(4000)
    _guard_login(page, "tiktok")
    fin = page.locator('input[type="file"]')
    fin.first.wait_for(state="attached", timeout=30000)
    fin.first.set_input_files(path)
    ed = page.locator('div[contenteditable="true"]')
    ed.first.wait_for(state="visible", timeout=120000)
    ed.first.click()
    page.keyboard.press("Control+A")
    page.keyboard.press("Delete")
    page.keyboard.insert_text(caption[:2000])
    page.keyboard.press("Escape")
    post = page.locator('button[data-e2e="post_video_button"]')
    deadline = time.time() + 15 * 60
    while time.time() < deadline:  # wait until upload finished and button active
        try:
            if post.first.is_visible() and post.first.is_enabled() and \
                    post.first.get_attribute("aria-disabled") != "true" and \
                    post.first.get_attribute("data-disabled") != "true":
                break
        except Exception:
            pass
        page.wait_for_timeout(2000)
    else:
        raise RuntimeError("TikTok: видео не загрузилось за 15 минут")
    page.wait_for_timeout(1500)
    post.first.click()
    _click_if(page, _btn(page, "Post now", "Опубликовать сейчас", "Опубликовать"), 6000)
    deadline = time.time() + 5 * 60
    while time.time() < deadline:
        if "/tiktokstudio/content" in page.url:
            return {"status": "posted"}
        try:
            if page.get_by_text(re.compile(r"(video (has been )?(uploaded|posted|published)|"
                                           r"видео (опубликовано|загружено))", re.I)).first.is_visible():
                return {"status": "posted"}
        except Exception:
            pass
        page.wait_for_timeout(2000)
    raise RuntimeError("TikTok: не дождались подтверждения публикации")


# ------------------------------------------------------------------ YouTube
def _youtube(page, path, title, caption, opts):
    page.goto("https://www.youtube.com/upload", wait_until="domcontentloaded")
    page.wait_for_timeout(4000)
    _guard_login(page, "youtube")
    fin = page.locator('input[type="file"]')
    fin.first.wait_for(state="attached", timeout=60000)
    fin.first.set_input_files(path)
    t = page.locator("#title-textarea #textbox")
    t.first.wait_for(state="visible", timeout=120000)
    t.first.click()
    page.keyboard.press("Control+A")
    page.keyboard.insert_text((title or Path(path).stem)[:100])
    d = page.locator("#description-textarea #textbox")
    d.first.click()
    desc = caption if "#shorts" in caption.lower() else caption + "\n#Shorts"
    page.keyboard.insert_text(desc[:4900])
    page.locator('tp-yt-paper-radio-button[name="VIDEO_MADE_FOR_KIDS_NOT_MFK"]').first.click(timeout=20000)
    url = None
    try:
        url = page.locator(".video-url-fadeable a, a.ytcp-video-info").first.get_attribute("href", timeout=15000)
    except Exception:
        pass
    for _ in range(3):
        page.locator("#next-button").first.click(timeout=30000)
        page.wait_for_timeout(1500)
    vis = (opts.get("privacy") or "PUBLIC").upper()
    page.locator(f'tp-yt-paper-radio-button[name="{vis}"]').first.click(timeout=20000)
    # do not close before the upload itself is finished
    deadline = time.time() + 30 * 60
    label = page.locator("ytcp-video-upload-progress .progress-label, .progress-label")
    done_rx = re.compile(r"(upload complete|complete|завершен|processing|обработк|checks|проверк)", re.I)
    while time.time() < deadline:
        try:
            txt = label.first.inner_text(timeout=3000)
        except Exception:
            txt = ""
        if done_rx.search(txt):
            break
        page.wait_for_timeout(3000)
    else:
        raise RuntimeError("YouTube: загрузка не завершилась за 30 минут")
    page.locator("#done-button").first.click(timeout=30000)
    page.wait_for_timeout(5000)
    _click_if(page, page.locator("#close-button"), 5000)
    return {"status": "published", "url": url}


FLOWS = {"instagram": _instagram, "tiktok": _tiktok, "youtube": _youtube}


def publish(platform, creds, path, title, caption):
    from playwright.sync_api import sync_playwright
    s = load_settings()
    profile = creds["profile"]
    channel = creds.get("browser") or "msedge"
    with _lock(profile), sync_playwright() as p:
        ctx = _launch(p, profile, channel, headless=not s.get("show_browser"))
        names = {c["name"] for c in ctx.cookies(LOGIN[platform]["site"])}
        if not any(n in names for n in LOGIN[platform]["cookies"]):
            ctx.close()
            raise RuntimeError("Сессия истекла — переподключите аккаунт (войдите заново)")
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            return FLOWS[platform](page, str(Path(path).resolve()), title, caption, creds)
        except Exception as e:
            shot = DEBUG / f"{platform}-{int(time.time())}.png"
            try:
                page.screenshot(path=str(shot), full_page=True)
            except Exception:
                shot = None
            msg = str(e).split("\n")[0][:500]
            raise RuntimeError(f"{msg}" + (f"\nСкриншот: /media/debug/{shot.name}" if shot else ""))
        finally:
            page.wait_for_timeout(1500)
            ctx.close()
