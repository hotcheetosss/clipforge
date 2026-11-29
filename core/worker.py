"""Background job worker and post scheduler."""
import json
import re
import threading
import time
import traceback
from pathlib import Path

from . import db, media, highlights, publishers
from .config import CLIPS, load_settings

MODES = {
    "ai_clips": "AI-клиппинг (лучшие моменты)",
    "split": "Нарезка на равные части",
    "manual": "Ручная нарезка по таймкодам",
    "reframe": "Перевод всего видео в вертикаль",
    "subtitles": "Только субтитры (всё видео)",
}


class Cancelled(Exception):
    pass


def parse_ts(s):
    s = s.strip()
    if not s:
        raise ValueError("пустой таймкод")
    parts = [float(p) for p in s.split(":")]
    t = 0.0
    for p in parts:
        t = t * 60 + p
    return t


def parse_ranges(text):
    out = []
    for chunk in re.split(r"[,\n;]+", text or ""):
        chunk = chunk.strip()
        if not chunk:
            continue
        a, b = re.split(r"\s*[-–—]\s*", chunk, maxsplit=1)
        out.append((parse_ts(a), parse_ts(b)))
    return out


class Job:
    def __init__(self, row):
        self.row = row
        self.id = row["id"]
        self.opts = json.loads(row["options"] or "{}")
        self._stage_base = 0.0
        self._stage_span = 1.0

    def check(self):
        r = db.one("SELECT status FROM jobs WHERE id=?", (self.id,))
        if not r or r["status"] == "cancelled":
            raise Cancelled()

    def stage(self, name, base, span):
        self.check()
        self._stage_base, self._stage_span = base, span
        db.update("jobs", self.id, stage=name, progress=round(base, 3))

    def prog(self, frac):
        db.update("jobs", self.id, progress=round(self._stage_base + self._stage_span * frac, 3))


def process(job: Job):
    s = load_settings()
    o = job.opts
    row = job.row
    db.update("jobs", job.id, status="running", error=None)
    # a job resumed after a restart re-renders everything: drop clips from the interrupted run
    for c in db.all_("SELECT id FROM clips WHERE job_id=?", (job.id,)):
        db.q("DELETE FROM posts WHERE clip_id=? AND status='scheduled'", (c["id"],))
        db.q("DELETE FROM clips WHERE id=?", (c["id"],))

    # 1. source
    src = row["source_path"]
    if not src:
        job.stage("Скачивание видео", 0.0, 0.2)
        src, title = media.download(row["source_url"], job.id, job.prog)
        db.update("jobs", job.id, source_path=src, title=row["title"] or title)
    info = media.probe(src)
    if not info["duration"]:
        raise RuntimeError("Не удалось прочитать видео (пустая длительность)")
    db.update("jobs", job.id, duration=info["duration"])
    duration = info["duration"]
    mode = row["mode"]

    want_subs = bool(o.get("subtitles", True))
    need_transcript = mode == "ai_clips" or want_subs

    # 2. transcript (cached)
    tr = json.loads(row["transcript"]) if row["transcript"] else None
    if need_transcript and tr is None and info["has_audio"]:
        job.stage("Распознавание речи (Whisper)", 0.2, 0.35)
        tr = media.transcribe(src, s["whisper_model"], s["whisper_device"],
                              o.get("language") or s.get("default_language") or None,
                              progress=job.prog, work_dir=Path(src).parent)
        db.update("jobs", job.id, transcript=tr)
    tr = tr or {"segments": []}

    # 3. ranges
    job.stage("Поиск моментов", 0.55, 0.05)
    min_len = float(o.get("min_len", 20))
    max_len = float(o.get("max_len", 60))
    if mode == "ai_clips":
        clips, engine = highlights.pick(tr, duration, int(o.get("count", 5)), min_len, max_len, s,
                                        o.get("instructions", ""))
        db.update("jobs", job.id, stage=f"Найдено моментов: {len(clips)} ({engine})")
    elif mode == "split":
        part = max(5.0, float(o.get("part_len", 60)))
        clips, t, i = [], 0.0, 1
        while t < duration - 1:
            clips.append({"start": t, "end": min(duration, t + part), "title": f"Часть {i}"})
            t += part
            i += 1
    elif mode == "manual":
        clips = [{"start": a, "end": min(b, duration), "title": f"Клип {i + 1}"}
                 for i, (a, b) in enumerate(parse_ranges(o.get("ranges", ""))) if b > a]
        if not clips:
            raise RuntimeError("Не указаны таймкоды. Формат: 0:10-0:45, 1:20-2:05")
    else:  # reframe / subtitles = whole video
        clips = [{"start": 0.0, "end": duration, "title": row["title"] or "Видео"}]

    fmt = o.get("format", "vertical")
    if mode == "subtitles":
        fmt = o.get("format", "original")

    # 4. render
    out_dir = CLIPS / f"job{job.id}"
    out_dir.mkdir(parents=True, exist_ok=True)
    total = len(clips)
    created = []
    for i, c in enumerate(clips):
        job.stage(f"Рендер клипа {i + 1}/{total}", 0.6 + 0.4 * i / total, 0.4 / total)
        out = out_dir / f"clip{i + 1:02d}.mp4"
        words = media.words_in_range(tr, c["start"], c["end"]) if want_subs else None
        media.render_clip(src, c["start"], c["end"], out, fmt=fmt, fill=o.get("fill", "crop"),
                          subtitles=want_subs, words=words, sub_style=o.get("sub_style", "bold"),
                          sub_position=o.get("sub_position", "bottom"),
                          face_track=o.get("face_track", True), src_info=info, progress=job.prog)
        thumb = media.thumbnail(out, out_dir / f"clip{i + 1:02d}.jpg")
        tags = c.get("hashtags") or o.get("hashtags", "").split()
        cid = db.insert("clips", job_id=job.id, path=str(out), thumb=thumb, start=c["start"],
                        end=c["end"], title=c.get("title", ""), description=c.get("description", ""),
                        hashtags=" ".join(tags) if isinstance(tags, list) else tags,
                        score=c.get("score"))
        created.append(cid)

    # 5. auto-post
    ap = o.get("autopost") or {}
    if ap.get("account_ids") and created:
        start_at = float(ap.get("start_at") or time.time())
        interval = float(ap.get("interval_minutes", 60)) * 60
        n = 0
        for cid in created:
            for acc in ap["account_ids"]:
                db.insert("posts", clip_id=cid, account_id=int(acc), caption=None,
                          scheduled_at=start_at + n * interval, status="scheduled")
            n += 1

    db.update("jobs", job.id, status="done", progress=1.0, stage=f"Готово: {len(created)} клип(ов)")


