const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const ic = (n, cls = "") => `<svg class="i ${cls}"><use href="#i-${n}"/></svg>`;
const fmtT = s => { s = Math.round(s || 0); const h = Math.floor(s/3600), m = Math.floor(s%3600/60), x = s%60;
  return (h ? h + ":" + String(m).padStart(2,"0") : m) + ":" + String(x).padStart(2,"0"); };
const fmtDate = t => t ? new Date(t*1000).toLocaleString("ru-RU",{day:"2-digit",month:"short",hour:"2-digit",minute:"2-digit"}) : "";
const MONO = {youtube:"YT", tiktok:"TT", instagram:"IG", telegram:"TG"};
const plat = (p, lg = false) => `<span class="plat ${lg ? "lg" : ""}" title="${esc(META.platforms?.[p]?.label || p)}">${MONO[p] || "?"}</span>`;
const STATUS = {queued:"В очереди",running:"В работе",done:"Готово",error:"Ошибка",cancelled:"Отменено",uploading:"Загрузка",
  scheduled:"Запланировано",posting:"Публикуется",posted:"Опубликовано",failed:"Ошибка"};
const badge = (st, extra = "") => `<span class="badge b-${st}">${STATUS[st] || st}${extra}</span>`;
const linkify = s => esc(s).replace(/(\/media\/debug\/[\w.-]+\.png)/g, '<a href="$1" target="_blank">скриншот</a>');

async function api(path, opts = {}) {
  if (opts.json !== undefined) { opts.body = JSON.stringify(opts.json); opts.headers = {"Content-Type":"application/json"}; delete opts.json; }
  const r = await fetch(path, opts);
  const ct = r.headers.get("content-type") || "";
  const data = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error(data.detail || data || r.statusText);
  return data;
}
function toast(msg, ms = 3200) { const t = $("#toast"); t.textContent = msg; t.classList.add("show"); clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("show"), ms); }
function openModal(html, narrow = false) { $("#modalBox").classList.toggle("narrow", narrow); $("#modalBody").innerHTML = html; $("#modal").classList.add("open"); }
function closeModal() { $("#modal").classList.remove("open"); $$("#modalBody video").forEach(v => v.pause()); currentJob = null; }
$("#modal").addEventListener("click", e => { if (e.target.id === "modal") closeModal(); });
document.addEventListener("keydown", e => { if (e.key === "Escape") closeModal(); });

let META = {}, ACCOUNTS = [], MODE = "ai_clips", FILE = null, currentJob = null, CLIPS = [], SELECTED = new Set(), POST_FILTER = "";

// ---------------------------------------------------------------- tabs
$$("nav a").forEach(a => a.onclick = () => showTab(a.dataset.tab));
function showTab(t) {
  $$("nav a").forEach(x => x.classList.toggle("active", x.dataset.tab === t));
  $$(".tab").forEach(x => x.classList.toggle("active", x.id === "tab-" + t));
  ({dash: refreshDash, clips: loadClips, posts: loadPosts, accounts: loadAccounts, settings: loadSettings})[t]?.();
}

