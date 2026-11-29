"""Paths and persistent settings."""
import json
import os
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
SOURCES = DATA / "sources"
CLIPS = DATA / "clips"
SECRETS = DATA / "secrets"
DB_PATH = DATA / "clipforge.db"
SETTINGS_PATH = DATA / "settings.json"

for d in (DATA, SOURCES, CLIPS, SECRETS):
    d.mkdir(parents=True, exist_ok=True)

DEFAULTS = {
    "ai_engine": "cli",              # cli (подписка Claude) | api (ключ) | heuristic
    "claude_cli_path": "",           # пусто = найти автоматически
    "claude_cli_model": "",          # пусто = модель по умолчанию в CLI
    "browser": "msedge",             # msedge | chrome — для публикации через вход в аккаунт
    "show_browser": False,           # показывать окно браузера при публикации
    "anthropic_api_key": "",
    "claude_model": "claude-opus-5-5",
    "whisper_model": "small",        # tiny | base | small | medium | large-v3
    "whisper_device": "auto",        # auto | cpu | cuda
    "default_language": "",          # "" = autodetect
    "telegram_bot_token": "",
    "base_url": "http://127.0.0.1:8765",
}

_lock = threading.Lock()


def load_settings() -> dict:
    with _lock:
        data = dict(DEFAULTS)
        if SETTINGS_PATH.exists():
            try:
                data.update(json.loads(SETTINGS_PATH.read_text("utf-8")))
            except Exception:
                pass
        if not data.get("anthropic_api_key") and os.environ.get("ANTHROPIC_API_KEY"):
            data["anthropic_api_key"] = os.environ["ANTHROPIC_API_KEY"]
        return data


def save_settings(patch: dict) -> dict:
    cur = load_settings()
    for k, v in patch.items():
        if k in DEFAULTS:
            cur[k] = v
    with _lock:
        SETTINGS_PATH.write_text(json.dumps(cur, ensure_ascii=False, indent=2), "utf-8")
    return cur


def ffmpeg_exe() -> str:
    """Return path to an ffmpeg binary named ffmpeg(.exe) (yt-dlp needs that name)."""
    import shutil
    p = shutil.which("ffmpeg")
    if p:
        return p
    local = ROOT / "bin" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    if not local.exists():
        import imageio_ffmpeg
        local.parent.mkdir(exist_ok=True)
        shutil.copy2(imageio_ffmpeg.get_ffmpeg_exe(), local)
    return str(local)
