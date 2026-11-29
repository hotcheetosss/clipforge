"""ClipForge — personal clipping & autoposting dashboard.

Run:  python app.py   ->  http://127.0.0.1:8765
"""
import json
import shutil
import threading
import time
import webbrowser
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from core import db, worker, publishers
from core.config import DATA, SOURCES, ROOT, load_settings, save_settings

app = FastAPI(title="ClipForge")
app.mount("/media", StaticFiles(directory=str(DATA)), name="media")
app.mount("/static", StaticFiles(directory=str(ROOT / "web")), name="static")


def media_url(p):
    if not p:
        return None
    try:
        rel = Path(p).resolve().relative_to(DATA.resolve())
        return "/media/" + rel.as_posix()
    except ValueError:
        return None


def clip_out(c):
    c = dict(c)
    c["url"] = media_url(c["path"])
    c["thumb_url"] = media_url(c["thumb"])
    try:
        c["size"] = Path(c["path"]).stat().st_size
    except OSError:
        c["size"] = 0
    return c


@app.get("/")
def index():
    return FileResponse(ROOT / "web" / "index.html")


# ------------------------------------------------------------------ meta
@app.get("/api/meta")
def meta():
    return {"modes": worker.MODES,
            "platforms": {k: {"label": v["label"], "fields": v["fields"], "help": v["help"],
                              "browser_login": k in ("instagram", "tiktok", "youtube")}
                          for k, v in publishers.PLATFORMS.items()}}


@app.get("/api/stats")
def stats():
    return {
        "jobs": db.one("SELECT COUNT(*) n FROM jobs")["n"],
        "running": db.one("SELECT COUNT(*) n FROM jobs WHERE status IN ('queued','running')")["n"],
        "clips": db.one("SELECT COUNT(*) n FROM clips")["n"],
        "accounts": db.one("SELECT COUNT(*) n FROM accounts")["n"],
        "scheduled": db.one("SELECT COUNT(*) n FROM posts WHERE status='scheduled'")["n"],
        "posted": db.one("SELECT COUNT(*) n FROM posts WHERE status='posted'")["n"],
        "failed": db.one("SELECT COUNT(*) n FROM posts WHERE status='failed'")["n"],
        "ai": load_settings().get("ai_engine", "cli"),
        "ai_ready": _ai_ready(),
    }


_ai_cache = {"t": 0, "v": False, "key": None}


def _ai_ready():
    """Is the selected AI engine usable right now? CLI status is cached for 60 s."""
    s = load_settings()
    eng = s.get("ai_engine", "cli")
    if eng == "api":
        return bool(s.get("anthropic_api_key"))
    if eng != "cli":
        return False
    if _ai_cache["key"] == s.get("claude_cli_path") and time.time() - _ai_cache["t"] < 60:
        return _ai_cache["v"]
    from core import claude_cli
    v = claude_cli.status(s.get("claude_cli_path", "")).get("logged_in", False)
    _ai_cache.update(t=time.time(), v=v, key=s.get("claude_cli_path"))
    return v


# ------------------------------------------------------------------ jobs
@app.get("/api/jobs")
def list_jobs():
    rows = db.all_("SELECT id,title,source_url,mode,options,status,progress,stage,error,duration,"
                   "created_at,updated_at FROM jobs ORDER BY id DESC LIMIT 200")
    for r in rows:
        r["options"] = json.loads(r["options"] or "{}")
        r["clip_count"] = db.one("SELECT COUNT(*) n FROM clips WHERE job_id=?", (r["id"],))["n"]
        first = db.one("SELECT thumb FROM clips WHERE job_id=? ORDER BY id LIMIT 1", (r["id"],))
        r["thumb_url"] = media_url(first["thumb"]) if first else None
    return rows


@app.post("/api/jobs")
def create_job(mode: str = Form(...), options: str = Form("{}"), url: str = Form(""),
               title: str = Form(""), file: Optional[UploadFile] = File(None)):
    if mode not in worker.MODES:
        raise HTTPException(400, "Неизвестный режим")
    try:
        opts = json.loads(options or "{}")
    except ValueError:
        raise HTTPException(400, "options должен быть JSON")
    if not url.strip() and not (file and file.filename):
        raise HTTPException(400, "Загрузите файл или вставьте ссылку")
    jid = db.insert("jobs", title=title or (file.filename if file and file.filename else ""),
                    source_url=url.strip() or None, mode=mode, options=opts, status="uploading")
    if file and file.filename:
        d = SOURCES / f"job{jid}"
        d.mkdir(parents=True, exist_ok=True)
        ext = Path(file.filename).suffix or ".mp4"
        dest = d / f"source{ext}"
        with open(dest, "wb") as f:
            shutil.copyfileobj(file.file, f, 8 * 1024 * 1024)
        db.update("jobs", jid, source_path=str(dest))
    db.update("jobs", jid, status="queued", stage="В очереди")
    return {"id": jid}