// ---------------------------------------------------------------- new job form
const MODE_INFO = {
  ai_clips: ["spark", "AI-клиппинг", "Находит самые сильные моменты"],
  split: ["scissors", "Нарезка", "Равные части по N секунд"],
  manual: ["target", "По таймкодам", "Отрезки, которые укажете вы"],
  reframe: ["phone", "В вертикаль", "Всё видео в 9:16"],
  subtitles: ["captions", "Субтитры", "Вшить текст во всё видео"],
};
function renderModes() {
  $("#modes").innerHTML = Object.keys(META.modes).map(m => {
    const [icon, t, d] = MODE_INFO[m] || ["film", m, META.modes[m]];
    return `<div class="mode ${m === MODE ? "on" : ""}" data-m="${m}" tabindex="0" role="radio" aria-checked="${m === MODE}">
      <div class="top">${ic(icon)}<span class="radio"></span></div><b>${t}</b><span>${d}</span></div>`;
  }).join("");
  $$(".mode").forEach(el => {
    const pick = () => { MODE = el.dataset.m; renderModes(); renderOpts(); };
    el.onclick = pick; el.onkeydown = e => (e.key === "Enter" || e.key === " ") && (e.preventDefault(), pick());
  });
}
function renderOpts() {
  let specific = "";
  if (MODE === "ai_clips") specific = `<div class="row">
      <label>Количество клипов<input type="number" id="o_count" value="5" min="1" max="30"></label>
      <label>Мин. длина, сек<input type="number" id="o_min" value="20" min="5"></label>
      <label>Макс. длина, сек<input type="number" id="o_max" value="60" min="10"></label></div>
      <label>Пожелания для AI<input id="o_instr" placeholder="Например: только моменты про деньги или смешные реакции"></label>`;
  if (MODE === "split") specific = `<div class="row"><label>Длина части, сек<input type="number" id="o_part" value="60" min="5"></label></div>`;
  if (MODE === "manual") specific = `<label>Таймкоды — через запятую или с новой строки<textarea id="o_ranges" placeholder="0:15-0:48&#10;2:10-2:55&#10;1:02:00-1:02:40"></textarea></label>`;
  $("#opts").innerHTML = specific + `
    <div class="row">
      <label>Формат<select id="o_format">
        <option value="vertical">9:16 — Shorts, Reels, TikTok</option><option value="square">1:1 — квадрат</option>
        <option value="horizontal">16:9 — горизонталь</option><option value="original">Как в исходнике</option></select></label>
      <label>Заполнение кадра<select id="o_fill">
        <option value="crop">Умный кроп по говорящему</option><option value="blur">Вписать, фон размыт</option><option value="pad">Вписать, чёрные поля</option></select></label>
      <label>Язык речи<input id="o_lang" placeholder="определится сам"></label>
    </div>
    <div class="row">
      <label class="chk"><input type="checkbox" id="o_subs" checked> Субтитры</label>
      <label>Стиль субтитров<select id="o_style"><option value="bold">Bold — жёлтое активное слово</option><option value="neon">Neon — зелёное активное слово</option><option value="clean">Clean</option><option value="minimal">Minimal</option></select></label>
      <label>Позиция<select id="o_pos"><option value="bottom">Снизу</option><option value="middle">По центру</option><option value="top">Сверху</option></select></label>
      <label>Хэштеги по умолчанию<input id="o_tags" placeholder="#shorts #podcast"></label>
    </div>`;
  $("#o_format").value = MODE === "subtitles" ? "original" : "vertical";
}
function collectOpts() {
  const v = id => $("#" + id)?.value;
  const o = { format: v("o_format"), fill: v("o_fill"), language: v("o_lang")?.trim() || "", subtitles: $("#o_subs").checked,
    sub_style: v("o_style"), sub_position: v("o_pos"), hashtags: v("o_tags") || "", face_track: true };
  if (MODE === "ai_clips") Object.assign(o, { count: +v("o_count"), min_len: +v("o_min"), max_len: +v("o_max"), instructions: v("o_instr") });
  if (MODE === "split") o.part_len = +v("o_part");
  if (MODE === "manual") o.ranges = v("o_ranges");
  const accs = $$("#apAccounts .pill.on").map(p => +p.dataset.id);
  if (accs.length) {
    const st = $("#apStart").value;
    o.autopost = { account_ids: accs, start_at: st ? new Date(st).getTime()/1000 : null, interval_minutes: +$("#apInterval").value || 0 };
  }
  return o;
}
const drop = $("#drop");
const DROP_EMPTY = `<b>Перетащите видео сюда</b><span>или нажмите, чтобы выбрать файл · MP4, MOV, MKV, WEBM</span>`;
function resetDrop() { FILE = null; drop.classList.remove("has"); $(".drop-inner", drop).innerHTML = DROP_EMPTY; $("#file").value = ""; }
drop.ondragover = e => { e.preventDefault(); drop.classList.add("over"); };
drop.ondragleave = () => drop.classList.remove("over");
drop.ondrop = e => { e.preventDefault(); drop.classList.remove("over"); if (e.dataTransfer.files[0]) setFile(e.dataTransfer.files[0]); };
$("#file").onchange = e => e.target.files[0] && setFile(e.target.files[0]);
function setFile(f) { FILE = f; drop.classList.add("has"); delete $("#runBtn").dataset.rerun;
  $(".drop-inner", drop).innerHTML = `<b>${esc(f.name)}</b><span class="num">${(f.size/1048576).toFixed(1)} МБ · нажмите, чтобы заменить</span>`; $("#url").value = ""; }

