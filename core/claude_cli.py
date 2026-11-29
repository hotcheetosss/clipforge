"""Use the Claude Code CLI (your Claude subscription) instead of an API key."""
import glob
import json
import os
import shutil
import subprocess
import tempfile

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
NEW_CONSOLE = 0x00000010 if os.name == "nt" else 0


def find_cli(custom=""):
    if custom and os.path.exists(custom):
        return custom
    p = shutil.which("claude")
    if p:
        return p
    cands = []
    la = os.environ.get("LOCALAPPDATA", "")
    home = os.path.expanduser("~")
    for pat in (os.path.join(la, "Claude-Data", "*", "claude-code", "*", "*", "claude.exe"),
                os.path.join(home, ".local", "bin", "claude.exe"),
                os.path.join(home, ".local", "bin", "claude"),
                os.path.join(os.environ.get("APPDATA", ""), "npm", "claude.cmd")):
        cands += glob.glob(pat)
    cands = [c for c in cands if os.path.isfile(c)]
    return max(cands, key=os.path.getmtime) if cands else None


def _clean_env():
    """Drop variables a parent Claude session may have set, so the CLI uses its own login."""
    env = {k: v for k, v in os.environ.items()
           if not (k.startswith("CLAUDE_CODE_") or k.startswith("CLAUDE_AGENT_SDK")
                   or k in ("CLAUDECODE", "CLAUDE_PID", "ANTHROPIC_BASE_URL", "CLAUDE_EFFORT"))}
    return env


def status(custom=""):
    exe = find_cli(custom)
    if not exe:
        return {"installed": False, "logged_in": False, "path": None}
    try:
        r = subprocess.run([exe, "auth", "status"], capture_output=True, text=True, timeout=30,
                           env=_clean_env(), creationflags=NO_WINDOW, encoding="utf-8", errors="replace")
        d = json.loads(r.stdout or "{}")
        return {"installed": True, "logged_in": bool(d.get("loggedIn")), "path": exe,
                "method": d.get("authMethod"), "email": d.get("email") or d.get("account", {}).get("email")}
    except Exception as e:
        return {"installed": True, "logged_in": False, "path": exe, "error": str(e)}


def open_login(custom=""):
    """Open a console window where the user signs in with their Claude account."""
    exe = find_cli(custom)
    if not exe:
        raise RuntimeError("Claude CLI не найден. Установите: npm i -g @anthropic-ai/claude-code")
    if os.name == "nt":
        subprocess.Popen(["cmd", "/k", exe, "auth", "login"], env=_clean_env(), creationflags=NEW_CONSOLE)
    else:
        subprocess.Popen([exe, "auth", "login"], env=_clean_env())


def ask(prompt, custom="", model="", timeout=900):
    """Run one non-interactive prompt; returns the text answer."""
    exe = find_cli(custom)
    if not exe:
        raise RuntimeError("Claude CLI не найден")
    cmd = [exe, "-p", "--output-format", "json", "--disallowed-tools",
           "Bash", "Edit", "Write", "Read", "WebFetch", "WebSearch", "Glob", "Grep", "Agent"]
    if model:
        cmd += ["--model", model]
    with tempfile.TemporaryDirectory() as tmp:  # neutral cwd: no project files/CLAUDE.md
        r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=timeout,
                           cwd=tmp, env=_clean_env(), creationflags=NO_WINDOW,
                           encoding="utf-8", errors="replace")
    try:
        d = json.loads(r.stdout)
    except ValueError:
        raise RuntimeError(f"Claude CLI: {(r.stderr or r.stdout)[:400]}")
    if d.get("is_error"):
        raise RuntimeError(f"Claude CLI: {d.get('result')}")
    return d.get("result") or ""
