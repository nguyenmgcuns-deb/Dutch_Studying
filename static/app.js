"use strict";
/* ---------- helpers ---------- */
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const sleep = ms => new Promise(r => setTimeout(r, ms));
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const shuffle = a => { a = [...a]; for (let i = a.length - 1; i > 0; i--) { const j = Math.random() * (i + 1) | 0; [a[i], a[j]] = [a[j], a[i]]; } return a; };
const norm = s => s.toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "").replace(/[^a-z0-9 ]/g, "").replace(/\s+/g, " ").trim();
const stripArt = s => s.replace(/^(de|het|een)\s+/i, "");

async function api(path, opts = {}) {
  const o = { headers: {}, ...opts };
  if (o.json !== undefined) { o.body = JSON.stringify(o.json); o.headers["Content-Type"] = "application/json"; o.method = o.method || "POST"; delete o.json; }
  const r = await fetch(path, o);
  let data = null; try { data = await r.json(); } catch (e) { /* not json */ }
  if (!r.ok) throw new Error((data && data.error) || `Lỗi ${r.status}`);
  return data;
}
function toast(msg, ms = 3200) { const t = $("#toast"); t.textContent = msg; t.classList.remove("hidden"); clearTimeout(toast.t); toast.t = setTimeout(() => t.classList.add("hidden"), ms); }
/* Background job: poll progress, show elapsed time, and let the rat run its wheel while we wait. */
async function runJob(id, onProg) {
  const t0 = Date.now(), mmss = () => { const s = Math.round((Date.now() - t0) / 1000); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
  Rat.busy();
  try {
    for (;;) {
      const j = await api("/api/jobs/" + id);
      onProg && onProg(`${j.progress} · ⏱ ${mmss()}`);
      if (j.status === "done") { Rat.finish(true); return j.result; }
      if (j.status === "error") throw new Error(j.error);
      await sleep(1500);
    }
  } catch (e) { Rat.finish(false); throw e; }
}
/* Upload a document. Image-only PDFs / photos come back as a background OCR job (~20 s per page on a free key). */
async function uploadDoc(file, onProg) {
  const fd = new FormData(); fd.append("file", file);
  onProg && onProg(`Đang tải ${file.name} lên…`);
  const r = await api("/api/docs/upload", { method: "POST", body: fd });
  if (!r.job) return r;
  onProg && onProg(`${file.name}: ${r.ocr_pages} trang là ảnh → AI đọc chữ (~20 giây/trang)…`);
  return runJob(r.job, onProg);
}
function openModal(html) { $("#modalBody").innerHTML = html; $("#modal").classList.remove("hidden"); }
function closeModal() { $("#modal").classList.add("hidden"); $("#modalBody").innerHTML = ""; stopSpeech(); document.onkeydown = null; }
$("#modalClose").onclick = closeModal;
$("#modal").addEventListener("mousedown", e => { if (e.target.id === "modal") closeModal(); });

/* ---------- text to speech (Dutch) ---------- */
/* Natural neural voice from the server (/api/tts, default Fenna = female, Netherlands).
   "browser" = the OS/browser voice, also used automatically if the server voice fails. */
let ttsVoice = localStorage.getItem("ttsVoice") || "nl-NL-FennaNeural";
let nlVoice = null, warned = false;
const FEMALE = /fenna|colette|dena|ellen|claire|google nederlands|female|vrouw/i;
function loadVoices() {
  if (!("speechSynthesis" in window)) return;
  const nl = speechSynthesis.getVoices().filter(x => x.lang.replace("_", "-").toLowerCase().startsWith("nl"));
  const nlNL = nl.filter(x => /nl-nl/i.test(x.lang.replace("_", "-")));
  // prefer: female Netherlands voice > any Netherlands voice > female Flemish > any Dutch
  nlVoice = nlNL.find(x => FEMALE.test(x.name)) || nlNL[0] || nl.find(x => FEMALE.test(x.name)) || nl[0] || null;
}
if ("speechSynthesis" in window) { speechSynthesis.onvoiceschanged = loadVoices; loadVoices(); }
const player = new Audio();
let sayDone = null;
const stopSpeech = () => { player.pause(); if ("speechSynthesis" in window) speechSynthesis.cancel(); if (sayDone) { sayDone(); sayDone = null; } };
function sayBrowser(text, rate, done) {
  if (!("speechSynthesis" in window)) { toast("Trình duyệt không hỗ trợ giọng đọc."); return done(); }
  const u = new SpeechSynthesisUtterance(text);
  u.lang = "nl-NL"; u.rate = rate; if (nlVoice) u.voice = nlVoice;
  u.onend = u.onerror = done;
  speechSynthesis.speak(u);
  if (!nlVoice && !warned) { warned = true; toast("Máy chưa có giọng Hà Lan – cài 'Dutch (Netherlands)' trong cài đặt giọng nói của hệ điều hành để nghe chuẩn hơn."); }
}
/* Returns a promise that resolves when the sentence has finished (or was interrupted). */
function say(text, rate = 0.9) {
  stopSpeech();
  return new Promise(resolve => {
    sayDone = resolve;
    const done = () => { if (sayDone === resolve) sayDone = null; resolve(); };
    if (ttsVoice === "browser") return sayBrowser(text, rate, done);
    const pct = Math.round((rate - 1) * 100);
    player.src = `/api/tts?v=${encodeURIComponent(ttsVoice)}&r=${pct}&t=${encodeURIComponent(text)}`;
    player.onended = done;
    player.onerror = () => { if (sayDone === resolve) sayBrowser(text, rate, done); };
    player.play().catch(err => { if (err.name !== "AbortError" && sayDone === resolve) sayBrowser(text, rate, done); });
  });
}
function voicePicker() {
  const sel = $("#voiceSel"); if (!sel) return;
  api("/api/tts/voices").then(r => {
    sel.innerHTML = r.voices.map(v => `<option value="${esc(v.id)}">🔊 ${esc(v.name)}</option>`).join("") + '<option value="browser">🔊 Giọng của trình duyệt</option>';
    sel.value = [...sel.options].some(o => o.value === ttsVoice) ? ttsVoice : r.default;
    ttsVoice = sel.value;
  }).catch(() => { sel.innerHTML = '<option value="browser">🔊 Giọng của trình duyệt</option>'; ttsVoice = "browser"; });
  sel.onchange = () => { ttsVoice = sel.value; localStorage.setItem("ttsVoice", ttsVoice); say("Hallo! Ik ben je Nederlandse lerares."); };
}
voicePicker();
/* light / dark toggle (choice is remembered) */
function themeSync() { const dark = document.documentElement.dataset.theme === "dark"; const b = $("#themeBtn"); if (b) { b.textContent = dark ? "☀️" : "🌙"; b.title = dark ? "Chuyển sang nền sáng" : "Chuyển sang nền tối"; } }
$("#themeBtn").onclick = () => { const t = document.documentElement.dataset.theme === "dark" ? "light" : "dark"; document.documentElement.dataset.theme = t; try { localStorage.setItem("theme", t); } catch (e) { /* private mode */ } themeSync(); };
themeSync();
const spk = t => `<button class="spk" data-say="${esc(t)}" title="Nghe">🔊</button>`;
document.addEventListener("click", e => { const b = e.target.closest("[data-say]"); if (b) { e.stopPropagation(); say(b.dataset.say); } });

/* ---------- speech recognition ---------- */
function makeRecognizer(onText, onEnd) {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) { toast("Trình duyệt này không hỗ trợ nhận giọng nói – hãy dùng Chrome/Edge, hoặc gõ chữ."); return null; }
  const r = new SR(); r.lang = "nl-NL"; r.interimResults = true; r.continuous = false;
  r.onresult = e => onText([...e.results].map(x => x[0].transcript).join(" "), e.results[e.results.length - 1].isFinal);
  r.onend = () => onEnd && onEnd();
  r.onerror = ev => { toast("Mic: " + ev.error); onEnd && onEnd(); };
  return r;
}