function submitNew() {
  const url = $("#url").value.trim();
  if (!FILE && !url) return toast("Загрузите видео или вставьте ссылку");
  const fd = new FormData();
  fd.append("mode", MODE); fd.append("options", JSON.stringify(collectOpts())); fd.append("url", FILE ? "" : url);
  if (FILE) fd.append("file", FILE);
  const btn = $("#runBtn"); btn.disabled = true;
  const xhr = new XMLHttpRequest();
  xhr.open("POST", "/api/jobs");
  xhr.upload.onprogress = e => { if (e.lengthComputable && FILE) $("#runMsg").textContent = `Загрузка файла — ${Math.round(e.loaded/e.total*100)}%`; };
  xhr.onload = () => { btn.disabled = false; $("#runMsg").textContent = "";
    if (xhr.status < 300) { toast("Задача запущена"); resetDrop(); $("#url").value = ""; refreshDash(); }
    else { let m = xhr.responseText; try { m = JSON.parse(m).detail; } catch {} toast("Не удалось запустить: " + m, 6000); } };
  xhr.onerror = () => { btn.disabled = false; toast("Сервер ClipForge не отвечает — проверьте, что start.bat запущен"); };
  xhr.send(fd);
}
$("#runBtn").onclick = async () => {
  const rid = $("#runBtn").dataset.rerun;
  if (!rid) return submitNew();
  delete $("#runBtn").dataset.rerun;
  try { await api(`/api/jobs/${rid}/rerun`, {method: "POST", json: {mode: MODE, options: collectOpts()}}); toast("Задача перезапущена"); }
  catch (e) { toast(e.message); }
  resetDrop(); refreshDash();
};
$("#apAccounts").addEventListener("click", () => setTimeout(updApSummary));
function updApSummary() { const n = $$("#apAccounts .pill.on").length; $("#apSummary").textContent = n ? `${n} акк.` : "выключен"; }

// ---------------------------------------------------------------- overview
async function refreshDash() {
  const [s, jobs] = await Promise.all([api("/api/stats"), api("/api/jobs")]);
  $("#stats").innerHTML = [["Задач", s.jobs], ["В работе", s.running], ["Клипов", s.clips], ["Соцсетей", s.accounts],
    ["Запланировано", s.scheduled], ["Опубликовано", s.posted]].map(([l, v]) => `<div class="stat"><b>${v}</b><span>${l}</span></div>`).join("");
  $("#nClips").textContent = s.clips || ""; $("#nPosts").textContent = s.scheduled || "";
  const ai = {cli: "Claude CLI", api: "Claude API", heuristic: "Без AI"}[s.ai] || s.ai;
  $("#aiBadge").innerHTML = s.ai === "heuristic" ? `<span class="dot"></span>AI выключен`
    : s.ai_ready ? `<span class="dot on"></span>AI: ${ai}`
    : `<span class="dot" style="background:var(--warn)"></span><a onclick="showTab('settings')">${ai}: нужен вход</a>`;
  $("#jobs").innerHTML = jobs.length ? jobs.map(j => {
    const active = ["running","queued","uploading"].includes(j.status);
    return `<div class="job" onclick="openJob(${j.id})">
      <div class="th" style="${j.thumb_url ? `background-image:url('${j.thumb_url}')` : ""}">${j.thumb_url ? "" : ic(MODE_INFO[j.mode]?.[0] || "film")}</div>
      <div style="min-width:0">
        <div class="t">${esc(j.title || j.source_url || "Видео #" + j.id)}</div>
        <div class="m"><span>${MODE_INFO[j.mode]?.[1] || j.mode}</span>
          ${j.duration ? `<span class="sep">·</span><span class="num">${fmtT(j.duration)}</span>` : ""}
          ${j.clip_count ? `<span class="sep">·</span><span>${j.clip_count} клип.</span>` : ""}
          ${active && j.stage ? `<span class="sep">·</span><span>${esc(j.stage)}</span>` : ""}</div>
        ${active ? `<div class="bar"><i style="width:${Math.round(j.progress*100)}%"></i></div>` : ""}
        ${j.error ? `<div class="err">${esc(j.error.slice(0, 220))}</div>` : ""}
      </div>
      ${badge(j.status, j.status === "running" ? ` <span class="num">${Math.round(j.progress*100)}%</span>` : "")}
    </div>`; }).join("") : `<div class="empty">Задач пока нет. Добавьте видео выше и нажмите «Запустить».</div>`;
  if (currentJob) openJob(currentJob, true);
}

