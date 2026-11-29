"""Social network publishers.

Each publisher receives (creds, video_path, title, caption) and returns a dict result.
Credentials are stored per account in the local SQLite DB (personal use only).
"""
import json
import math
import os
import time
from pathlib import Path

import requests

from .config import SECRETS

PLATFORMS = {
    "youtube": {
        "label": "YouTube Shorts",
        "fields": [
            {"key": "privacy", "label": "Приватность", "type": "select",
             "options": ["public", "unlisted", "private"], "default": "public"},
            {"key": "category_id", "label": "Категория (ID)", "default": "22"},
        ],
        "help": "Подключается через Google OAuth: загрузите client_secret.json (OAuth Desktop App "
                "из Google Cloud Console с включённым YouTube Data API v3) — откроется окно входа.",
    },
    "tiktok": {
        "label": "TikTok",
        "fields": [
            {"key": "access_token", "label": "Access token (scope video.publish или video.upload)", "secret": True},
            {"key": "refresh_token", "label": "Refresh token (необязательно)", "secret": True},
            {"key": "client_key", "label": "Client key (для обновления токена)"},
            {"key": "client_secret", "label": "Client secret", "secret": True},
            {"key": "mode", "label": "Режим", "type": "select", "options": ["direct", "inbox"],
             "default": "direct"},
            {"key": "privacy_level", "label": "Приватность", "type": "select",
             "options": ["SELF_ONLY", "PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR"],
             "default": "SELF_ONLY"},
        ],
        "help": "TikTok Content Posting API. Неаудированные приложения могут публиковать только "
                "SELF_ONLY. Режим inbox — видео приходит в черновики/уведомления TikTok.",
    },
    "instagram": {
        "label": "Instagram Reels",
        "fields": [
            {"key": "access_token", "label": "Access token (из Meta for Developers → Instagram API → Generate token)", "secret": True},
            {"key": "ig_user_id", "label": "Instagram User ID (необязательно — определится сам)"},
            {"key": "api_host", "label": "Способ входа", "type": "select",
             "options": ["graph.instagram.com", "graph.facebook.com"], "default": "graph.instagram.com"},
            {"key": "api_version", "label": "Версия Graph API", "default": "v23.0"},
            {"key": "share_to_feed", "label": "Показывать в ленте", "type": "select",
             "options": ["true", "false"], "default": "true"},
        ],
        "help": "Нужен профессиональный аккаунт Instagram (Автор или Бизнес). Токен берётся в Meta for "
                "Developers, продлевается автоматически. Reels загружаются прямо с компьютера.",
    },
    "telegram": {
        "label": "Telegram канал",
        "fields": [
            {"key": "bot_token", "label": "Bot token (от @BotFather)", "secret": True},
            {"key": "chat_id", "label": "Chat ID или @username канала"},
        ],
        "help": "Бот должен быть админом канала. Лимит Bot API — 50 МБ на видео.",
    },
}


class PublishError(RuntimeError):
    pass


def _check(r, what):
    if r.status_code >= 400:
        raise PublishError(f"{what}: HTTP {r.status_code} {r.text[:600]}")
    try:
        return r.json()
    except ValueError:
        return {}


# ------------------------------------------------------------------ YouTube
YT_SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
             "https://www.googleapis.com/auth/youtube.readonly"]


def youtube_oauth(client_config: dict) -> dict:
    """Run installed-app OAuth in the local browser. Returns creds dict to store."""
    from google_auth_oauthlib.flow import InstalledAppFlow
    flow = InstalledAppFlow.from_client_config(client_config, YT_SCOPES)
    creds = flow.run_local_server(port=0, open_browser=True, prompt="consent",
                                  authorization_prompt_message="", timeout_seconds=300)
    data = json.loads(creds.to_json())
    name = "YouTube"
    try:
        from googleapiclient.discovery import build
        yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
        ch = yt.channels().list(part="snippet", mine=True).execute()
        if ch.get("items"):
            name = ch["items"][0]["snippet"]["title"]
    except Exception:
        pass
    return {"token": data, "privacy": "public", "category_id": "22", "_name": name}


def _yt_creds(creds, on_update):
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    c = Credentials.from_authorized_user_info(creds["token"], YT_SCOPES)
    if not c.valid and c.refresh_token:
        c.refresh(Request())
        creds["token"] = json.loads(c.to_json())
        on_update(creds)
    return c