@app.get("/api/jobs/{jid}")
def get_job(jid: int):
    j = db.one("SELECT * FROM jobs WHERE id=?", (jid,))
    if not j:
        raise HTTPException(404)
    j["options"] = json.loads(j["options"] or "{}")
    tr = json.loads(j.pop("transcript") or "null")
    j["transcript_text"] = "\n".join(f"[{s['start']:.0f}s] {s['text']}" for s in tr["segments"]) if tr else ""
    j["source_media"] = media_url(j["source_path"])
    j["clips"] = [clip_out(c) for c in db.all_("SELECT * FROM clips WHERE job_id=? ORDER BY start", (jid,))]
    return j


@app.post("/api/jobs/{jid}/cancel")
def cancel_job(jid: int):
    db.update("jobs", jid, status="cancelled", stage="Отменено")
    return {"ok": True}


class RerunBody(BaseModel):
    mode: Optional[str] = None
    options: Optional[dict] = None


@app.post("/api/jobs/{jid}/rerun")
def rerun_job(jid: int, body: RerunBody):
    """Re-run on the same source (transcript is reused)."""
    j = db.one("SELECT * FROM jobs WHERE id=?", (jid,))
    if not j:
        raise HTTPException(404)
    nid = db.insert("jobs", title=j["title"], source_url=j["source_url"], source_path=j["source_path"],
                    transcript=j["transcript"], mode=body.mode or j["mode"],
                    options=body.options if body.options is not None else json.loads(j["options"] or "{}"),
                    status="queued", stage="В очереди")
    return {"id": nid}


@app.delete("/api/jobs/{jid}")
def delete_job(jid: int):
    j = db.one("SELECT * FROM jobs WHERE id=?", (jid,))
    if not j:
        raise HTTPException(404)
    if j["status"] in ("running",):
        db.update("jobs", jid, status="cancelled")
        time.sleep(0.5)
    for c in db.all_("SELECT id FROM clips WHERE job_id=?", (jid,)):
        _delete_clip(c["id"])
    shutil.rmtree(DATA / "clips" / f"job{jid}", ignore_errors=True)
    shared = db.one("SELECT COUNT(*) n FROM jobs WHERE source_path=? AND id<>?", (j["source_path"], jid))
    if j["source_path"] and not shared["n"]:
        shutil.rmtree(Path(j["source_path"]).parent, ignore_errors=True)
    db.q("DELETE FROM jobs WHERE id=?", (jid,))
    return {"ok": True}


# ------------------------------------------------------------------ clips
@app.get("/api/clips")
def list_clips(job_id: Optional[int] = None):
    if job_id:
        rows = db.all_("SELECT * FROM clips WHERE job_id=? ORDER BY start", (job_id,))
    else:
        rows = db.all_("SELECT * FROM clips ORDER BY id DESC LIMIT 500")
    out = []
    for c in rows:
        c = clip_out(c)
        c["posts"] = db.all_("SELECT p.id,p.status,a.platform,a.name FROM posts p JOIN accounts a "
                             "ON a.id=p.account_id WHERE p.clip_id=?", (c["id"],))
        out.append(c)
    return out