// ---------------------------------------------------------------- job modal
async function openJob(id, refresh = false) {
  const j = await api("/api/jobs/" + id);
  if (refresh && (!$("#modal").classList.contains("open") || currentJob !== id)) return;
  if (refresh && j.status === $("#modalBody").dataset.status && j.clips.length === +$("#modalBody").dataset.n) {
    const bar = $("#jobBar i"); if (bar) bar.style.width = Math.round(j.progress*100) + "%";
    const st = $("#jobStage"); if (st) st.textContent = j.stage || ""; return;
  }
  currentJob = id;
  const active = ["running","queued","uploading"].includes(j.status);
  openModal(`
    <div class="head" style="margin-bottom:8px;padding-right:40px"><div class="titles"><span class="eyebrow">${MODE_INFO[j.mode]?.[1] || j.mode}</span>
      <h1>${esc(j.title || "Видео #" + j.id)}</h1></div>${badge(j.status)}</div>
    <p class="muted" style="margin:0 0 12px">${j.duration ? `<span class="num">${fmtT(j.duration)}</span> · ` : ""}${j.source_url ? `<a href="${esc(j.source_url)}" target="_blank">источник</a> · ` : ""}<span id="jobStage">${esc(j.stage || "")}</span></p>
    ${active ? `<div class="bar" id="jobBar" style="margin-bottom:14px"><i style="width:${Math.round(j.progress*100)}%"></i></div>` : ""}
    ${j.error ? `<p class="err">${esc(j.error)}</p>` : ""}
    <div class="actions" style="margin:4px 0 20px">
      ${j.clips.length ? `<button class="btn primary" onclick="postDialog(${JSON.stringify(j.clips.map(c => c.id))})">${ic("send")}Опубликовать все · ${j.clips.length}</button>` : ""}
      ${active ? `<button class="btn" onclick="cancelJob(${j.id})">${ic("stop")}Остановить</button>` : `<button class="btn" onclick="rerunJob(${j.id})">${ic("refresh")}Перезапустить с другими настройками</button>`}
      <div class="spacer"></div><button class="btn danger" onclick="deleteJob(${j.id})">${ic("trash")}Удалить</button>
    </div>
    <div class="grid">${j.clips.map(clipCard).join("")}</div>
    ${j.transcript_text ? `<details class="tr mt"><summary>Транскрипт</summary><div class="transcript">${esc(j.transcript_text)}</div></details>` : ""}`);
  $("#modalBody").dataset.status = j.status; $("#modalBody").dataset.n = j.clips.length;
  bindClipCards($("#modalBody"));
}
async function cancelJob(id) { await api(`/api/jobs/${id}/cancel`, {method: "POST"}); toast("Остановлено"); refreshDash(); }
async function deleteJob(id) {
  const b = event.currentTarget;
  if (!b.dataset.sure) { b.dataset.sure = 1; b.innerHTML = ic("trash") + "Точно удалить?"; return; }
  await api("/api/jobs/" + id, {method: "DELETE"}); closeModal(); toast("Задача удалена"); refreshDash();
}
function rerunJob(id) {
  closeModal(); showTab("dash");
  toast("Выберите режим и параметры, затем «Запустить». Видео и транскрипт возьмутся из задачи.", 5000);
  $("#runBtn").dataset.rerun = id;
  $(".drop-inner", drop).innerHTML = `<b>Исходник задачи #${id}</b><span>будет использован повторно</span>`; drop.classList.add("has");
}

// ---------------------------------------------------------------- clips
function clipCard(c) {
  const posted = (c.posts || []).map(p => `<span title="${esc(p.name)}: ${STATUS[p.status]}" class="badge b-${p.status}" style="padding:0 7px 0 6px">${MONO[p.platform] || ""}</span>`).join("");
  return `<div class="clip ${SELECTED.has(c.id) ? "sel" : ""}" data-id="${c.id}">
    <div class="media">
      <input type="checkbox" class="pick" aria-label="Выбрать клип" ${SELECTED.has(c.id) ? "checked" : ""}>
      ${c.score ? `<div class="score">${ic("flame")}${Math.round(c.score)}</div>` : ""}
      <video src="${c.url}" poster="${c.thumb_url || ""}" controls preload="none"></video>
    </div>
    <div class="body">
      <input class="ct-in" value="${esc(c.title)}" placeholder="Заголовок" aria-label="Заголовок">
      <textarea class="cd-in" placeholder="Описание" aria-label="Описание">${esc(c.description)}</textarea>
      <input class="ch-in" value="${esc(c.hashtags)}" placeholder="#хэштеги" aria-label="Хэштеги">
      <div class="meta"><span>${fmtT(c.start)}–${fmtT(c.end)}</span><span class="sep">·</span><span>${Math.round(c.end - c.start)} с</span>
        <span class="sep">·</span><span>${(c.size/1048576).toFixed(1)} МБ</span><span class="ph">${posted}</span></div>
      <div class="btns">
        <button class="btn sm primary" data-act="post">${ic("send")}Опубликовать</button>
        <a class="btn sm icon" href="/api/clips/${c.id}/download" title="Скачать">${ic("download")}</a>
        <button class="btn sm icon danger" data-act="del" title="Удалить">${ic("trash")}</button>
      </div>
    </div></div>`;
}
function bindClipCards(root) {
  $$(".clip", root).forEach(el => {
    const id = +el.dataset.id;
    $(".pick", el).onchange = e => { e.target.checked ? SELECTED.add(id) : SELECTED.delete(id); el.classList.toggle("sel", e.target.checked); updSel(); };
    const save = async () => { await api("/api/clips/" + id, {method: "PATCH", json: {title: $(".ct-in", el).value, description: $(".cd-in", el).value, hashtags: $(".ch-in", el).value}}); toast("Сохранено", 1200); };
    [".ct-in", ".cd-in", ".ch-in"].forEach(s => $(s, el).onchange = save);
    $('[data-act="post"]', el).onclick = () => postDialog([id]);
    const del = $('[data-act="del"]', el);
    del.onclick = async () => {
      if (!del.dataset.sure) { del.dataset.sure = 1; del.title = "Нажмите ещё раз, чтобы удалить"; del.style.color = "var(--err)"; toast("Нажмите ещё раз, чтобы удалить клип"); return; }
      await api("/api/clips/" + id, {method: "DELETE"}); el.remove(); SELECTED.delete(id); updSel(); toast("Клип удалён");
    };
  });
}
function updSel() { $("#selCount").textContent = SELECTED.size ? `Выбрано: ${SELECTED.size}` : ""; }
async function loadClips() {
  CLIPS = await api("/api/clips");
  $("#clipGrid").innerHTML = CLIPS.length ? CLIPS.map(clipCard).join("") : `<div class="empty-state" style="grid-column:1/-1">Клипов пока нет. Они появятся здесь после первой задачи.</div>`;
  bindClipCards($("#clipGrid")); updSel();
}
$("#selAll").onclick = () => { const all = SELECTED.size < CLIPS.length; SELECTED = new Set(all ? CLIPS.map(c => c.id) : []); loadClips(); };
$("#postSel").onclick = () => SELECTED.size ? postDialog([...SELECTED]) : toast("Отметьте клипы галочкой в углу превью");