def publish_youtube(creds, path, title, caption, on_update):
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload
    c = _yt_creds(creds, on_update)
    yt = build("youtube", "v3", credentials=c, cache_discovery=False)
    t = (title or Path(path).stem)[:95]
    if "#shorts" not in (t + caption).lower():
        caption = caption + "\n#Shorts"
    tags = [w.lstrip("#") for w in caption.split() if w.startswith("#")][:15]
    body = {
        "snippet": {"title": t, "description": caption[:4900], "tags": tags,
                    "categoryId": str(creds.get("category_id") or "22")},
        "status": {"privacyStatus": creds.get("privacy", "public"), "selfDeclaredMadeForKids": False},
    }
    media = MediaFileUpload(path, mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    vid = resp["id"]
    return {"id": vid, "url": f"https://youtube.com/shorts/{vid}"}


# ------------------------------------------------------------------ TikTok
TT = "https://open.tiktokapis.com"


def _tt_refresh(creds, on_update):
    if not (creds.get("refresh_token") and creds.get("client_key") and creds.get("client_secret")):
        return False
    r = requests.post(f"{TT}/v2/oauth/token/", data={
        "client_key": creds["client_key"], "client_secret": creds["client_secret"],
        "grant_type": "refresh_token", "refresh_token": creds["refresh_token"]},
        headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=30)
    d = _check(r, "TikTok refresh")
    if d.get("access_token"):
        creds["access_token"] = d["access_token"]
        creds["refresh_token"] = d.get("refresh_token", creds["refresh_token"])
        on_update(creds)
        return True
    return False


def publish_tiktok(creds, path, title, caption, on_update, _retry=True):
    size = os.path.getsize(path)
    MB = 1024 * 1024
    if size <= 64 * MB:
        chunk, count = size, 1
    else:
        chunk = 10 * MB
        count = size // chunk
    inbox = creds.get("mode") == "inbox"
    url = f"{TT}/v2/post/publish/inbox/video/init/" if inbox else f"{TT}/v2/post/publish/video/init/"
    body = {"source_info": {"source": "FILE_UPLOAD", "video_size": size,
                            "chunk_size": chunk, "total_chunk_count": count}}
    if not inbox:
        body["post_info"] = {"title": caption[:2200], "privacy_level": creds.get("privacy_level", "SELF_ONLY"),
                             "disable_duet": False, "disable_comment": False, "disable_stitch": False,
                             "video_cover_timestamp_ms": 1000}
    h = {"Authorization": f"Bearer {creds['access_token']}", "Content-Type": "application/json; charset=UTF-8"}
    r = requests.post(url, json=body, headers=h, timeout=60)
    if r.status_code == 401 and _retry and _tt_refresh(creds, on_update):
        return publish_tiktok(creds, path, title, caption, on_update, _retry=False)
    d = _check(r, "TikTok init")
    if d.get("error", {}).get("code") not in (None, "ok"):
        raise PublishError(f"TikTok: {d['error']}")
    pid = d["data"]["publish_id"]
    up = d["data"]["upload_url"]
    with open(path, "rb") as f:
        for i in range(count):
            startb = i * chunk
            endb = size - 1 if i == count - 1 else startb + chunk - 1
            f.seek(startb)
            data = f.read(endb - startb + 1)
            rr = requests.put(up, data=data, timeout=600, headers={
                "Content-Type": "video/mp4", "Content-Length": str(len(data)),
                "Content-Range": f"bytes {startb}-{endb}/{size}"})
            if rr.status_code not in (200, 201, 206):
                raise PublishError(f"TikTok upload chunk {i}: HTTP {rr.status_code} {rr.text[:300]}")
    status = "PROCESSING"
    for _ in range(60):
        time.sleep(5)
        s = _check(requests.post(f"{TT}/v2/post/publish/status/fetch/", json={"publish_id": pid},
                                 headers=h, timeout=30), "TikTok status")
        status = s.get("data", {}).get("status", "")
        if status in ("PUBLISH_COMPLETE", "SEND_TO_USER_INBOX"):
            break
        if status == "FAILED":
            raise PublishError(f"TikTok: {s['data'].get('fail_reason')}")
    return {"publish_id": pid, "status": status}


# ------------------------------------------------------------------ Instagram
def _ig_prepare(creds, on_update):
    """Fill in ig_user_id from the token and refresh Instagram-Login tokens (valid 60 days)."""
    host = creds.get("api_host") or "graph.instagram.com"
    ver = creds.get("api_version") or "v23.0"
    changed = False
    if host == "graph.instagram.com":
        last = float(creds.get("_refreshed_at") or 0)
        if time.time() - last > 7 * 86400:
            r = requests.get("https://graph.instagram.com/refresh_access_token",
                             params={"grant_type": "ig_refresh_token", "access_token": creds["access_token"]},
                             timeout=30)
            if r.ok and r.json().get("access_token"):
                creds["access_token"] = r.json()["access_token"]
            creds["_refreshed_at"] = time.time()
            changed = True
        if not creds.get("ig_user_id"):
            d = _check(requests.get(f"https://{host}/{ver}/me", params={
                "fields": "user_id,username", "access_token": creds["access_token"]}, timeout=30),
                "Instagram /me")
            creds["ig_user_id"] = str(d.get("user_id") or d.get("id"))
            changed = True
    elif not creds.get("ig_user_id"):
        raise PublishError("Для входа через Facebook укажите Instagram User ID")
    if changed:
        on_update(creds)
    return host, ver


def publish_instagram(creds, path, title, caption, on_update):
    host, ver = _ig_prepare(creds, on_update)
    tok = creds["access_token"]
    uid = creds["ig_user_id"]
    base = f"https://{host}/{ver}"
    d = _check(requests.post(f"{base}/{uid}/media", params={
        "media_type": "REELS", "upload_type": "resumable", "caption": caption[:2200],
        "share_to_feed": creds.get("share_to_feed", "true"), "access_token": tok}, timeout=60),
        "Instagram create container")
    cid = d["id"]
    up_uri = d.get("uri") or f"https://rupload.facebook.com/ig-api-upload/{ver}/{cid}"
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        _check(requests.post(up_uri, data=f, timeout=900, headers={
            "Authorization": f"OAuth {tok}", "offset": "0", "file_size": str(size)}),
            "Instagram upload")
    for _ in range(90):
        time.sleep(5)
        s = _check(requests.get(f"{base}/{cid}", params={"fields": "status_code,status",
                                                         "access_token": tok}, timeout=30),
                   "Instagram status")
        if s.get("status_code") == "FINISHED":
            break
        if s.get("status_code") in ("ERROR", "EXPIRED"):
            raise PublishError(f"Instagram processing: {s}")
    else:
        raise PublishError("Instagram: обработка видео заняла слишком долго")
    p = _check(requests.post(f"{base}/{uid}/media_publish",
                             params={"creation_id": cid, "access_token": tok}, timeout=60),
               "Instagram publish")
    return {"id": p.get("id")}


# ------------------------------------------------------------------ Telegram
def publish_telegram(creds, path, title, caption, on_update):
    size = os.path.getsize(path)
    if size > 50 * 1024 * 1024:
        raise PublishError("Telegram Bot API: файл больше 50 МБ")
    with open(path, "rb") as f:
        r = requests.post(f"https://api.telegram.org/bot{creds['bot_token']}/sendVideo",
                          data={"chat_id": creds["chat_id"], "caption": caption[:1024],
                                "supports_streaming": "true"},
                          files={"video": (Path(path).name, f, "video/mp4")}, timeout=600)
    d = _check(r, "Telegram")
    if not d.get("ok"):
        raise PublishError(f"Telegram: {d}")
    return {"message_id": d["result"]["message_id"]}


def test_account(platform, creds, on_update=lambda c: None):
    """Lightweight credential check. Returns account display name."""
    if creds.get("method") == "browser":
        from . import browser_pub
        if browser_pub.check_login(platform, creds["profile"], creds.get("browser", "msedge")):
            return "вход активен"
        raise PublishError("Сессия истекла — переподключите аккаунт")
    if platform == "telegram":
        d = _check(requests.get(f"https://api.telegram.org/bot{creds['bot_token']}/getChat",
                                params={"chat_id": creds["chat_id"]}, timeout=20), "Telegram")
        return d["result"].get("title") or d["result"].get("username")
    if platform == "tiktok":
        d = _check(requests.get(f"{TT}/v2/user/info/", params={"fields": "display_name"},
                                headers={"Authorization": f"Bearer {creds['access_token']}"}, timeout=20),
                   "TikTok")
        return d.get("data", {}).get("user", {}).get("display_name", "TikTok")
    if platform == "instagram":
        host, ver = _ig_prepare(creds, on_update)
        d = _check(requests.get(f"https://{host}/{ver}/{creds['ig_user_id']}",
                                params={"fields": "username", "access_token": creds["access_token"]},
                                timeout=20), "Instagram")
        return d.get("username")
    if platform == "youtube":
        from googleapiclient.discovery import build
        c = _yt_creds(creds, lambda _: None)
        yt = build("youtube", "v3", credentials=c, cache_discovery=False)
        ch = yt.channels().list(part="snippet", mine=True).execute()
        return ch["items"][0]["snippet"]["title"] if ch.get("items") else "YouTube"
    raise PublishError("Неизвестная платформа")


_PUB = {"youtube": publish_youtube, "tiktok": publish_tiktok,
        "instagram": publish_instagram, "telegram": publish_telegram}


def publish(platform, creds, path, title, caption, on_creds_update=lambda c: None):
    if platform not in _PUB:
        raise PublishError(f"Платформа {platform} не поддерживается")
    if not Path(path).exists():
        raise PublishError("Файл клипа не найден")
    if creds.get("method") == "browser":
        from . import browser_pub
        return browser_pub.publish(platform, creds, path, title, caption)
    return _PUB[platform](creds, path, title, caption, on_creds_update)
