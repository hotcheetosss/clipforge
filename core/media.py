"""Low-level media helpers: probe, download, transcribe, render."""
import json
import os
import re
import subprocess
import time
from pathlib import Path

from .config import ffmpeg_exe, SOURCES

NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def run_ffmpeg(args, cwd=None, progress=None, total=None):
    """Run ffmpeg; optional progress(fraction) callback parsed from stderr time=."""
    cmd = [ffmpeg_exe(), "-hide_banner", "-y", *args]
    p = subprocess.Popen(cmd, cwd=cwd, stderr=subprocess.PIPE, stdout=subprocess.DEVNULL,
                         text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    tail = []
    buf = ""
    while True:
        ch = p.stderr.read(256)
        if not ch:
            break
        buf += ch
        *lines, buf = re.split(r"[\r\n]", buf)
        for line in lines:
            if line.strip():
                tail = (tail + [line])[-25:]
            if progress and total:
                m = re.search(r"time=(\d+):(\d+):([\d.]+)", line)
                if m:
                    t = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
                    progress(min(1.0, t / total))
    p.wait()
    if p.returncode != 0:
        raise RuntimeError("ffmpeg error:\n" + "\n".join(tail[-12:]))


def probe(path):
    """Return dict(duration, width, height, has_audio) by parsing ffmpeg -i output."""
    r = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", str(path)], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    out = r.stderr
    info = {"duration": 0.0, "width": 0, "height": 0, "has_audio": "Audio:" in out}
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", out)
    if m:
        info["duration"] = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
    m = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", out)
    if m:
        info["width"], info["height"] = int(m[1]), int(m[2])
    rot = re.search(r"rotate\s*:\s*(-?\d+)|rotation of (-?[\d.]+)", out)
    if rot and abs(int(float(rot[1] or rot[2]))) in (90, 270):
        info["width"], info["height"] = info["height"], info["width"]
    return info


# ---------------------------------------------------------------- download
def download(url, job_id, progress=None):
    import yt_dlp
    out_dir = SOURCES / f"job{job_id}"
    out_dir.mkdir(parents=True, exist_ok=True)

    def hook(d):
        if progress and d.get("status") == "downloading":
            tot = d.get("total_bytes") or d.get("total_bytes_estimate")
            if tot:
                progress(d.get("downloaded_bytes", 0) / tot)

    opts = {
        "format": "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/bv*[height<=1080]+ba/b[height<=1080]/b",
        "merge_output_format": "mp4",
        "outtmpl": str(out_dir / "source.%(ext)s"),
        "ffmpeg_location": str(Path(ffmpeg_exe()).parent),
        "noplaylist": True,
        "quiet": True,
        "noprogress": True,
        "no_warnings": True,
        "progress_hooks": [hook],
        "restrictfilenames": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
    files = sorted(out_dir.glob("source.*"), key=lambda p: p.stat().st_size, reverse=True)
    files = [f for f in files if f.suffix.lower() not in (".part", ".ytdl", ".json")]
    if not files:
        raise RuntimeError("Не удалось скачать видео")
    return str(files[0]), info.get("title") or "video"


# ---------------------------------------------------------------- transcribe
_whisper_cache = {}
_cuda_state = {"bad": False}


def _register_nvidia_dlls():
    """pip wheels nvidia-cublas-cu12 / nvidia-cudnn-cu12 put DLLs in site-packages/nvidia/*/bin."""
    if os.name != "nt":
        return
    import site
    import glob as _g
    roots = site.getsitepackages() + [site.getusersitepackages()]
    for r in roots:
        for d in _g.glob(os.path.join(r, "nvidia", "*", "bin")):
            try:
                os.add_dll_directory(d)
            except OSError:
                pass
            if d not in os.environ.get("PATH", ""):
                os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")


_register_nvidia_dlls()


def _cuda_available():
    """CUDA usable only if ctranslate2 sees a GPU and cuBLAS 12 can be loaded."""
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() < 1:
            return False
        if os.name == "nt":
            import ctypes
            ctypes.WinDLL("cublas64_12.dll")
            ctypes.WinDLL("cudnn_ops64_9.dll")
        return True
    except Exception:
        return False


def _load_whisper(name, device):
    from faster_whisper import WhisperModel
    key = (name, device)
    if key not in _whisper_cache:
        _whisper_cache.clear()
        ct = "float16" if device == "cuda" else "int8"
        _whisper_cache[key] = WhisperModel(name, device=device, compute_type=ct)
    return _whisper_cache[key]


def transcribe(path, model="small", device="auto", language=None, progress=None, work_dir=None):
    work_dir = Path(work_dir or Path(path).parent)
    wav = work_dir / "audio16k.wav"
    run_ffmpeg(["-i", str(path), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)])
    devices = ["cuda", "cpu"] if device == "auto" else [device]
    if device == "auto" and (_cuda_state["bad"] or not _cuda_available()):
        devices = ["cpu"]
    last_err = None
    for dev in devices:
        try:
            m = _load_whisper(model, dev)
            segs, info = m.transcribe(str(wav), language=language or None, word_timestamps=True,
                                      vad_filter=True, beam_size=5)
            out = []
            for s in segs:
                out.append({
                    "start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip(),
                    "words": [{"start": round(w.start, 2), "end": round(w.end, 2), "word": w.word}
                              for w in (s.words or [])],
                })
                if progress and info.duration:
                    progress(min(1.0, s.end / info.duration))
            try:
                wav.unlink()
            except OSError:
                pass
            return {"language": info.language, "segments": out, "device": dev}
        except Exception as e:  # CUDA libs missing etc. -> fall back to CPU
            last_err = e
            _whisper_cache.clear()
            if dev == "cuda":
                _cuda_state["bad"] = True
                print("[whisper] CUDA unavailable, using CPU:", e)
    raise RuntimeError(f"Ошибка распознавания речи: {last_err}")


def words_in_range(transcript, start, end):
    words = []
    for s in (transcript or {}).get("segments", []):
        if s["end"] < start or s["start"] > end:
            continue
        ws = s.get("words") or [{"start": s["start"], "end": s["end"], "word": s["text"]}]
        for w in ws:
            if w["end"] > start and w["start"] < end:
                words.append({"start": max(0, w["start"] - start), "end": min(end, w["end"]) - start,
                              "word": w["word"].strip()})
    return [w for w in words if w["word"]]


# ---------------------------------------------------------------- face tracking
def face_center_x(path, start, end, width):
    """Horizontal centre of the subject (pixels): faces if a detector is available,
    otherwise the centroid of on-screen motion. None = keep centre crop."""
    try:
        return _subject_x(path, start, end)
    except Exception as e:
        print("[reframe] subject tracking failed:", e)
        return None


def _subject_x(path, start, end):
    import cv2
    import numpy as np
    casc = None
    if hasattr(cv2, "CascadeClassifier") and hasattr(cv2, "data"):
        casc = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    cap = cv2.VideoCapture(str(path))
    face_xs, motion_xs, weights = [], [], []
    n = 10
    for i in range(n):
        t = start + (end - start) * (i + 0.5) / n
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
        ok, f1 = cap.read()
        ok2, f2 = cap.read()
        for _ in range(4):  # ~5 frames later for motion
            ok2, f2 = cap.read()
        if not ok:
            continue
        h, w = f1.shape[:2]
        scale = 320 / max(w, 1)
        g1 = cv2.cvtColor(cv2.resize(f1, (320, int(h * scale))), cv2.COLOR_BGR2GRAY)
        if casc is not None:
            faces = casc.detectMultiScale(g1, 1.15, 5, minSize=(20, 20))
            if len(faces):
                x, y, fw, fh = max(faces, key=lambda f: f[2] * f[3])
                face_xs.append((x + fw / 2) / scale)
        if ok2:
            g2 = cv2.cvtColor(cv2.resize(f2, (320, int(h * scale))), cv2.COLOR_BGR2GRAY)
            diff = cv2.absdiff(g1, g2).astype(np.float32)
            col = diff.sum(axis=0)
            tot = col.sum()
            if tot > 0:
                motion_xs.append(float((col * np.arange(col.size)).sum() / tot) / scale)
                weights.append(tot)
    cap.release()
    if len(face_xs) >= 2:
        return float(np.median(face_xs))
    if len(motion_xs) >= 3:
        return float(np.average(motion_xs, weights=weights))
    return None


# ---------------------------------------------------------------- subtitles
SUB_STYLES = {
    # name: (font, size_factor, primary, highlight, outline, bold, uppercase)
    "bold":    ("Arial Black", 0.075, "&H00FFFFFF", "&H0000E5FF", "&H00000000", 1, True),
    "clean":   ("Arial", 0.06, "&H00FFFFFF", "&H00FFFFFF", "&H00000000", 1, False),
    "neon":    ("Impact", 0.08, "&H00FFFFFF", "&H0066FF33", "&H00400020", 0, True),
    "minimal": ("Segoe UI", 0.05, "&H00FFFFFF", "&H00B0B0B0", "&H64000000", 0, False),
}


def _ass_time(t):
    t = max(0, t)
    h = int(t // 3600)
    m = int(t % 3600 // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def build_ass(words, out_path, w, h, style="bold", words_per_line=3, position="bottom"):
    font, sf, prim, hi, outl, bold, upper = SUB_STYLES.get(style, SUB_STYLES["bold"])
    size = int(min(w, h * 0.5625) * sf * 1.6) if h > w else int(h * sf)
    align = {"bottom": 2, "middle": 5, "top": 8}.get(position, 2)
    margin_v = int(h * (0.22 if h > w else 0.08)) if position != "middle" else 0
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Main,{font},{size},{prim},{hi},{outl},&H80000000,{-1 if bold else 0},0,0,0,100,100,0,0,1,{max(2, size // 12)},{max(1, size // 30)},{align},{int(w * 0.06)},{int(w * 0.06)},{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    groups = []
    cur = []
    for wd in words:
        cur.append(wd)
        txt = wd["word"]
        if len(cur) >= words_per_line or txt.endswith((".", "!", "?", ",")):
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    for gi, g in enumerate(groups):
        g_end = groups[gi + 1][0]["start"] if gi + 1 < len(groups) else g[-1]["end"] + 0.3
        g_end = min(g_end, g[-1]["end"] + 0.8)
        for i, wd in enumerate(g):
            st = wd["start"]
            en = g[i + 1]["start"] if i + 1 < len(g) else g_end
            if en <= st:
                en = st + 0.05
            parts = []
            for j, x in enumerate(g):
                t = x["word"].upper() if upper else x["word"]
                t = t.replace("{", "(").replace("}", ")")
                if j == i and hi != prim:
                    parts.append(r"{\c" + hi + r"&\fscx108\fscy108}" + t + r"{\r}")
                else:
                    parts.append(t)
            lines.append(f"Dialogue: 0,{_ass_time(st)},{_ass_time(en)},Main,,0,0,0,,{' '.join(parts)}")
    Path(out_path).write_text(header + "\n".join(lines) + "\n", "utf-8")


# ---------------------------------------------------------------- render
FORMATS = {"vertical": (1080, 1920), "square": (1080, 1080), "horizontal": (1920, 1080)}
_encoder = {"nvenc": None}  # None = untested, True/False after first render


def render_clip(src, start, end, out_path, *, fmt="vertical", fill="crop", subtitles=True,
                words=None, sub_style="bold", sub_position="bottom", face_track=True,
                src_info=None, progress=None):
    """Cut [start,end] from src into out_path with reframing and burned subtitles.

    fmt: vertical | square | horizontal | original
    fill: crop (smart crop) | blur (fit with blurred background) | pad (black bars)
    """
    out_path = Path(out_path)
    info = src_info or probe(src)
    sw, sh = info["width"] or 1920, info["height"] or 1080
    dur = max(0.1, end - start)

    if fmt == "original":
        tw, th = sw - sw % 2, sh - sh % 2
    else:
        tw, th = FORMATS.get(fmt, FORMATS["vertical"])

    filters = []
    if fmt == "original":
        vf = f"[0:v]scale={tw}:{th},setsar=1[v0]"
    elif fill == "blur":
        vf = (f"[0:v]split[a][b];[a]scale={tw}:{th}:force_original_aspect_ratio=increase,"
              f"crop={tw}:{th},gblur=sigma=30,eq=brightness=-0.08[bg];"
              f"[b]scale={tw}:{th}:force_original_aspect_ratio=decrease[fg];"
              f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[v0]")
    elif fill == "pad":
        vf = (f"[0:v]scale={tw}:{th}:force_original_aspect_ratio=decrease,"
              f"pad={tw}:{th}:(ow-iw)/2:(oh-ih)/2:black,setsar=1[v0]")
    else:  # smart crop
        target_ratio = tw / th
        if sw / sh > target_ratio:  # source wider -> crop width
            cw = int(sh * target_ratio) // 2 * 2
            ch = sh // 2 * 2
            cx = sw / 2
            if face_track:
                fx = face_center_x(src, start, end, sw)
                if fx is not None:
                    cx = fx
            x = int(min(max(cx - cw / 2, 0), sw - cw))
            vf = f"[0:v]crop={cw}:{ch}:{x}:0,scale={tw}:{th},setsar=1[v0]"
        else:
            ch = int(sw / target_ratio) // 2 * 2
            cw = sw // 2 * 2
            y = max(0, (sh - ch) // 3)
            vf = f"[0:v]crop={cw}:{ch}:0:{y},scale={tw}:{th},setsar=1[v0]"
    filters.append(vf)
    last = "[v0]"

    ass_name = None
    if subtitles and words:
        ass_name = out_path.stem + ".ass"
        build_ass(words, out_path.parent / ass_name, tw, th, sub_style, position=sub_position)
        filters.append(f"{last}ass={ass_name}[v1]")
        last = "[v1]"

    args = ["-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(Path(src).resolve()),
            "-filter_complex", ";".join(filters), "-map", last]
    if info.get("has_audio", True):
        args += ["-map", "0:a:0?", "-c:a", "aac", "-b:a", "160k", "-ar", "44100"]
    tail = ["-pix_fmt", "yuv420p", "-r", "30", "-movflags", "+faststart", out_path.name]
    x264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"]
    nvenc = ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "22", "-b:v", "0"]
    try:
        if _encoder["nvenc"] is not False:
            try:
                run_ffmpeg(args + nvenc + tail, cwd=str(out_path.parent), progress=progress, total=dur)
                _encoder["nvenc"] = True
                return str(out_path)
            except RuntimeError as e:
                msg = str(e).lower()
                if any(k in msg for k in ("nvenc", "encoder", "cuda", "nvidia")):
                    _encoder["nvenc"] = False  # GPU encoder unusable -> libx264 from now on
                    print("[render] NVENC unavailable, using libx264")
                elif _encoder["nvenc"] is True:
                    raise  # encoder works, so the error is in filters/input
        run_ffmpeg(args + x264 + tail, cwd=str(out_path.parent), progress=progress, total=dur)
    finally:
        if ass_name:
            try:
                (out_path.parent / ass_name).unlink()
            except OSError:
                pass
    return str(out_path)


def thumbnail(video, out_jpg, at=None):
    info = probe(video)
    t = at if at is not None else min(1.0, info["duration"] / 2)
    run_ffmpeg(["-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1", "-vf", "scale=360:-2",
                "-q:v", "4", str(out_jpg)])
    return str(out_jpg)