def _job_loop():
    # recover jobs interrupted by a restart
    db.q("UPDATE jobs SET status='queued' WHERE status='running'")
    while True:
        row = db.one("SELECT * FROM jobs WHERE status='queued' ORDER BY id LIMIT 1")
        if not row:
            time.sleep(1.5)
            continue
        job = Job(row)
        try:
            process(job)
        except Cancelled:
            db.update("jobs", job.id, stage="Отменено")
        except Exception as e:
            traceback.print_exc()
            db.update("jobs", job.id, status="error", error=str(e)[:2000])


def build_caption(clip, override=None, account=None):
    if override:
        return override
    parts = [clip.get("title") or "", clip.get("description") or "", clip.get("hashtags") or ""]
    return "\n\n".join(p for p in parts if p.strip())


def publish_post(post_id):
    post = db.one("SELECT * FROM posts WHERE id=?", (post_id,))
    clip = db.one("SELECT * FROM clips WHERE id=?", (post["clip_id"],))
    acc = db.one("SELECT * FROM accounts WHERE id=?", (post["account_id"],))
    if not clip or not acc:
        db.update("posts", post_id, status="failed", error="Клип или аккаунт удалён")
        return
    db.update("posts", post_id, status="posting", error=None)
    try:
        creds = json.loads(acc["credentials"] or "{}")
        res = publishers.publish(acc["platform"], creds, clip["path"], clip.get("title") or "",
                                 build_caption(clip, post.get("caption")),
                                 on_creds_update=lambda c: db.update(
                                     "accounts", acc["id"], credentials=json.dumps(c)))
        db.update("posts", post_id, status="posted", result=res)
    except Exception as e:
        traceback.print_exc()
        db.update("posts", post_id, status="failed", error=str(e)[:2000])


def _post_loop():
    db.q("UPDATE posts SET status='scheduled' WHERE status='posting'")
    while True:
        due = db.all_("SELECT id FROM posts WHERE status='scheduled' AND scheduled_at<=? ORDER BY scheduled_at",
                      (time.time(),))
        for p in due:
            publish_post(p["id"])
        time.sleep(15)


_started = False


def start():
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_job_loop, daemon=True, name="jobs").start()
    threading.Thread(target=_post_loop, daemon=True, name="posts").start()