class ClipPatch(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    hashtags: Optional[str] = None


@app.patch("/api/clips/{cid}")
def patch_clip(cid: int, body: ClipPatch):
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    if fields:
        db.update("clips", cid, **fields)
    return clip_out(db.one("SELECT * FROM clips WHERE id=?", (cid,)))


def _delete_clip(cid):
    c = db.one("SELECT * FROM clips WHERE id=?", (cid,))
    if not c:
        return
    for p in (c["path"], c["thumb"]):
        try:
            Path(p).unlink()
        except (OSError, TypeError):
            pass
    db.q("DELETE FROM posts WHERE clip_id=? AND status IN ('scheduled','failed')", (cid,))
    db.q("DELETE FROM clips WHERE id=?", (cid,))


@app.delete("/api/clips/{cid}")
def delete_clip(cid: int):
    _delete_clip(cid)
    return {"ok": True}


@app.get("/api/clips/{cid}/download")
def download_clip(cid: int):
    c = db.one("SELECT * FROM clips WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404)
    safe = "".join(ch for ch in (c["title"] or "clip") if ch.isalnum() or ch in " -_")[:60].strip() or "clip"
    return FileResponse(c["path"], filename=f"{safe}.mp4", media_type="video/mp4")


# ------------------------------------------------------------------ accounts
def acc_out(a):
    creds = json.loads(a.pop("credentials") or "{}")
    fields = publishers.PLATFORMS.get(a["platform"], {}).get("fields", [])
    secret = {f["key"] for f in fields if f.get("secret")} | {"token"}
    a["method"] = creds.get("method", "api")
    a["settings"] = {k: ("••••" + str(v)[-4:] if k in secret and v else v)
                     for k, v in creds.items() if not k.startswith("_") and k not in ("token", "profile")}
    return a


@app.get("/api/accounts")
def list_accounts():
    return [acc_out(a) for a in db.all_("SELECT * FROM accounts ORDER BY id")]


class AccountBody(BaseModel):
    platform: str
    name: str = ""
    credentials: dict = {}


@app.post("/api/accounts")
def add_account(body: AccountBody):
    if body.platform not in publishers.PLATFORMS or body.platform == "youtube":
        raise HTTPException(400, "Для YouTube используйте подключение через Google")
    try:
        detected = publishers.test_account(body.platform, body.credentials)
    except Exception as e:
        raise HTTPException(400, f"Не удалось подключиться: {str(e)[:400]}")
    name = body.name or detected or publishers.PLATFORMS[body.platform]["label"]
    aid = db.insert("accounts", platform=body.platform, name=name, credentials=body.credentials)
    return {"id": aid}


@app.patch("/api/accounts/{aid}")
def patch_account(aid: int, body: AccountBody):
    a = db.one("SELECT * FROM accounts WHERE id=?", (aid,))
    if not a:
        raise HTTPException(404)
    creds = json.loads(a["credentials"] or "{}")
    for k, v in body.credentials.items():
        if isinstance(v, str) and v.startswith("••••"):
            continue  # masked value -> unchanged
        creds[k] = v
    db.update("accounts", aid, credentials=creds, name=body.name or a["name"])
    return {"ok": True}


@app.post("/api/accounts/youtube")
def add_youtube(client_secret: UploadFile = File(...), name: str = Form("")):
    try:
        cfg = json.loads(client_secret.file.read().decode("utf-8"))
    except ValueError:
        raise HTTPException(400, "client_secret.json повреждён")
    try:
        creds = publishers.youtube_oauth(cfg)
    except Exception as e:
        raise HTTPException(400, f"OAuth не завершён: {e}")
    nm = name or creds.pop("_name", "YouTube")
    creds.pop("_name", None)
    aid = db.insert("accounts", platform="youtube", name=nm, credentials=creds)
    return {"id": aid, "name": nm}


class LoginBody(BaseModel):
    platform: str
    name: str = ""


@app.post("/api/accounts/login")
def start_browser_login(body: LoginBody):
    """Open a browser window; the user signs in; the session becomes an account."""
    from core import browser_pub

    def on_done(info):
        nm = info["name"] or publishers.PLATFORMS[info["platform"]]["label"]
        return db.insert("accounts", platform=info["platform"], name=nm,
                         credentials={"method": "browser", "profile": info["profile"],
                                      "browser": info["browser"]})
    try:
        token = browser_pub.start_login(body.platform, body.name, on_done)
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"token": token}


@app.get("/api/accounts/login/{token}")
def browser_login_status(token: str):
    from core import browser_pub
    p = browser_pub.PENDING.get(token)
    if not p:
        raise HTTPException(404)
    if p["status"] == "error":
        shutil.rmtree(p["profile"], ignore_errors=True)
    return {k: p.get(k) for k in ("status", "error", "account_id", "platform")}


@app.get("/api/claude/status")
def claude_status():
    from core import claude_cli
    return claude_cli.status(load_settings().get("claude_cli_path", ""))


@app.post("/api/claude/login")
def claude_login():
    from core import claude_cli
    try:
        claude_cli.open_login(load_settings().get("claude_cli_path", ""))
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.post("/api/accounts/{aid}/test")
def test_account(aid: int):
    a = db.one("SELECT * FROM accounts WHERE id=?", (aid,))
    if not a:
        raise HTTPException(404)
    try:
        name = publishers.test_account(a["platform"], json.loads(a["credentials"] or "{}"),
                                       lambda c: db.update("accounts", aid, credentials=c))
        return {"ok": True, "name": name}
    except Exception as e:
        return {"ok": False, "error": str(e)[:500]}


@app.delete("/api/accounts/{aid}")
def delete_account(aid: int):
    a = db.one("SELECT * FROM accounts WHERE id=?", (aid,))
    if a:
        creds = json.loads(a["credentials"] or "{}")
        if creds.get("method") == "browser" and creds.get("profile"):
            shutil.rmtree(creds["profile"], ignore_errors=True)
    db.q("DELETE FROM posts WHERE account_id=? AND status IN ('scheduled','failed')", (aid,))
    db.q("DELETE FROM accounts WHERE id=?", (aid,))
    return {"ok": True}


# ------------------------------------------------------------------ posts
@app.get("/api/posts")
def list_posts():
    rows = db.all_("""SELECT p.*, c.title clip_title, c.thumb, a.platform, a.name account_name
                      FROM posts p LEFT JOIN clips c ON c.id=p.clip_id
                      LEFT JOIN accounts a ON a.id=p.account_id
                      ORDER BY CASE p.status WHEN 'posting' THEN 0 WHEN 'scheduled' THEN 1 ELSE 2 END,
                               p.scheduled_at DESC LIMIT 500""")
    for r in rows:
        r["thumb_url"] = media_url(r.pop("thumb"))
        r["result"] = json.loads(r["result"]) if r["result"] else None
    return rows


class PostBody(BaseModel):
    clip_ids: list[int]
    account_ids: list[int]
    scheduled_at: Optional[float] = None   # unix seconds; None = now
    interval_minutes: float = 0
    caption: Optional[str] = None


@app.post("/api/posts")
def create_posts(body: PostBody):
    if not body.clip_ids or not body.account_ids:
        raise HTTPException(400, "Выберите клипы и аккаунты")
    t0 = body.scheduled_at or time.time()
    ids = []
    for i, cid in enumerate(body.clip_ids):
        for aid in body.account_ids:
            ids.append(db.insert("posts", clip_id=cid, account_id=aid, caption=body.caption or None,
                                 scheduled_at=t0 + i * body.interval_minutes * 60, status="scheduled"))
    return {"ids": ids}


@app.post("/api/posts/{pid}/retry")
def retry_post(pid: int):
    db.update("posts", pid, status="scheduled", scheduled_at=time.time(), error=None)
    return {"ok": True}


@app.post("/api/posts/{pid}/now")
def post_now(pid: int):
    threading.Thread(target=worker.publish_post, args=(pid,), daemon=True).start()
    return {"ok": True}


@app.delete("/api/posts/{pid}")
def delete_post(pid: int):
    db.q("DELETE FROM posts WHERE id=? AND status<>'posting'", (pid,))
    return {"ok": True}


# ------------------------------------------------------------------ settings
@app.get("/api/settings")
def get_settings():
    s = load_settings()
    k = s.get("anthropic_api_key") or ""
    s["anthropic_api_key"] = ("••••" + k[-4:]) if k else ""
    from core import autostart
    s["autostart"] = autostart.enabled()
    return s


@app.post("/api/shutdown")
def shutdown():
    """Stop the background server (useful when it runs hidden)."""
    import os
    threading.Timer(0.5, lambda: os._exit(0)).start()
    return {"ok": True}


@app.post("/api/settings")
def set_settings(body: dict):
    if str(body.get("anthropic_api_key", "")).startswith("••••"):
        body.pop("anthropic_api_key")
    if "show_browser" in body:
        body["show_browser"] = str(body["show_browser"]).lower() in ("true", "1", "yes")
    if "autostart" in body:
        from core import autostart
        autostart.set_enabled(str(body.pop("autostart")).lower() in ("true", "1", "yes"))
    save_settings(body)
    return get_settings()


@app.on_event("startup")
def _start():
    worker.start()


if __name__ == "__main__":
    import socket
    import sys
    import uvicorn
    host, port = "127.0.0.1", 8765
    url = f"http://{host}:{port}"
    open_browser = "--no-browser" not in sys.argv
    # already running (e.g. started with Windows) -> just open the dashboard
    with socket.socket() as s:
        if s.connect_ex((host, port)) == 0:
            if open_browser:
                webbrowser.open(url)
            sys.exit(0)
    # double-click launcher with this computer's paths (not stored in git)
    try:
        from core import autostart
        if sys.platform == "win32" and not (ROOT / "ClipForge.vbs").exists():
            autostart.write_desktop_launcher()
        if autostart.enabled():  # refresh paths if the folder or Python moved
            autostart.set_enabled(True)
    except Exception as e:
        print("[launcher]", e)
    if sys.stdout is None:  # pythonw: no console -> log to file
        log = open(DATA / "clipforge.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = log
    if open_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=host, port=port, log_level="warning", log_config=None)