/* ---------- tiny markdown renderer ---------- */
function md(src) {
  const inline = s => esc(s).replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>").replace(/(^|[^*\w])\*([^*\s][^*]*)\*/g, "$1<i>$2</i>");
  const L = src.replace(/\r/g, "").split("\n"); const out = []; let i = 0;
  while (i < L.length) {
    const ln = L[i]; let m;
    if (/^```/.test(ln)) { const buf = []; i++; while (i < L.length && !/^```/.test(L[i])) buf.push(L[i++]); i++; out.push("<pre><code>" + esc(buf.join("\n")) + "</code></pre>"); continue; }
    if ((m = ln.match(/^(#{1,6})\s+(.*)/))) { out.push(`<h${m[1].length}>${inline(m[2])}</h${m[1].length}>`); i++; continue; }
    if (/^\s*(---+|\*\*\*+)\s*$/.test(ln)) { out.push("<hr>"); i++; continue; }
    if (/^\s*\|/.test(ln)) {
      const rows = []; while (i < L.length && /^\s*\|/.test(L[i])) rows.push(L[i++].trim().replace(/^\||\|$/g, "").split("|").map(c => c.trim()));
      const hdr = rows[0], body = rows.slice(1).filter(r => !r.every(c => /^:?-{2,}:?$/.test(c)));
      out.push("<table><thead><tr>" + hdr.map(c => `<th>${inline(c)}</th>`).join("") + "</tr></thead><tbody>" + body.map(r => "<tr>" + r.map(c => `<td>${inline(c)}</td>`).join("") + "</tr>").join("") + "</tbody></table>"); continue;
    }
    if (/^\s*[-*]\s+/.test(ln)) { const it = []; while (i < L.length && /^\s*[-*]\s+/.test(L[i])) it.push(`<li>${inline(L[i++].replace(/^\s*[-*]\s+/, ""))}</li>`); out.push("<ul>" + it.join("") + "</ul>"); continue; }
    if (/^\s*\d+[.)]\s+/.test(ln)) { const it = []; while (i < L.length && /^\s*\d+[.)]\s+/.test(L[i])) it.push(`<li>${inline(L[i++].replace(/^\s*\d+[.)]\s+/, ""))}</li>`); out.push("<ol>" + it.join("") + "</ol>"); continue; }
    if (/^>\s?/.test(ln)) { const b = []; while (i < L.length && /^>\s?/.test(L[i])) b.push(L[i++].replace(/^>\s?/, "")); out.push("<blockquote>" + inline(b.join(" ")) + "</blockquote>"); continue; }
    if (!ln.trim()) { i++; continue; }
    const p = []; while (i < L.length && L[i].trim() && !/^(#{1,6}\s|\s*[-*]\s|\s*\d+[.)]\s|\s*\||```|>)/.test(L[i])) p.push(L[i++]);
    out.push("<p>" + inline(p.join(" ")) + "</p>");
  }
  return out.join("\n");
}

/* ---------- router ---------- */
const view = $("#view");
const tabs = { vocab: vocabView, library: libraryView, grammar: grammarView, speak: speakView, docs: docsView };
function go(tab) {
  if (!tabs[tab]) tab = "vocab";
  $$("#nav button").forEach(b => b.classList.toggle("on", b.dataset.tab === tab));
  location.hash = tab; view.innerHTML = ""; tabs[tab]();
}
$("#nav").addEventListener("click", e => { const b = e.target.closest("button"); if (b) go(b.dataset.tab); });
api("/api/status").then(s => { const el = $("#llmstatus"); if (!s.llm) { el.textContent = "⚠ Chưa có GROQ_API_KEY"; el.title = "Các tính năng AI sẽ không chạy. Thêm GROQ_API_KEY vào file .env rồi khởi động lại server."; el.classList.add("bad"); } else { el.textContent = "✓ AI sẵn sàng"; el.title = "Model: " + s.model; } }).catch(() => { });

/* =====================================================================
   1. VOCAB
   ===================================================================== */
async function vocabView() {
  const decks = await api("/api/decks");
  view.innerHTML = `
    <h1>Từ vựng</h1><p class="sub">Tạo bộ thẻ, import từ link/file, học bằng flashcard, trắc nghiệm, gõ từ và ghép cặp – giống Quizlet.</p>
    <div class="row" style="margin-bottom:14px"><button class="b pri" id="newDeck">＋ Bộ thẻ mới</button><button class="b" id="impBtn">⬆ Import từ vựng (text / link / file)</button></div>
    <div id="impBox"></div>
    <div class="grid">${decks.map(d => `<div class="card deck" data-id="${d.id}"><b>${esc(d.name)}</b><div class="meta">${d.n} thẻ · đã thuộc ${d.known}</div><div class="bar"><i style="width:${d.n ? d.known / d.n * 100 : 0}%"></i></div></div>`).join("") || '<p class="sub">Chưa có bộ thẻ nào. Hãy tạo mới, import, hoặc thêm từ <b>Thư viện từ</b>.</p>'}</div>`;
  $("#newDeck").onclick = async () => { const n = prompt("Tên bộ thẻ:"); if (n === null) return; const d = await api("/api/decks", { json: { name: n } }); deckView(d.id); };
  $("#impBtn").onclick = importPanel;
  $$(".deck").forEach(el => el.onclick = () => deckView(+el.dataset.id));
}

function importPanel() {
  const box = $("#impBox");
  if (box.innerHTML) { box.innerHTML = ""; return; }
  box.innerHTML = `<div class="card"><div class="tabs" id="impTabs"><button class="chip on" data-m="text">Dán text</button><button class="chip" data-m="url">Link</button><button class="chip" data-m="file">File (PDF/PPTX/DOCX/TXT/CSV/ảnh)</button></div>
    <div class="row" style="margin-bottom:10px"><label class="f">Tên bộ thẻ<input id="impName" placeholder="vd. Hoofdstuk 3"></label>
    <label class="f">Nếu mỗi dòng là một cặp<select id="impOrder"><option value="nl-en">Hà Lan ⇒ Anh (huis = house)</option><option value="en-nl">Anh ⇒ Hà Lan (house = huis)</option></select></label></div>
    <div id="impIn"></div><div id="impEst" class="kbd" style="margin:6px 0"></div>
    <details class="limits"><summary>📏 Giới hạn &amp; nên import bao nhiêu?</summary><ul>
      <li><b>Cặp từ</b> (<code>huis = house</code>, Tab, dấu phẩy, = hoặc -): <b>không giới hạn</b>, nhập ngay, không cần AI.</li>
      <li><b>Chỉ có từ Hà Lan</b> (mỗi dòng 1 từ): AI dịch + viết câu ví dụ, <b>tối đa 300 từ</b>. Nên ≤ <b>100 từ</b>/lần (~30 giây).</li>
      <li><b>Link / văn bản dài / file</b>: AI chỉ đọc <b>~21.000 ký tự đầu</b> (≈ 4–5 trang A4, 6 phần, mỗi phần ≤ 40 từ). Nên dùng <b>1 bài hoặc 1 chương</b> (≤ 10.000 ký tự, ~1 phút).</li>
    </ul><p>Nhiều hơn mức nên dùng thì phần thừa <b>bị cắt</b> và chờ lâu hơn; key Groq miễn phí còn có thể bị giới hạn tốc độ (app tự thử lại). Hãy chia nhỏ để lấy đủ từ.</p></details>
    <button class="b pri" id="impGo">Import</button><div id="impOut"></div></div>`;
  let mode = "text";
  let draw = () => { $("#impIn").innerHTML = mode === "text" ? '<textarea id="impText" placeholder="huis = house&#10;de fiets&#10;het brood&#10;…"></textarea>' : mode === "url" ? '<input id="impUrl" type="url" style="width:100%" placeholder="https://… (trang web, file .txt/.csv công khai)">' : '<input id="impFile" type="file" accept=".pdf,.pptx,.docx,.txt,.csv,.md,.tsv,.png,.jpg,.jpeg,.webp">'; };
  const estimate = () => {
    const el = $("#impEst"), t = $("#impText"); if (!el) return;
    if (!t) { el.textContent = mode === "url" ? "Link: AI đọc tối đa ~21.000 ký tự đầu của trang." : "File: nên ≤ 1 chương; AI đọc tối đa ~21.000 ký tự đầu."; return; }
    const lines = t.value.split(/\r?\n/).filter(l => l.trim()), chars = t.value.length;
    if (!lines.length) { el.textContent = ""; return; }
    const pairs = lines.filter(l => /\t|;| = | - | – |\|/.test(l)).length, short = chars / lines.length < 30;
    let msg = `${lines.length} dòng · ${chars.toLocaleString()} ký tự → `, warn = false;
    if (pairs >= 3 && pairs >= lines.length - pairs) msg += "cặp từ: nhập ngay ✓";
    else if (lines.length >= 3 && short) { msg += `danh sách từ: ~${Math.max(5, Math.ceil(lines.length / 30) * 8)} giây`; if (lines.length > 300) { msg += " ⚠ quá 300 từ, phần sau bị bỏ"; warn = true; } else if (lines.length > 100) msg += " (hơi nhiều, nên ≤ 100)"; }
    else { msg += `văn bản: AI trích từ, ~${Math.min(6, Math.ceil(chars / 3500)) * 10} giây`; if (chars > 21000) { msg += " ⚠ quá ~21.000 ký tự, phần sau bị bỏ"; warn = true; } else if (chars > 10000) msg += " (hơi dài, nên ≤ 10.000)"; }
    el.textContent = msg; el.style.color = warn ? "var(--bad)" : "";
  };
  const draw0 = draw;
  draw = () => { draw0(); const t = $("#impText"); if (t) t.oninput = estimate; estimate(); };
  draw();
  $("#impTabs").onclick = e => { const b = e.target.closest("button"); if (!b) return; mode = b.dataset.m; $$("#impTabs .chip").forEach(c => c.classList.toggle("on", c === b)); draw(); };
  $("#impGo").onclick = async () => {
    const out = $("#impOut"), btn = $("#impGo"); btn.disabled = true; out.innerHTML = '<div class="prog">Đang xử lý…</div>';
    try {
      const body = { deck_name: $("#impName").value.trim(), order: $("#impOrder").value };
      if (mode === "text") body.text = $("#impText").value; else if (mode === "url") body.url = $("#impUrl").value.trim();
      else {
        const f = $("#impFile").files[0]; if (!f) throw new Error("Chưa chọn file"); const up = await uploadDoc(f, p => out.innerHTML = `<div class="prog">${esc(p)}</div>`); body.doc_id = up.id; body.deck_name = body.deck_name || f.name.replace(/\.\w+$/, "");
      }
      const { job } = await api("/api/vocab/import", { json: body });
      const res = await runJob(job, p => out.innerHTML = `<div class="prog">${esc(p)}</div>`);
      toast(`Đã thêm ${res.added} từ` + (res.notes && res.notes.length ? " · ⚠ " + res.notes.join(" ") : ""), res.notes && res.notes.length ? 9000 : 3200); deckView(res.deck_id);
    } catch (e) { out.innerHTML = `<div class="err">${esc(e.message)}</div>`; btn.disabled = false; }
  };
}

async function deckView(id) {
  const d = await api("/api/decks/" + id);
  tabs.vocab.current = id;
  view.innerHTML = `
    <div class="row sp"><div><button class="b" id="back">← Các bộ thẻ</button></div><div class="row"><button class="b" id="ren">✎ Đổi tên</button><button class="b" id="rst">↺ Đặt lại tiến độ</button><button class="b" id="exs" title="AI viết câu ví dụ ngắn, thông dụng">✨ Tạo câu ví dụ</button><button class="b" id="csv">⬇ CSV</button><button class="b danger" id="del">🗑 Xoá bộ</button></div></div>
    <h1 style="margin-top:14px">${esc(d.name)}</h1><p class="sub">${d.cards.length} thẻ · đã thuộc <span id="knownN">${d.cards.filter(c => c.box >= 2).length}</span> · <span class="kbd">rê chuột vào ○○○○○ rồi bấm để chọn tiến độ</span></p>
    <div class="row" style="margin-bottom:16px">
      <button class="b pri" data-mode="flash">🃏 Flashcards</button><button class="b pri" data-mode="mcq">✅ Trắc nghiệm</button>
      <button class="b pri" data-mode="type">⌨️ Gõ từ</button><button class="b pri" data-mode="match">🧩 Ghép cặp</button></div>
    <div class="card"><div class="row"><input id="nNl" placeholder="Tiếng Hà Lan (de fiets)"><input id="nEn" placeholder="Tiếng Anh (bicycle)"><input id="nEx" placeholder="Ví dụ (tuỳ chọn)" style="flex:1"><button class="b" id="nAdd">＋ Thêm</button><button class="b" id="nTr" title="Nhập từ Hà Lan, AI dịch">✨ AI dịch</button></div></div>
    <table><thead><tr><th></th><th>Nederlands</th><th>English</th><th>Ví dụ</th><th>Tiến độ</th><th></th></tr></thead><tbody id="rows"></tbody></table>`;
  $("#back").onclick = () => go("vocab");
  $("#ren").onclick = async () => { const n = prompt("Tên mới:", d.name); if (n) { await api("/api/decks/" + id, { method: "PATCH", json: { name: n } }); deckView(id); } };
  $("#rst").onclick = async () => { if (confirm("Đặt lại tiến độ về 0?")) { await api(`/api/decks/${id}/reset`, { method: "POST" }); deckView(id); } };
  $("#del").onclick = async () => { if (confirm("Xoá bộ thẻ này?")) { await api("/api/decks/" + id, { method: "DELETE" }); go("vocab"); } };
  $("#exs").onclick = async () => {
    const missing = d.cards.filter(c => !(c.example || "").trim()).length;
    if (!d.cards.length) return toast("Bộ thẻ trống");
    let overwrite = false;
    if (!missing) { if (!confirm("Thẻ nào cũng đã có ví dụ. Viết lại TẤT CẢ câu ví dụ cho dễ và thông dụng hơn?")) return; overwrite = true; }
    else if (missing < d.cards.length) overwrite = confirm(`${missing} thẻ chưa có ví dụ.
OK = viết lại tất cả ${d.cards.length} thẻ · Cancel = chỉ điền ${missing} thẻ còn trống`);
    const lv = (d.name.match(/\b(A1|A2|B1|B2)\b/) || [])[1] || "A2";
    const btn = $("#exs"); btn.disabled = true; btn.textContent = "Đang viết…";
    try { const { job } = await api(`/api/decks/${id}/examples`, { json: { overwrite, level: lv } }); const r = await runJob(job, p => btn.textContent = p); toast(`Đã viết ${r.updated} câu ví dụ`); deckView(id); }
    catch (e) { toast(e.message); btn.disabled = false; btn.textContent = "✨ Tạo câu ví dụ"; }
  };
  $("#csv").onclick = () => { const t = d.cards.map(c => [c.nl, c.en, c.example].map(v => '"' + (v || "").replace(/"/g, '""') + '"').join(",")).join("\n"); const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob(["﻿" + t], { type: "text/csv" })); a.download = d.name + ".csv"; a.click(); };
  $("#nAdd").onclick = async () => { const nl = $("#nNl").value, en = $("#nEn").value; if (!nl.trim() || !en.trim()) return toast("Cần nhập cả hai ô"); await api(`/api/decks/${id}/cards`, { json: { nl, en, example: $("#nEx").value } }); deckView(id); };
  $("#nTr").onclick = async () => { const nl = $("#nNl").value.trim(); if (!nl) return toast("Nhập từ Hà Lan trước"); $("#nTr").disabled = true; try { const r = await api("/api/translate", { json: { words: [nl] } }); const it = r.items[0]; $("#nNl").value = it.nl; $("#nEn").value = it.en; $("#nEx").value = it.example || ""; } catch (e) { toast(e.message); } $("#nTr").disabled = false; };
  const tb = $("#rows");
  tb.innerHTML = d.cards.map(c => `<tr data-id="${c.id}"><td>${spk(c.nl)}</td><td>${esc(c.nl)}</td><td>${esc(c.en)}</td><td>${esc(c.example)}${c.example ? " " + spk(c.example) : ""}</td><td class="pg">${dots(c.box)}</td><td class="act"><button class="b ed">✎</button> <button class="b danger dl">✕</button></td></tr>`).join("");
  tb.onclick = async e => {
    const tr = e.target.closest("tr"); if (!tr) return; const c = d.cards.find(x => x.id === +tr.dataset.id);
    const dot = e.target.closest("[data-box]");
    if (dot) {  // click dot n = set progress n; clicking the current level again lowers it by one
      const n = +dot.dataset.box, nb = n === c.box ? n - 1 : n, up = nb > c.box;
      c.box = nb; tr.querySelector(".pg").innerHTML = dots(nb); $("#knownN").textContent = d.cards.filter(x => x.box >= 2).length;
      if (up) Rat.reward();
      api(`/api/cards/${c.id}/box`, { json: { box: nb } }).catch(er => toast(er.message));
      return;
    }
    if (e.target.closest(".dl")) { await api("/api/cards/" + c.id, { method: "DELETE" }); tr.remove(); }
    if (e.target.closest(".ed")) {
      tr.innerHTML = `<td></td><td><input value="${esc(c.nl)}"></td><td><input value="${esc(c.en)}"></td><td><input value="${esc(c.example)}"></td><td></td><td class="act"><button class="b pri sv">✓</button></td>`;
      tr.querySelector(".sv").onclick = async () => { const v = $$("input", tr).map(i => i.value); await api("/api/cards/" + c.id, { method: "PUT", json: { nl: v[0], en: v[1], example: v[2] } }); deckView(id); };
    }
  };
  $$("[data-mode]").forEach(b => b.onclick = () => { if (!d.cards.length) return toast("Bộ thẻ trống"); study(b.dataset.mode, d); });
}

/* ---------- study modes ---------- */
function study(mode, deck) {
  Rat.wake();
  const mk = { flash: flashMode, mcq: mcqMode, type: typeMode, match: matchMode }[mode];
  mk(deck);
}
/* 5 progress dots; DOM order 5..1 + row-reverse so CSS can highlight "this dot and all before it" on hover */
const dots = b => `<span class="dots" title="Bấm để chọn tiến độ (bấm lại chấm cuối để giảm)">${[5, 4, 3, 2, 1].map(n => `<button type="button" data-box="${n}" class="${n <= b ? "on" : ""}" aria-label="Tiến độ ${n}/5"></button>`).join("")}</span>`;
const saveProg = (c, id) => api(`/api/cards/${id}/progress`, { json: { known: c } }).catch(() => { });
const prog = (c, id) => (c ? Rat.reward() : Rat.beg(), api(`/api/cards/${id}/progress`, { json: { known: c } }).catch(() => { }));

function flashMode(deck) {
  let front = "nl", auto = true, onlyNew = false, list = [], i = 0, flipped = false, seen = false, known = 0;
  const start = () => { list = shuffle(onlyNew ? deck.cards.filter(c => c.box < 2) : deck.cards); if (!list.length) { toast("Tất cả thẻ đã thuộc! Tắt 'chỉ thẻ chưa thuộc'."); list = shuffle(deck.cards); onlyNew = false; } i = 0; known = 0; draw(); };
  const draw = () => {
    if (i >= list.length) { Rat.done(); openModal(`<h2>Hoàn thành 🎉</h2><p class="big">${known}/${list.length} thẻ đã thuộc</p><div class="row"><button class="b pri" id="again">Học lại</button><button class="b" id="cl">Đóng</button></div>`); $("#again").onclick = start; $("#cl").onclick = () => { closeModal(); deckView(deck.id); }; document.onkeydown = null; return; }
    const c = list[i], F = front === "nl" ? c.nl : c.en, B = front === "nl" ? c.en : c.nl;
    openModal(`<div class="row sp"><b>Flashcards · ${i + 1}/${list.length}</b><div class="row"><label><input type="checkbox" id="oA" ${auto ? "checked" : ""}> tự đọc</label><label><input type="checkbox" id="oN" ${onlyNew ? "checked" : ""}> chỉ thẻ chưa thuộc</label><select id="oF"><option value="nl" ${front === "nl" ? "selected" : ""}>Mặt trước: NL</option><option value="en" ${front === "en" ? "selected" : ""}>Mặt trước: EN</option></select></div></div>
      <div class="fc-wrap"><div class="fc ${flipped ? "flip" : ""}" id="fc"><div class="front">${esc(F)}${front === "nl" ? spk(c.nl) : ""}</div><div class="back">${esc(B)}${front === "en" ? spk(c.nl) : ""}${c.example ? `<small>${esc(c.example)} ${spk(c.example)}</small>` : ""}</div></div></div>
      <div class="row" style="justify-content:center"><button class="b danger" id="no">✗ Chưa thuộc (1)</button><button class="b" id="fl">Lật (Space)</button><button class="b pri" id="yes">✓ Đã thuộc (2)</button></div><p class="kbd" style="text-align:center">← → để chuyển thẻ</p>`);
    const fc = $("#fc"); fc.onclick = () => { fc.classList.toggle("flip"); flipped = fc.classList.contains("flip"); if (flipped) seen = true; };
    $("#fl").onclick = () => fc.click();
    const nxt = k => {
      // 🧀 flipped the card (or knew it) and moved on = one cheese for the rat; skipping without flipping = it begs
      if (seen || k === true) Rat.reward(); else if (k === false) Rat.beg();
      if (k !== null) { saveProg(k, c.id); if (k) known++; c.box = k ? Math.min(5, c.box + 1) : 0; }
      flipped = false; seen = false; i++; draw();
    };
    $("#no").onclick = () => nxt(false); $("#yes").onclick = () => nxt(true);
    $("#oA").onchange = e => auto = e.target.checked; $("#oN").onchange = e => { onlyNew = e.target.checked; start(); }; $("#oF").onchange = e => { front = e.target.value; flipped = false; draw(); };
    document.onkeydown = e => { if (e.target.tagName === "INPUT" || e.target.tagName === "SELECT") return; if (e.code === "Space") { e.preventDefault(); fc.click(); } else if (e.key === "1") nxt(false); else if (e.key === "2") nxt(true); else if (e.key === "ArrowRight") nxt(null); else if (e.key === "ArrowLeft" && i > 0) { i--; flipped = false; seen = false; draw(); } };
    if (auto && front === "nl") say(c.nl);
  };
  start();
}

function mcqMode(deck) {
  const list = shuffle(deck.cards); let i = 0, score = 0;
  const draw = () => {
    if (i >= list.length) { Rat.done(); openModal(`<h2>Kết quả</h2><p class="big">${score}/${list.length} đúng (${Math.round(score / list.length * 100)}%)</p><div class="row"><button class="b pri" id="again">Làm lại</button><button class="b" id="cl">Đóng</button></div>`); $("#again").onclick = () => mcqMode(deck); $("#cl").onclick = () => { closeModal(); deckView(deck.id); }; return; }
    const c = list[i], dir = Math.random() < .5 ? "nl-en" : "en-nl", ask = dir === "nl-en" ? c.nl : c.en, ans = dir === "nl-en" ? c.en : c.nl;
    const pool = [...new Set(deck.cards.filter(x => x.id !== c.id).map(x => dir === "nl-en" ? x.en : x.nl))].filter(t => t !== ans);
    const opts = shuffle([ans, ...shuffle(pool).slice(0, 3)]);
    openModal(`<b>Trắc nghiệm · ${i + 1}/${list.length}</b><div class="big">${esc(ask)} ${dir === "nl-en" ? spk(c.nl) : ""}</div><div class="opts">${opts.map(o => `<button data-o="${esc(o)}">${esc(o)}</button>`).join("")}</div><div id="fb"></div>`);
    if (dir === "nl-en") say(c.nl);
    $$(".opts button").forEach(b => b.onclick = () => {
      const ok = b.dataset.o === ans; $$(".opts button").forEach(x => { x.disabled = true; if (x.dataset.o === ans) x.classList.add("ok"); }); if (!ok) b.classList.add("no"); if (ok) score++; prog(ok, c.id);
      $("#fb").innerHTML = `<button class="b pri" id="nx">Tiếp →</button>`; $("#nx").onclick = () => { i++; draw(); }; $("#nx").focus();
    });
  };
  draw();
}

function typeMode(deck) {
  const list = shuffle(deck.cards); let i = 0, score = 0;
  const draw = () => {
    if (i >= list.length) { Rat.done(); openModal(`<h2>Kết quả</h2><p class="big">${score}/${list.length} đúng</p><div class="row"><button class="b pri" id="again">Làm lại</button><button class="b" id="cl">Đóng</button></div>`); $("#again").onclick = () => typeMode(deck); $("#cl").onclick = () => { closeModal(); deckView(deck.id); }; return; }
    const c = list[i];
    openModal(`<b>Gõ từ · ${i + 1}/${list.length}</b><p class="sub">Gõ từ/cụm tiếng Hà Lan có nghĩa:</p><div class="big">${esc(c.en)}</div><div class="row"><input id="ans" autocomplete="off" style="flex:1" placeholder="Nederlands…"><button class="b pri" id="ok">Kiểm tra</button></div><div id="fb"></div>`);
    $("#ans").focus();
    const check = () => {
      if ($("#ok").dataset.done) { i++; draw(); return; }
      const v = $("#ans").value, ok = norm(v) === norm(c.nl) || norm(stripArt(v)) === norm(stripArt(c.nl)); if (ok) score++; prog(ok, c.id);
      $("#fb").innerHTML = ok ? `<div class="prog" style="border-color:var(--ok)">✓ Đúng! <b>${esc(c.nl)}</b> ${spk(c.nl)}</div>` : `<div class="err">✗ Đáp án: <b>${esc(c.nl)}</b> ${spk(c.nl)}<br>${esc(c.example)}</div>`;
      $("#ok").textContent = "Tiếp →"; $("#ok").dataset.done = 1; say(c.nl);
    };
    $("#ok").onclick = check; $("#ans").onkeydown = e => { if (e.key === "Enter") check(); };
  };
  draw();
}

function matchMode(deck) {
  const all = shuffle(deck.cards); let round = 0, t0 = 0, total = 0;
  const draw = () => {
    const set = all.slice(round * 6, round * 6 + 6);
    if (!set.length) { Rat.done(); openModal(`<h2>Xong! 🎉</h2><p class="big">Tổng thời gian ${total.toFixed(1)}s</p><button class="b pri" id="again">Chơi lại</button>`); $("#again").onclick = () => matchMode(deck); return; }
    const tiles = shuffle([...set.map(c => ({ id: c.id, t: c.nl, s: "nl" })), ...set.map(c => ({ id: c.id, t: c.en, s: "en" }))]);
    openModal(`<div class="row sp"><b>Ghép cặp · vòng ${round + 1}/${Math.ceil(all.length / 6)}</b><b id="tm">0.0s</b></div><div class="match" style="margin-top:12px">${tiles.map((t, k) => `<button data-k="${k}">${esc(t.t)}</button>`).join("")}</div>`);
    t0 = performance.now(); let sel = null, left = set.length;
    const timer = setInterval(() => { const el = $("#tm"); if (!el) return clearInterval(timer); el.textContent = ((performance.now() - t0) / 1000).toFixed(1) + "s"; }, 100);
    $$(".match button").forEach(b => b.onclick = () => {
      const t = tiles[+b.dataset.k]; if (t.s === "nl") say(t.t);
      if (!sel) { sel = b; b.classList.add("sel"); return; }
      if (sel === b) { b.classList.remove("sel"); sel = null; return; }
      const a = tiles[+sel.dataset.k];
      if (a.id === t.id && a.s !== t.s) { sel.classList.add("done"); b.classList.add("done"); prog(true, a.id); if (--left === 0) { clearInterval(timer); total += (performance.now() - t0) / 1000; round++; setTimeout(draw, 400); } }
      else { const s2 = sel; b.classList.add("wrong"); s2.classList.add("wrong"); setTimeout(() => { b.classList.remove("wrong"); s2.classList.remove("wrong"); }, 400); sel.classList.remove("sel"); }
      sel = null;
    });
  };
  draw();
}

/* =====================================================================
   2. LIBRARY (level / topic)
   ===================================================================== */
async function libraryView() {
  const lib = await api("/api/library"); let lvl = Object.keys(lib)[0], open = null;
  const draw = () => {
    const topics = lib[lvl];
    view.innerHTML = `<h1>Thư viện từ vựng</h1><p class="sub">Từ vựng theo level (CEFR) và chủ đề. Thêm cả chủ đề vào bộ thẻ để học bằng flashcard/quiz.</p>
      <div class="tabs">${Object.keys(lib).map(l => `<button class="chip ${l === lvl ? "on" : ""}" data-l="${l}">${l} (${Object.values(lib[l]).reduce((a, b) => a + b.length, 0)} từ)</button>`).join("")}</div>
      <div class="grid">${Object.entries(topics).map(([t, w]) => `<div class="card"><b>${esc(t)}</b> <span class="kbd">${w.length} từ</span><div class="kbd" style="margin:6px 0">${esc(w.slice(0, 4).map(x => x.nl).join(", "))}…</div><div class="row"><button class="b" data-view="${esc(t)}">Xem</button><button class="b pri" data-add="${esc(t)}">＋ Thêm vào bộ thẻ</button></div></div>`).join("")}</div>
      <div id="topicBox"></div>
      <h2>✨ AI tạo thêm từ theo level + chủ đề</h2><div class="card"><div class="row"><select id="gLvl">${Object.keys(lib).map(l => `<option ${l === lvl ? "selected" : ""}>${l}</option>`).join("")}</select><input id="gTopic" placeholder="chủ đề, vd. bij de bank / IT & software" style="flex:1"><input id="gN" type="number" value="20" min="5" max="40" style="width:80px"><button class="b pri" id="gGo">Tạo bộ thẻ</button></div><div id="gOut"></div></div>`;
    $$("[data-l]").forEach(b => b.onclick = () => { lvl = b.dataset.l; draw(); });
    $$("[data-add]").forEach(b => b.onclick = async () => { const r = await api("/api/library/add", { json: { level: lvl, topic: b.dataset.add } }); toast(`Đã thêm ${r.added} từ`); deckView(r.deck_id); });
    $$("[data-view]").forEach(b => b.onclick = () => { const t = b.dataset.view; $("#topicBox").innerHTML = `<div class="card"><div class="row sp"><h3 style="margin:0">${esc(lvl)} · ${esc(t)}</h3><button class="b" id="rdAll">🔊 Đọc tất cả</button></div><table><tbody>${topics[t].map(w => `<tr><td>${spk(w.nl)}</td><td><b>${esc(w.nl)}</b></td><td>${esc(w.en)}</td><td>${w.example ? esc(w.example) + " " + spk(w.example) : ""}</td></tr>`).join("")}</tbody></table></div>`; $("#rdAll").onclick = async () => { for (const w of topics[t]) { await say(w.nl); await sleep(400); } }; $("#topicBox").scrollIntoView({ behavior: "smooth" }); });
    $("#gGo").onclick = async () => { const topic = $("#gTopic").value.trim(); if (!topic) return toast("Nhập chủ đề"); $("#gGo").disabled = true; $("#gOut").innerHTML = '<div class="prog">AI đang tạo… làm ơn chờ nha 🎡</div>'; Rat.busy(); try { const r = await api("/api/library/generate", { json: { level: $("#gLvl").value, topic, n: +$("#gN").value } }); Rat.finish(true); deckView(r.deck_id); } catch (e) { Rat.finish(false); $("#gOut").innerHTML = `<div class="err">${esc(e.message)}</div>`; $("#gGo").disabled = false; } };
  };
  draw();
}

/* =====================================================================
   3. GRAMMAR NOTES
   ===================================================================== */
async function grammarView() {
  const [docs, notes] = await Promise.all([api("/api/docs"), api("/api/notes")]);
  view.innerHTML = `<h1>Note ngữ pháp</h1><p class="sub">Dán link YouTube → note ngữ pháp đầy đủ; chọn sách/giáo trình → note theo từng chương.</p>
    <div class="card"><h3>🎬 Từ video YouTube</h3><div class="row"><input id="yUrl" type="url" placeholder="https://www.youtube.com/watch?v=…" style="flex:1"><select id="yLang"><option value="vi">Giải thích: Tiếng Việt</option><option value="en">Giải thích: English</option></select><button class="b pri" id="yGo">Tạo note</button></div>
      <details><summary>YouTube không lấy được phụ đề? Dán transcript vào đây</summary><textarea id="yTx" placeholder="Dán toàn bộ transcript của video (YouTube → … → Hiện bản ghi âm)"></textarea></details><div id="yOut"></div></div>
    <div class="card"><h3>📖 Từ sách / giáo trình / slide</h3><div class="row"><select id="bDoc" style="min-width:220px"><option value="">— chọn tài liệu đã upload —</option>${docs.map(d => `<option value="${d.id}">${esc(d.name)}</option>`).join("")}</select><span class="kbd">hoặc</span><input id="bFile" type="file" accept=".pdf,.pptx,.docx,.txt,.md,.png,.jpg,.jpeg,.webp"></div>
      <div class="row" style="margin-top:10px"><input id="bFocus" placeholder="Tập trung vào (tuỳ chọn): vd. werkwoorden, woordvolgorde" style="flex:1"><select id="bLang"><option value="vi">Tiếng Việt</option><option value="en">English</option></select><button class="b pri" id="bGo">Chia chương &amp; tạo note</button></div>
      <div class="kbd" style="margin-top:8px">⏱ Mỗi chương mất khoảng 10–30 giây (sách 20 chương ≈ 5–10 phút), tối đa 40 chương/lần. Nên upload <b>1–5 chương</b> mỗi lần cho nhanh. Trong lúc chờ, Chích Bông sẽ chạy bánh xe 🎡 – đừng đóng tab nha!</div><div id="bOut"></div></div>
    <h2>Ghi chú của bạn</h2><div id="noteList">${notes.map(n => `<div class="card row sp"><div><b>${esc(n.title)}</b><div class="kbd">${esc(n.source)} · ${new Date(n.created * 1000).toLocaleString()}</div></div><div class="row"><button class="b" data-open="${n.id}">Mở</button><button class="b" data-vocab="${n.id}" title="Đưa từ vựng trong note vào bộ thẻ">📇 Thêm vào từ vựng</button><a class="b" href="/api/notes/${n.id}/download?fmt=docx">⬇ .docx</a><a class="b" href="/api/notes/${n.id}/download">⬇ .md</a><button class="b danger" data-del="${n.id}">✕</button></div></div>`).join("") || '<p class="sub">Chưa có note.</p>'}</div>`;
  const run = async (btn, out, starter) => { btn.disabled = true; Rat.busy(); out.innerHTML = '<div class="prog">Đang bắt đầu… Làm ơn chờ nha, chích chòe! 🎡</div>'; try { const { job } = await starter(); const r = await runJob(job, p => out.innerHTML = `<div class="prog">${esc(p)}</div>`); openNote(r.note_id); grammarView(); } catch (e) { Rat.finish(false); out.innerHTML = `<div class="err">${esc(e.message)}</div>`; btn.disabled = false; } };
  $("#yGo").onclick = () => { const url = $("#yUrl").value.trim(), tx = $("#yTx").value.trim(); if (!url && !tx) return toast("Nhập link hoặc transcript"); run($("#yGo"), $("#yOut"), () => api("/api/grammar/youtube", { json: { url, transcript: tx, lang: $("#yLang").value } })); };
  $("#bGo").onclick = () => run($("#bGo"), $("#bOut"), async () => {
    let id = $("#bDoc").value; const f = $("#bFile").files[0];
    if (f) id = (await uploadDoc(f, p => $("#bOut").innerHTML = `<div class="prog">${esc(p)}</div>`)).id;
    if (!id) throw new Error("Chọn tài liệu hoặc upload file");
    return api("/api/grammar/book", { json: { doc_id: id, lang: $("#bLang").value, focus: $("#bFocus").value } });
  });
  $$("[data-open]").forEach(b => b.onclick = () => openNote(+b.dataset.open));
  $$("[data-vocab]").forEach(b => b.onclick = () => openNote(+b.dataset.vocab, true));
  $$("[data-del]").forEach(b => b.onclick = async () => { if (confirm("Xoá note?")) { await api("/api/notes/" + b.dataset.del, { method: "DELETE" }); grammarView(); } });
}
async function openNote(id, toVocab = false) {
  const n = await api("/api/notes/" + id);
  openModal(`<div class="row noprint" style="margin-bottom:10px"><button class="b pri" id="nvBtn">📇 Thêm từ vựng vào bộ thẻ</button><a class="b" href="/api/notes/${id}/download?fmt=docx">⬇ .docx</a><a class="b" href="/api/notes/${id}/download">⬇ .md</a><button class="b" onclick="window.print()">🖨 In / lưu PDF</button></div><div id="nvBox" class="noprint"></div><div class="md">${md(n.md)}</div>`);
  $("#nvBtn").onclick = () => noteVocabPanel(id, n.title);
  if (toVocab) noteVocabPanel(id, n.title);
}
/* Pick a deck (new or existing) and let the AI pull the note's vocabulary into flashcards. */
async function noteVocabPanel(id, title) {
  const box = $("#nvBox");
  if (box.innerHTML) { box.innerHTML = ""; return; }
  const decks = await api("/api/decks");
  box.innerHTML = `<div class="card"><b>📇 Đưa từ vựng trong note này vào bộ thẻ</b><p class="kbd" style="margin:4px 0 10px">AI đọc note, lấy từ/cụm từ nên học (kèm de/het, nghĩa tiếng Anh, câu ví dụ). Từ đã có trong bộ thẻ sẽ được bỏ qua.</p>
    <div class="row"><select id="nvDeck" style="min-width:240px"><option value="0">＋ Bộ thẻ mới: ${esc(title.slice(0, 50))}</option>${decks.map(d => `<option value="${d.id}">${esc(d.name)} (${d.n} thẻ)</option>`).join("")}</select><button class="b pri" id="nvGo">Thêm vào</button></div><div id="nvOut"></div></div>`;
  $("#nvGo").onclick = async () => {
    const btn = $("#nvGo"), out = $("#nvOut");
    btn.disabled = true;
    try {
      const { job } = await api(`/api/notes/${id}/vocab`, { json: { deck_id: +$("#nvDeck").value } });
      const r = await runJob(job, p => out.innerHTML = `<div class="prog">${esc(p)}</div>`);
      for (let k = 0; k < Math.min(r.added, 5); k++) setTimeout(() => Rat.reward(), k * 450);
      out.innerHTML = `<div class="prog" style="border-color:var(--ok)">✓ Đã thêm <b>${r.added}</b> từ${r.skipped ? ` (bỏ qua ${r.skipped} từ đã có)` : ""}. <button class="b pri" id="nvOpen">Mở bộ thẻ →</button></div>`;
      $("#nvOpen").onclick = () => { closeModal(); go("vocab"); deckView(r.deck_id); };
    } catch (e) { out.innerHTML = `<div class="err">${esc(e.message)}</div>`; }
    btn.disabled = false;
  };
}

/* =====================================================================
   4. SPEAKING ROOM
   ===================================================================== */
const PRESETS = {
  "Trò chuyện hằng ngày": "Hãy trò chuyện tự nhiên với mình về cuộc sống hằng ngày, sở thích và học tập. Hỏi từng câu một.",
  "Kể chuyện quá khứ": "Hãy hỏi mình về những việc mình đã làm cuối tuần trước / kỳ nghỉ vừa rồi để mình luyện thì quá khứ (voltooid verleden tijd, onvoltooid verleden tijd). Hỏi sâu thêm chi tiết.",
  "Mô tả tranh": "Hãy đóng vai giám khảo: đưa ra tình huống mô tả tranh. Bảo mình mô tả bức tranh (người, hành động, địa điểm, cảm xúc) rồi hỏi thêm câu liên quan.",
  "Phỏng vấn xin việc": "Hãy đóng vai nhà tuyển dụng ở một công ty IT/data ở Hà Lan, phỏng vấn mình xin thực tập (stage). Hỏi về kinh nghiệm, kỹ năng, động lực.",
  "Giám khảo thi nói": "Hãy đóng vai examiner của kỳ thi nói tiếng Hà Lan: nêu đề, cho mình thời gian trả lời, hỏi thêm và đóng vai trang trọng, ngắn gọn.",
  "Đời sống (siêu thị, bác sĩ…)": "Hãy đóng vai nhân viên và để mình đóng khách hàng: tình huống ở bác sĩ / siêu thị / ngân hàng / thuê nhà. Bắt đầu bằng lời chào của nhân viên."
};
async function speakView() {
  const docs = await api("/api/docs"); let hist = [], imgDesc = "", busy = false, auto = true, started = false;
  view.innerHTML = `<h1>Phòng luyện nói AI</h1><p class="sub">Nhập yêu cầu → AI trò chuyện / đóng vai giám khảo. Khi xong, nhận feedback, sửa lỗi và bài tập nói lại.</p>
  <div class="two"><div>
    <div class="card"><label class="f">Trình độ<select id="spLvl"><option>A1</option><option selected>A2</option><option>B1</option><option>B2</option></select></label>
      <label class="f" style="margin-top:10px">Prompt của bạn<textarea id="spPrompt" placeholder="vd. Hãy phỏng vấn mình về chuyến đi gần nhất…"></textarea></label>
      <div class="tabs" style="margin-top:8px">${Object.keys(PRESETS).map(k => `<button class="chip" data-p="${esc(k)}">${esc(k)}</button>`).join("")}</div>
      <label class="f" style="margin-top:10px">Ảnh để mô tả (tuỳ chọn)<input type="file" id="spImg" accept="image/*"></label><div id="imgSt" class="kbd"></div>
      ${docs.length ? `<details style="margin-top:8px"><summary>Bám theo tài liệu giảng viên</summary>${docs.map(d => `<label style="display:block"><input type="checkbox" class="spDoc" value="${d.id}"> ${esc(d.name)}</label>`).join("")}</details>` : '<div class="kbd" style="margin-top:8px">Upload tài liệu ở tab “Tài liệu &amp; đề thi” để AI bám sát đề.</div>'}
      <div class="row" style="margin-top:12px"><button class="b pri" id="spStart">▶ Bắt đầu</button><button class="b" id="spEnd" disabled>■ Kết thúc &amp; feedback</button></div></div></div>
    <div><div class="card"><div class="chat" id="chat"><div class="kbd">Chọn preset hoặc viết prompt rồi bấm “Bắt đầu”.</div></div>
      <div class="row" style="margin-top:10px"><textarea id="spIn" rows="2" style="flex:1;min-height:56px" placeholder="Trả lời bằng tiếng Hà Lan…  (Enter = gửi)" disabled></textarea><div class="row" style="flex-direction:column"><button class="b mic" id="spMic" disabled title="Nói (Chrome/Edge)">🎤</button><button class="b pri" id="spSend" disabled>Gửi</button></div></div>
      <label class="kbd"><input type="checkbox" id="spAuto" checked> tự đọc to câu trả lời của AI</label></div>
      <div id="fbBox"></div></div></div>`;
  $$("[data-p]").forEach(b => b.onclick = () => { $("#spPrompt").value = PRESETS[b.dataset.p]; });
  $("#spAuto").onchange = e => auto = e.target.checked;
  $("#spImg").onchange = async e => {
    const f = e.target.files[0]; if (!f) return; $("#imgSt").textContent = "Đang phân tích ảnh…";
    try { const url = await new Promise((res, rej) => { const r = new FileReader(); r.onload = () => { const im = new Image(); im.onload = () => { const s = Math.min(1, 1024 / Math.max(im.width, im.height)), c = document.createElement("canvas"); c.width = im.width * s; c.height = im.height * s; c.getContext("2d").drawImage(im, 0, 0, c.width, c.height); res(c.toDataURL("image/jpeg", .8)); }; im.onerror = rej; im.src = r.result; }; r.onerror = rej; r.readAsDataURL(f); });
      imgDesc = (await api("/api/speak/describe_image", { json: { image: url } })).description; $("#imgSt").innerHTML = `<img src="${url}" style="max-width:100%;border-radius:10px;margin-top:6px">`; if (!$("#spPrompt").value) $("#spPrompt").value = PRESETS["Mô tả tranh"];
    } catch (er) { imgDesc = ""; $("#imgSt").innerHTML = `<span style="color:var(--bad)">${esc(er.message)}</span>`; }
  };
  const chat = $("#chat");
  const add = (role, text) => { hist.push({ role: role === "ai" ? "assistant" : "user", content: text }); const d = document.createElement("div"); d.className = "msg " + role; d.innerHTML = esc(text) + (role === "ai" ? " " + spk(text) : ""); chat.appendChild(d); chat.scrollTop = chat.scrollHeight; };
  const ctl = on => { $("#spIn").disabled = $("#spSend").disabled = $("#spMic").disabled = !on; };
  const turn = async () => {
    busy = true; ctl(false); const typing = document.createElement("div"); typing.className = "msg ai"; typing.textContent = "…"; chat.appendChild(typing); chat.scrollTop = chat.scrollHeight;
    try { const r = await api("/api/speak/chat", { json: { scenario: $("#spPrompt").value, level: $("#spLvl").value, messages: hist, doc_ids: $$(".spDoc:checked").map(c => +c.value), image_desc: imgDesc } }); typing.remove(); add("ai", r.reply); if (auto) say(r.reply, .95); }
    catch (e) { typing.remove(); chat.insertAdjacentHTML("beforeend", `<div class="err">${esc(e.message)}</div>`); }
    busy = false; ctl(true); $("#spIn").focus();
  };
  $("#spStart").onclick = async () => { Rat.wake(); chat.innerHTML = ""; hist = []; started = true; $("#spEnd").disabled = false; $("#fbBox").innerHTML = ""; await turn(); };
  const send = () => { const v = $("#spIn").value.trim(); if (!v || busy) return; $("#spIn").value = ""; add("me", v); turn(); };
  $("#spSend").onclick = send; $("#spIn").onkeydown = e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } };
  let rec = null;
  $("#spMic").onclick = () => {
    if (rec) { rec.stop(); return; } stopSpeech();
    rec = makeRecognizer((t, fin) => { $("#spIn").value = t; }, () => { rec = null; $("#spMic").classList.remove("rec"); });
    if (rec) { $("#spMic").classList.add("rec"); rec.start(); }
  };
  $("#spEnd").onclick = async () => {
    if (!hist.some(m => m.role === "user")) return toast("Hãy trả lời ít nhất một câu.");
    $("#spEnd").disabled = true; ctl(false); const fb = $("#fbBox"); fb.innerHTML = '<div class="prog">Giám khảo đang chấm bài…</div>';
    try { const r = await api("/api/speak/feedback", { json: { messages: hist, level: $("#spLvl").value, scenario: $("#spPrompt").value } });
      fb.innerHTML = `<div class="card md">${md(r.markdown)}</div>${r.drills.length ? `<div class="card"><h3>🔁 Tập nói lại</h3><p class="sub">Bấm 🔊 nghe mẫu, bấm 🎤 nói lại – app so khớp với câu chuẩn.</p>${r.drills.map((d, i) => `<div class="row" style="margin-bottom:10px" data-i="${i}">${spk(d.nl)}<div style="flex:1"><b>${esc(d.nl)}</b><div class="kbd">${esc(d.tip || "")}</div></div><span class="pct" id="pc${i}"></span><button class="b mic" data-m="${i}">🎤</button></div>`).join("")}</div>` : ""}`;
      $$("[data-m]").forEach(b => b.onclick = () => {
        const i = +b.dataset.m, target = r.drills[i].nl; stopSpeech();
        const rc = makeRecognizer((t, fin) => { if (!fin) return; const T = norm(target).split(" "), S = new Set(norm(t).split(" ")), hit = T.filter(w => S.has(w)).length, p = Math.round(hit / T.length * 100); const el = $("#pc" + i); el.textContent = p + "%"; el.className = "pct " + (p >= 80 ? "good" : "low"); p >= 80 ? Rat.reward() : Rat.beg(); el.title = "Bạn nói: " + t; }, () => b.classList.remove("rec"));
        if (rc) { b.classList.add("rec"); rc.start(); }
      });
      fb.scrollIntoView({ behavior: "smooth" }); Rat.done();
    } catch (e) { fb.innerHTML = `<div class="err">${esc(e.message)}</div>`; $("#spEnd").disabled = false; }
  };
}

/* =====================================================================
   5. DOCS + EXAMS
   ===================================================================== */
async function docsView() {
  const docs = await api("/api/docs");
  view.innerHTML = `<h1>Tài liệu &amp; đề thi</h1><p class="sub">Upload sách, PDF, PowerPoint, Word của giảng viên. Mọi tính năng AI (note, luyện nói, đề kiểm tra) có thể bám theo các tài liệu này.</p>
    <div class="drop" id="drop">Kéo thả file vào đây hoặc bấm để chọn<br><span class="kbd">PDF · PPTX · DOCX · TXT · MD · CSV · ảnh (PNG/JPG). PDF scan / PDF dạng ảnh được AI đọc chữ tự động (~20 giây/trang với key miễn phí, tối đa 40 trang).</span><input type="file" id="fIn" multiple hidden accept=".pdf,.pptx,.docx,.txt,.md,.csv,.png,.jpg,.jpeg,.webp"></div><div id="upSt"></div>
    <h2>Tài liệu của bạn</h2>${docs.length ? `<table><thead><tr><th></th><th>Tên</th><th>Loại</th><th>Ký tự</th><th></th></tr></thead><tbody>${docs.map(d => `<tr><td><input type="checkbox" class="ex" value="${d.id}"></td><td>${esc(d.name)}</td><td>${esc(d.kind)}</td><td>${d.chars.toLocaleString()}</td><td class="act"><button class="b" data-pv="${d.id}">Xem</button> <button class="b danger" data-rm="${d.id}">✕</button></td></tr>`).join("")}</tbody></table>
    <h2>🧪 Tạo đề kiểm tra từ tài liệu đã tick</h2><div class="card"><div class="row"><label class="f">Số câu<input id="exN" type="number" value="10" min="3" max="25" style="width:90px"></label><label class="f">Dạng<select id="exK"><option value="mixed">Trộn</option><option value="mcq">Trắc nghiệm</option><option value="fill">Điền từ</option></select></label><label class="f" style="flex:1">Tập trung vào (tuỳ chọn)<input id="exF" placeholder="vd. hoofdstuk 4, onregelmatige werkwoorden"></label><button class="b pri" id="exGo" style="align-self:flex-end">Tạo đề</button></div><div id="exOut"></div></div>` : '<p class="sub">Chưa có tài liệu.</p>'}`;
  const drop = $("#drop"), fin = $("#fIn");
  drop.onclick = () => fin.click();
  drop.ondragover = e => { e.preventDefault(); drop.classList.add("over"); }; drop.ondragleave = () => drop.classList.remove("over");
  drop.ondrop = e => { e.preventDefault(); drop.classList.remove("over"); upload([...e.dataTransfer.files]); }; fin.onchange = () => upload([...fin.files]);
  async function upload(files) {
    const st = $("#upSt"); st.innerHTML = ""; for (const f of files) { const row = document.createElement("div"); row.className = "prog"; st.appendChild(row); try { await uploadDoc(f, p => row.textContent = p); row.textContent = "✓ " + f.name; } catch (e) { row.className = "err"; row.textContent = f.name + ": " + e.message; } }
    if (st.querySelector(".err")) return;  // keep the error visible; the list refreshes on the next visit
    docsView();
  }
  $$("[data-rm]").forEach(b => b.onclick = async () => { if (confirm("Xoá tài liệu?")) { await api("/api/docs/" + b.dataset.rm, { method: "DELETE" }); docsView(); } });
  $$("[data-pv]").forEach(b => b.onclick = async () => { const d = await api("/api/docs/" + b.dataset.pv); openModal(`<h3>${esc(d.name)}</h3><pre style="white-space:pre-wrap;font:14px/1.5 inherit">${esc(d.preview)}${d.chars > 4000 ? "\n\n… (còn nữa)" : ""}</pre>`); });
  const go = $("#exGo");
  if (go) go.onclick = async () => {
    const ids = $$(".ex:checked").map(c => +c.value); if (!ids.length) return toast("Tick ít nhất một tài liệu");
    Rat.wake(); go.disabled = true; $("#exOut").innerHTML = '<div class="prog">AI đang ra đề… làm ơn chờ nha 🎡</div>'; Rat.busy();
    try { const r = await api("/api/exam", { json: { doc_ids: ids, n: +$("#exN").value, kind: $("#exK").value, focus: $("#exF").value } }); Rat.finish(true); renderExam(r.questions, $("#exOut")); }
    catch (e) { Rat.finish(false); $("#exOut").innerHTML = `<div class="err">${esc(e.message)}</div>`; } go.disabled = false;
  };
}
function renderExam(qs, el) {
  if (!qs.length) { el.innerHTML = '<div class="err">AI không tạo được câu hỏi, thử lại.</div>'; return; }
  el.innerHTML = qs.map((q, i) => `<div class="card" data-q="${i}"><b>${i + 1}. ${esc(q.q)}</b> ${spk(q.q.replace(/_+/g, "…"))}${q.type === "mcq" ? `<div class="opts">${(q.options || []).map((o, k) => `<button data-k="${k}">${esc(o)}</button>`).join("")}</div>` : `<div class="row" style="margin-top:8px"><input class="fa" placeholder="điền từ…"></div>`}<div class="fbk"></div></div>`).join("") + `<div class="row"><button class="b pri" id="exCheck">Chấm điểm</button><span id="exScore" class="big"></span></div>`;
  $("#exCheck").onclick = () => {
    let ok = 0;
    qs.forEach((q, i) => {
      const card = $(`[data-q="${i}"]`); let good = false;
      if (q.type === "mcq") { const sel = card.querySelector(".opts .sel"); good = sel && +sel.dataset.k === +q.answer; $$(".opts button", card).forEach(b => { b.disabled = true; if (+b.dataset.k === +q.answer) b.classList.add("ok"); else if (b.classList.contains("sel")) b.classList.add("no"); }); }
      else { good = norm(card.querySelector(".fa").value) === norm(String(q.answer)); }
      if (good) ok++; card.querySelector(".fbk").innerHTML = `<div class="kbd" style="margin-top:8px">${good ? "✓ Đúng" : "✗ Đáp án: <b>" + esc(q.type === "mcq" ? q.options[q.answer] : q.answer) + "</b>"} — ${esc(q.explanation || "")}</div>`;
    });
    $("#exScore").textContent = `${ok}/${qs.length}`; ok / qs.length >= .5 ? Rat.reward() : Rat.beg(); setTimeout(() => Rat.done(), 2400);
  };
  $$(".opts button", el).forEach(b => b.onclick = () => { $$("button", b.parentElement).forEach(x => x.classList.remove("sel")); b.classList.add("sel"); b.style.borderColor = "var(--accent2)"; $$("button", b.parentElement).forEach(x => { if (x !== b) x.style.borderColor = ""; }); });
}

go((location.hash || "#vocab").slice(1));