// ---------------------------------------------------------------- post dialog
function localNow(offsetMin = 0) { const d = new Date(Date.now() + offsetMin*60000); d.setSeconds(0, 0);
  return new Date(d - d.getTimezoneOffset()*60000).toISOString().slice(0, 16); }
async function postDialog(clipIds) {
  ACCOUNTS = await api("/api/accounts");
  if (!ACCOUNTS.length) { closeModal(); toast("Сначала подключите соцсеть"); return showTab("accounts"); }
  openModal(`<div class="titles" style="display:flex;flex-direction:column;gap:6px"><span class="eyebrow">Публикация</span><h1>${clipIds.length} ${clipIds.length === 1 ? "клип" : "клипа(ов)"}</h1></div>
    <div class="form" style="margin-top:20px">
      <label>Куда<div class="acc-picks" id="pdAcc">${ACCOUNTS.map(a => `<span class="pill on" data-id="${a.id}">${plat(a.platform)}${esc(a.name)}</span>`).join("")}</div></label>
      <div class="row">
        <label>Когда<select id="pdWhen"><option value="now">Сразу</option><option value="at">По расписанию</option></select></label>
        <label>Дата и время<input type="datetime-local" id="pdAt" value="${localNow(60)}"></label>
        <label>Интервал между клипами, мин<input type="number" id="pdInt" value="${clipIds.length > 1 ? 120 : 0}" min="0"></label>
      </div>
      <label>Своя подпись<textarea id="pdCap" placeholder="Если пусто — заголовок, описание и хэштеги клипа"></textarea></label>
      <div class="actions"><button class="btn primary big" id="pdGo">${ic("send")}Поставить в очередь</button></div>
    </div>`, true);
  $$("#pdAcc .pill").forEach(p => p.onclick = () => p.classList.toggle("on"));
  $("#pdGo").onclick = async () => {
    const acc = $$("#pdAcc .pill.on").map(p => +p.dataset.id);
    if (!acc.length) return toast("Выберите хотя бы один аккаунт");
    const at = $("#pdWhen").value === "at" ? new Date($("#pdAt").value).getTime()/1000 : null;
    await api("/api/posts", {method: "POST", json: {clip_ids: clipIds, account_ids: acc, scheduled_at: at,
      interval_minutes: +$("#pdInt").value || 0, caption: $("#pdCap").value.trim() || null}});
    closeModal(); toast("Добавлено в очередь"); SELECTED.clear(); showTab("posts");
  };
}

