// Meeting Scribe 手機頁：WebSocket 接收即時字幕；斷線自動重連並從 hello 狀態補回歷史。
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const hist = $("history");
  let speakers = { system: "對方", mic: "我" };
  let recording = false;
  let elapsedBase = 0, elapsedAt = 0;
  const finals = new Map();   // id → li
  const slides = new Map();   // index → li
  const items = [];           // {t, li}，依時間排序插入

  // 網址中的 token 已由伺服器存成 cookie，從網址列移除，避免截圖或分享時外流
  if (location.search.includes("t=")) history.replaceState(null, "", "/");

  const fmt = (t) => {
    t = Math.max(0, Math.floor(t));
    const h = String(Math.floor(t / 3600)).padStart(2, "0");
    const m = String(Math.floor((t % 3600) / 60)).padStart(2, "0");
    return `${h}:${m}:${String(t % 60).padStart(2, "0")}`;
  };
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };

  function toast(msg) {
    const t = $("toast"); t.textContent = msg; t.hidden = false;
    clearTimeout(toast.timer); toast.timer = setTimeout(() => (t.hidden = true), 1800);
  }

  // ---- 自動捲動：在底部時跟著新內容；往上捲時暫停並顯示「回到最新」 ----
  const atBottom = () => hist.scrollHeight - hist.scrollTop - hist.clientHeight < 24;
  hist.addEventListener("scroll", () => { if (atBottom()) $("latest").hidden = true; });
  $("latest").onclick = () => { hist.scrollTop = hist.scrollHeight; $("latest").hidden = true; };

  function insert(t, li) {
    const stick = atBottom();
    let i = items.length;
    while (i > 0 && items[i - 1].t > t) i--;
    items.splice(i, 0, { t, li });
    hist.insertBefore(li, items[i + 1] ? items[i + 1].li : null);
    applyFilter(li);
    if (stick) hist.scrollTop = hist.scrollHeight; else $("latest").hidden = false;
  }
  function removeLi(li) {
    const i = items.findIndex((x) => x.li === li);
    if (i >= 0) items.splice(i, 1);
    li.remove();
  }

  // ---- 搜尋 ----
  const query = () => $("search").value.trim().toLowerCase();
  function applyFilter(li) { const q = query(); li.hidden = !!q && !li.textContent.toLowerCase().includes(q); }
  $("search").addEventListener("input", () => items.forEach((x) => applyFilter(x.li)));

  // ---- 目前字幕 ----
  const capTimers = {};
  function caption(ch, text, partial) {
    const c = $("cap-" + ch); if (!c) return;
    c.textContent = text; c.classList.toggle("partial", !!partial);
    clearTimeout(capTimers[ch]);
    if (!partial) capTimers[ch] = setTimeout(() => { c.textContent = ""; }, 5000);
  }

  // ---- 歷史項目 ----
  function addFinal(f) {
    if (finals.has(f.id)) return;
    const li = el("li"); li.dataset.ch = f.channel;
    li.append(el("span", "ts", fmt(f.t0)), el("span", "sp", speakers[f.channel] || f.channel), el("span", "", f.text));
    finals.set(f.id, li); insert(f.t0, li);
  }
  function addMark(t) {
    const li = el("li", "mark"); li.append(el("span", "ts", fmt(t)), el("span", "", "⭐ 重點標記"));
    insert(t, li);
  }
  function addSlide(s) {
    const old = slides.get(s.index);
    if (old) { const img = old.querySelector("img"); if (img) img.src = s.url + "?v=" + Date.now(); return; }
    const li = el("li", "slide");
    li.append(el("span", "ts", fmt(s.t)), el("span", "", s.manual ? `📸 手動擷取 ${s.index}` : `📊 投影片 ${s.index}`));
    const img = el("img"); img.loading = "lazy"; img.src = s.url; img.alt = "投影片";
    img.onclick = () => { $("viewer-img").src = img.src; $("viewer").hidden = false; };
    li.append(img, el("div", "ocr"));
    slides.set(s.index, li); insert(s.t, li);
  }
  $("viewer").onclick = () => ($("viewer").hidden = true);

  function reset(state) {
    finals.clear(); slides.clear(); items.length = 0; hist.innerHTML = "";
    recording = !!state.recording;
    $("idle").hidden = recording; $("live").hidden = !recording;
    $("mark").disabled = $("snap").disabled = !recording;
    $("dot").className = "dot " + (recording ? "on" : "idle");
    if (!recording) { $("title").textContent = "Meeting Scribe"; $("elapsed").textContent = ""; return; }
    speakers = state.speakers || speakers;
    $("who-system").textContent = speakers.system;
    document.querySelector('.caption[data-ch="mic"]').hidden = !state.has_mic;  // 沒錄麥克風就不顯示「我」
    $("title").textContent = state.title || "會議";
    elapsedBase = state.elapsed || 0; elapsedAt = Date.now();
    (state.finals || []).forEach(addFinal);
    (state.marks || []).forEach(addMark);
    (state.slides || []).forEach(addSlide);
    hist.scrollTop = hist.scrollHeight;
  }

  setInterval(() => { if (recording) $("elapsed").textContent = fmt(elapsedBase + (Date.now() - elapsedAt) / 1000); }, 1000);

  function onEvent(ev) {
    switch (ev.type) {
      case "hello": reset(ev); break;
      case "partial": caption(ev.channel, ev.text, true); break;
      case "final": caption(ev.channel, ev.text, false); addFinal(ev); break;
      case "final_drop": $("cap-" + ev.channel).textContent = ""; break;
      case "retract": { const li = finals.get(ev.id); if (li) { finals.delete(ev.id); removeLi(li); } $("cap-mic").textContent = ""; break; }
      case "mark": addMark(ev.t); break;
      case "slide": addSlide(ev); break;
      case "slide_ocr": { const li = slides.get(ev.index); if (li) li.querySelector(".ocr").textContent = ev.text; break; }
      case "status":
        if (ev.recording && !recording) refresh();  // 電腦開始新一場錄製
        if (ev.recording) { elapsedBase = ev.elapsed; elapsedAt = Date.now(); }
        break;
      case "stopped": reset({ recording: false }); toast("錄製已結束"); break;
      case "error": toast(ev.message); break;
    }
  }

  async function refresh() {
    try { const r = await fetch("/api/state"); if (r.ok) reset(await r.json()); } catch (_) { /* 等重連 */ }
  }

  // ---- WebSocket 與重連 ----
  let ws, retry = 0;
  function connect() {
    ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws/live");
    ws.onopen = () => { retry = 0; };
    ws.onmessage = (m) => { try { onEvent(JSON.parse(m.data)); } catch (e) { console.error(e); } };
    ws.onclose = (e) => {
      $("dot").className = "dot";
      if (e.code === 4401) { $("title").textContent = "連線已失效，請重新掃描 QR code"; return; }
      setTimeout(connect, Math.min(10000, 500 * 2 ** retry++));
    };
  }
  document.addEventListener("visibilitychange", () => {   // 手機解鎖回到頁面時立刻重連
    if (document.visibilityState === "visible" && (!ws || ws.readyState > 1)) connect();
  });

  // ---- 按鈕 ----
  async function post(path, okMsg) {
    try {
      const r = await fetch(path, { method: "POST" });
      const body = await r.json().catch(() => ({}));
      toast(r.ok ? okMsg : (body.detail || "失敗"));
    } catch (_) { toast("連線中斷，請稍後再試"); }
  }
  $("mark").onclick = () => post("/api/mark", "⭐ 已標記重點");
  $("snap").onclick = () => post("/api/snapshot", "📸 已擷取畫面");

  connect();
})();
