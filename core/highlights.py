"""Pick the best moments of a transcript: Claude if an API key is set, heuristic otherwise."""
import json
import re

PROMPT = """Ты — редактор коротких вертикальных видео (TikTok, Reels, YouTube Shorts).
Ниже транскрипт видео с таймкодами в секундах. Найди {n} самых сильных фрагментов,
которые сработают как отдельные короткие ролики: с цепляющим началом (хук в первые 2-3 секунды),
законченной мыслью, эмоцией, полезным советом, шуткой, неожиданным фактом или конфликтом.

Требования:
- длина каждого клипа от {min_len} до {max_len} секунд;
- начало и конец совпадают с границами фраз (используй таймкоды из транскрипта);
- фрагменты не пересекаются;
- {extra}
- title: короткий цепляющий заголовок (до 70 символов) на языке видео;
- description: 1-2 предложения подписи к посту на языке видео;
- hashtags: 3-6 хэштегов без пробелов, с #;
- score: оценка вирусности 1-100.

Ответь ТОЛЬКО JSON-массивом без пояснений, формат:
[{{"start": 12.3, "end": 48.9, "title": "...", "description": "...", "hashtags": ["#..."], "score": 87}}]

Длительность видео: {duration:.0f} сек.
Транскрипт:
{transcript}
"""


def _fmt_transcript(tr):
    return "\n".join(f"[{s['start']:.1f}-{s['end']:.1f}] {s['text']}" for s in tr.get("segments", []))


def _snap(clips, tr, duration, min_len, max_len):
    """Snap to segment boundaries, enforce length and non-overlap."""
    segs = tr.get("segments", [])
    starts = [s["start"] for s in segs] or [0]
    ends = [s["end"] for s in segs] or [duration]
    out = []
    for c in sorted(clips, key=lambda c: -float(c.get("score", 0))):
        try:
            st, en = float(c["start"]), float(c["end"])
        except (KeyError, TypeError, ValueError):
            continue
        st = min(starts, key=lambda x: abs(x - st))
        en = min(ends, key=lambda x: abs(x - en))
        if en - st > max_len:
            en = st + max_len
        if en - st < min_len:
            en = min(duration, st + min_len)
        st = max(0, st - 0.15)
        en = min(duration, en + 0.35)
        if en - st < 3:
            continue
        if any(not (en <= o["start"] or st >= o["end"]) for o in out):
            continue
        c.update(start=round(st, 2), end=round(en, 2))
        out.append(c)
    return sorted(out, key=lambda c: c["start"])


def _parse_json_array(text):
    m = re.search(r"\[.*\]", text, re.S)
    if not m:
        raise ValueError("Claude не вернул JSON")
    return json.loads(m.group(0))


def with_claude(tr, duration, n, min_len, max_len, api_key, model, extra=""):
    import anthropic
    client = anthropic.Anthropic(api_key=api_key)
    prompt = PROMPT.format(n=n, min_len=min_len, max_len=max_len, duration=duration,
                           transcript=_fmt_transcript(tr),
                           extra=extra or "приоритет — моменты, которые зритель досмотрит до конца")
    with client.beta.messages.stream(
        model=model,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "medium"},
        messages=[{"role": "user", "content": prompt}],
    ) as stream:
        msg = stream.get_final_message()
    if msg.stop_reason == "refusal":
        raise RuntimeError("Claude отказался обрабатывать этот транскрипт")
    text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
    return _snap(_parse_json_array(text), tr, duration, min_len, max_len)


HOOK_WORDS = re.compile(
    r"\b(как|почему|секрет|никогда|всегда|самый|самая|топ|ошибк|деньг|важно|смотри|представь|"
    r"how|why|secret|never|always|best|worst|money|mistake|crazy|insane|wait|look)\w*", re.I)


def heuristic(tr, duration, n, min_len, max_len):
    """Score windows by speech density, emotion punctuation and hook words."""
    segs = tr.get("segments", [])
    if not segs:
        # no speech: evenly spaced chunks
        step = max(duration / max(n, 1), min_len)
        out = []
        t = 0
        while t + min_len <= duration and len(out) < n:
            out.append({"start": t, "end": min(duration, t + max_len)})
            t += step
        return _decorate(out, tr)
    target = (min_len + max_len) / 2
    cands = []
    for i, s in enumerate(segs):
        st = s["start"]
        text = []
        j = i
        while j < len(segs) and segs[j]["end"] - st <= max_len:
            text.append(segs[j]["text"])
            j += 1
            en = segs[j - 1]["end"]
            if en - st >= min_len:
                t = " ".join(text)
                words = len(t.split())
                dens = words / max(en - st, 1)
                emo = t.count("!") * 1.5 + t.count("?") * 1.0
                hook = len(HOOK_WORDS.findall(segs[i]["text"])) * 3 + len(HOOK_WORDS.findall(t)) * 0.5
                length_fit = 1 - abs((en - st) - target) / max(target, 1)
                score = dens * 10 + emo + hook + length_fit * 5
                cands.append({"start": st, "end": en, "score": score, "text": t})
    cands.sort(key=lambda c: -c["score"])
    chosen = []
    for c in cands:
        if all(c["end"] <= o["start"] or c["start"] >= o["end"] for o in chosen):
            chosen.append(c)
        if len(chosen) >= n:
            break
    if chosen:
        mx = max(c["score"] for c in chosen)
        for c in chosen:
            c["score"] = round(50 + 45 * c["score"] / mx)
    return _decorate(sorted(chosen, key=lambda c: c["start"]), tr)


def _decorate(clips, tr):
    for c in clips:
        t = c.pop("text", "") or ""
        if not t:
            t = " ".join(s["text"] for s in tr.get("segments", [])
                         if s["start"] >= c["start"] and s["end"] <= c["end"])
        first = re.split(r"(?<=[.!?])\s", t.strip())[0] if t else ""
        c.setdefault("title", (first[:67] + "…") if len(first) > 70 else (first or "Клип"))
        c.setdefault("description", t[:180])
        c.setdefault("hashtags", ["#shorts", "#reels", "#viral"])
        c.setdefault("score", 50)
    return clips


def with_cli(tr, duration, n, min_len, max_len, settings, extra=""):
    from . import claude_cli
    prompt = PROMPT.format(n=n, min_len=min_len, max_len=max_len, duration=duration,
                           transcript=_fmt_transcript(tr),
                           extra=extra or "приоритет — моменты, которые зритель досмотрит до конца")
    text = claude_cli.ask(prompt, settings.get("claude_cli_path", ""), settings.get("claude_cli_model", ""))
    return _snap(_parse_json_array(text), tr, duration, min_len, max_len)


def pick(tr, duration, n, min_len, max_len, settings, extra=""):
    engine = settings.get("ai_engine", "cli")
    if engine == "cli" and tr.get("segments"):
        try:
            clips = with_cli(tr, duration, n, min_len, max_len, settings, extra)
            if clips:
                return clips, "Claude CLI"
        except Exception as e:
            print("[highlights] Claude CLI failed, fallback to heuristic:", e)
    key = settings.get("anthropic_api_key")
    if engine == "api" and key and tr.get("segments"):
        try:
            clips = with_claude(tr, duration, n, min_len, max_len, key,
                                settings.get("claude_model") or "claude-opus-5-5", extra)
            if clips:
                return clips, "claude"
        except Exception as e:
            print("[highlights] Claude failed, fallback to heuristic:", e)
    return heuristic(tr, duration, n, min_len, max_len), "heuristic"