// ---------------------------------------------------------------- posts
$$("#postFilter button").forEach(b => b.onclick = () => { POST_FILTER = b.dataset.f; $$("#postFilter button").forEach(x => x.classList.toggle("on", x === b)); loadPosts(); });
async function loadPosts() {
  let posts = await api("/api/posts");
  if (POST_FILTER) posts = posts.filter(p => p.status === POST_FILTER || (POST_FILTER === "scheduled" && p.status === "posting"));
  $("#posts").innerHTML = posts.length ? `<div class="table-wrap"><table><tr><th style="width:48px"></th><th>Клип</th><th>Куда</th><th>Время</th><th>Статус</th><th></th></tr>
    ${posts.map(p => `<tr>
      <td>${p.thumb_url ? `<img src="${p.thumb_url}" alt="">` : ""}</td>
      <td style="min-width:200px"><span style="color:var(--ink)">${esc(p.clip_title || "Клип удалён")}</span>${p.error ? `<div class="err">${linkify(p.error.slice(0, 400))}</div>` : ""}</td>
      <td><span class="acc-cell">${plat(p.platform)}${esc(p.account_name || "—")}</span></td>
      <td class="num" style="white-space:nowrap">${fmtDate(p.scheduled_at)}</td>
      <td style="white-space:nowrap">${badge(p.status)}${p.result?.url ? ` <a href="${esc(p.result.url)}" target="_blank" style="font-size:12px;margin-left:6px">открыть</a>` : ""}</td>
      <td style="white-space:nowrap;text-align:right">
        ${p.status === "scheduled" ? `<button class="btn sm" onclick="postAct(${p.id},'now')">Опубликовать сейчас</button>` : ""}
        ${p.status === "failed" ? `<button class="btn sm" onclick="postAct(${p.id},'retry')">${ic("refresh")}Повторить</button>` : ""}
        ${p.status !== "posting" ? `<button class="btn sm icon ghost" title="Убрать из очереди" onclick="postDel(${p.id})">${ic("x")}</button>` : ""}</td></tr>`).join("")}</table></div>`
    : `<div class="empty">${POST_FILTER ? "Здесь пусто" : "Очередь пуста. Выберите клипы и нажмите «Опубликовать»."}</div>`;
}
async function postAct(id, a) { await api(`/api/posts/${id}/${a}`, {method: "POST"}); toast(a === "now" ? "Публикую…" : "Поставлено на повтор"); setTimeout(loadPosts, 600); }
async function postDel(id) { await api("/api/posts/" + id, {method: "DELETE"}); loadPosts(); }

// ---------------------------------------------------------------- accounts
const PLAT_DESC = {
  instagram: "Reels в ваш профиль. Подключается входом в аккаунт.",
  tiktok: "Видео в ваш профиль. Подключается входом в аккаунт.",
  youtube: "Shorts на канал. Подключается входом в Google.",
  telegram: "Видео в канал через бота. Нужен токен от @BotFather.",
};
async function loadAccounts() {
  ACCOUNTS = await api("/api/accounts");
  $("#accList").innerHTML = ACCOUNTS.length ? ACCOUNTS.map(a => `<div class="acc">
      <div class="top">${plat(a.platform, true)}<div style="min-width:0"><div class="n">${esc(a.name)}</div>
        <div class="p">${META.platforms[a.platform]?.label || a.platform} · ${a.method === "browser" ? "вход в аккаунт" : "API"}</div></div></div>
      <div class="btns">
        <button class="btn sm" onclick="testAcc(${a.id})">${ic("check")}Проверить</button>
        ${a.platform !== "youtube" && a.method !== "browser" ? `<button class="btn sm" onclick="accForm('${a.platform}', ${a.id})">Изменить</button>` : ""}
        <div class="spacer"></div>
        <button class="btn sm danger" onclick="delAcc(${a.id}, this)">Отключить</button></div></div>`).join("")
    : `<div class="empty-state" style="grid-column:1/-1">Ни одна соцсеть не подключена. Выберите платформу ниже.</div>`;
  $("#platforms").innerHTML = Object.entries(META.platforms).map(([k, p]) =>
    `<div class="plat-card" tabindex="0" onclick="accForm('${k}')" onkeydown="event.key==='Enter'&&accForm('${k}')">
      <div style="display:flex;align-items:center;gap:12px">${plat(k, true)}<b>${p.label}</b>${ic("plus", "")}</div>
      <span>${PLAT_DESC[k] || esc(p.help)}</span></div>`).join("");
  renderApAccounts();
}
function renderApAccounts() {
  if (!ACCOUNTS.length) return;
  $("#apAccounts").innerHTML = ACCOUNTS.map(a => `<span class="pill" data-id="${a.id}">${plat(a.platform)}${esc(a.name)}</span>`).join("");
  $$("#apAccounts .pill").forEach(p => p.onclick = () => p.classList.toggle("on"));
  updApSummary();
}
function accForm(platform, id, viaApi = false) {
  const p = META.platforms[platform];
  const acc = id ? ACCOUNTS.find(a => a.id === id) : null;
  if (p.browser_login && !acc && !viaApi) {
    openModal(`<div class="titles" style="display:flex;flex-direction:column;gap:6px"><span class="eyebrow">Подключение</span><h1>${p.label}</h1></div>
      <div class="choice">
        <div class="rec" onclick="browserLogin('${platform}')"><b>${ic("lock")}Войти в аккаунт<span class="tag">Проще</span></b>
          <span>Откроется окно браузера: войдите в ${p.label} как обычно и закройте окно. Ключи и приложения разработчика не нужны.</span></div>
        <div onclick="accForm('${platform}', null, true)"><b>${ic("code")}Официальный API</b>
          <span>Нужен токен или приложение разработчика. Не зависит от изменений дизайна сайта.</span></div>
      </div>
      <label style="margin-top:16px">Название — для себя<input id="blName" placeholder="${p.label}"></label>`, true);
    return;
  }
  if (platform === "youtube") {
    openModal(`<div class="titles" style="display:flex;flex-direction:column;gap:6px"><span class="eyebrow">Подключение через API</span><h1>YouTube</h1></div>
      <ol class="steps">
        <li>В <a href="https://console.cloud.google.com/apis/library/youtube.googleapis.com" target="_blank">Google Cloud Console</a> включите <b>YouTube Data API v3</b>.</li>
        <li>APIs &amp; Services → OAuth consent screen: добавьте свой аккаунт в Test users.</li>
        <li>Credentials → Create credentials → OAuth client ID, тип <b>Desktop app</b>. Скачайте JSON.</li>
        <li>Загрузите файл ниже и разрешите доступ в окне Google.</li></ol>
      <div class="form"><label>client_secret.json<input type="file" id="ytFile" accept=".json"></label>
      <label>Название — для себя<input id="ytName" placeholder="Мой канал"></label>
      <div class="actions"><button class="btn primary" id="ytGo">Подключить</button><span class="muted" id="ytMsg"></span></div></div>`, true);
    $("#ytGo").onclick = async () => {
      const f = $("#ytFile").files[0]; if (!f) return toast("Выберите файл client_secret.json");
      const fd = new FormData(); fd.append("client_secret", f); fd.append("name", $("#ytName").value);
      $("#ytMsg").textContent = "Завершите вход в открывшемся окне Google…"; $("#ytGo").disabled = true;
      try { const r = await api("/api/accounts/youtube", {method: "POST", body: fd}); toast("Подключено: " + r.name); closeModal(); loadAccounts(); }
      catch (e) { $("#ytMsg").textContent = e.message; $("#ytGo").disabled = false; }
    };
    return;
  }
  const s = acc?.settings || {};
  openModal(`<div class="titles" style="display:flex;flex-direction:column;gap:6px"><span class="eyebrow">${acc ? "Изменение" : "Подключение"}</span><h1>${p.label}</h1></div>
    <p class="note">${esc(p.help)}</p>
    <div class="form">
      <label>Название — для себя<input id="af_name" value="${esc(acc?.name || "")}" placeholder="определится автоматически"></label>
      ${p.fields.map(f => f.type === "select"
        ? `<label>${esc(f.label)}<select data-k="${f.key}">${f.options.map(o => `<option ${(s[f.key] ?? f.default) === o ? "selected" : ""}>${o}</option>`).join("")}</select></label>`
        : `<label>${esc(f.label)}<input data-k="${f.key}" ${f.secret ? 'type="password"' : ""} value="${esc(s[f.key] ?? f.default ?? "")}"></label>`).join("")}
      <div class="actions"><button class="btn primary" id="afGo">${acc ? "Сохранить" : "Подключить"}</button><span class="err" id="afMsg"></span></div>
    </div>`, true);
  $("#afGo").onclick = async () => {
    const creds = {}; $$("#modalBody [data-k]").forEach(i => { if (i.value !== "") creds[i.dataset.k] = i.value; });
    $("#afGo").disabled = true; $("#afMsg").textContent = "";
    try {
      if (acc) await api("/api/accounts/" + id, {method: "PATCH", json: {platform, name: $("#af_name").value, credentials: creds}});
      else await api("/api/accounts", {method: "POST", json: {platform, name: $("#af_name").value, credentials: creds}});
      closeModal(); toast("Подключено"); loadAccounts();
    } catch (e) { $("#afMsg").textContent = e.message; $("#afGo").disabled = false; }
  };
}
async function browserLogin(platform) {
  const name = $("#blName")?.value.trim() || "";
  let r;
  try { r = await api("/api/accounts/login", {method: "POST", json: {platform, name}}); } catch (e) { return toast(e.message, 6000); }
  const label = META.platforms[platform].label;
  openModal(`<div class="titles" style="display:flex;flex-direction:column;gap:6px"><span class="eyebrow">Вход в аккаунт</span><h1>${label}</h1></div>
    <ol class="steps">
      <li>Открылось отдельное окно браузера. Войдите в <b>${label}</b> как обычно.</li>
      <li>Когда увидите свою ленту или студию, <b>закройте это окно</b>.</li>
    </ol>
    <div class="cli-box"><span class="msg" id="blStatus"><span class="dot"></span>Жду, пока вы войдёте и закроете окно</span></div>`, true);
  const poll = setInterval(async () => {
    let st; try { st = await api("/api/accounts/login/" + r.token); } catch { clearInterval(poll); return; }
    const el = $("#blStatus"); if (!el) return clearInterval(poll);
    if (st.status === "checking") el.innerHTML = `<span class="dot on"></span>Проверяю вход`;
    if (st.status === "done") { clearInterval(poll); closeModal(); toast(label + " подключён"); loadAccounts(); }
    if (st.status === "error") { clearInterval(poll); el.innerHTML = `<span class="err">${esc(st.error)}</span>
        <button class="btn sm primary" onclick="browserLogin('${platform}')">Попробовать снова</button>`; }
  }, 2000);
}
async function testAcc(id) { toast("Проверяю…"); const r = await api(`/api/accounts/${id}/test`, {method: "POST"}); toast(r.ok ? "Работает: " + r.name : "Не работает: " + r.error, 6000); }
async function delAcc(id, btn) {
  if (!btn.dataset.sure) { btn.dataset.sure = 1; btn.textContent = "Точно отключить?"; return; }
  await api("/api/accounts/" + id, {method: "DELETE"}); toast("Аккаунт отключён"); loadAccounts();
}

// ---------------------------------------------------------------- settings
async function loadSettings() {
  const s = await api("/api/settings");
  $$("#settingsForm [name]").forEach(i => i.value = String(s[i.name] ?? ""));
  loadCliStatus();
}
async function loadCliStatus() {
  const box = $("#cliBox"); box.innerHTML = `<span class="msg"><span class="dot"></span>Проверяю Claude CLI…</span>`;
  const c = await api("/api/claude/status");
  if (!c.installed) box.innerHTML = `<span class="msg">${ic("alert")}Claude CLI не найден. Установите: <code>npm i -g @anthropic-ai/claude-code</code></span>
      <button class="btn sm" onclick="loadCliStatus()">Проверить снова</button>`;
  else if (!c.logged_in) box.innerHTML = `<span class="msg"><span class="dot"></span>Claude CLI найден, вход не выполнен</span>
      <button class="btn sm primary" onclick="cliLogin()">Войти в Claude</button><button class="btn sm" onclick="loadCliStatus()">Проверить снова</button>`;
  else box.innerHTML = `<span class="msg"><span class="dot on"></span>Claude CLI подключён${c.email ? " · " + esc(c.email) : ""}</span>`;
  refreshDash();
}
async function cliLogin() {
  await api("/api/claude/login", {method: "POST"});
  toast("Откроется окно консоли: войдите через браузер, затем нажмите «Проверить снова»", 7000);
}
$("#saveSettings").onclick = async () => {
  const body = {}; $$("#settingsForm [name]").forEach(i => body[i.name] = i.value.trim());
  await api("/api/settings", {method: "POST", json: body}); toast("Настройки сохранены"); loadSettings(); refreshDash();
};
$("#stopServer").onclick = async e => {
  const b = e.currentTarget;
  if (!b.dataset.sure) { b.dataset.sure = 1; b.textContent = "Точно остановить? Публикации по расписанию встанут"; return; }
  try { await api("/api/shutdown", {method: "POST"}); } catch {}
  document.querySelector("main .wrap").innerHTML = `<div class="empty-state" style="margin-top:40px">ClipForge остановлен. Чтобы запустить снова, откройте <code>ClipForge.vbs</code> или <code>start.bat</code>.</div>`;
};

// ---------------------------------------------------------------- boot
(async () => {
  META = await api("/api/meta");
  renderModes(); renderOpts();
  ACCOUNTS = await api("/api/accounts"); renderApAccounts();
  $("#apStart").value = localNow(10);
  refreshDash();
  setInterval(() => {
    if ($("#tab-dash").classList.contains("active") || currentJob) refreshDash();
    if ($("#tab-posts").classList.contains("active")) loadPosts();
  }, 2500);
})();
