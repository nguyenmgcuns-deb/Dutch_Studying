"use strict";
/* Dumbo rat mascot + Christmas snow.
   Rat.reward()  -> correct answer: gets a food treat and eats it
   Rat.beg()     -> wrong answer: holds out its paws asking for food
   Rat.done()    -> session finished: heart hands, then falls asleep
   Rat.wake()    -> new session starts: if asleep, wakes up and runs in its wheel
   Rat.busy(msg) -> long task running: runs in its wheel and asks you to wait
   Rat.finish(ok)-> long task finished (ok) or failed */
const Rat = (() => {
  const NAME = "Chích Bông";
  const YUM = ["Nom nom! 🧀", "Lekker! 🧀", "Goed zo! 🧀", "Heerlijk! 🧀", "Ngon quá! 🧀"];
  const WAIT = ["Làm ơn chờ nha, chích chòe! 🎡", "Chích Bông đang chạy bánh xe, chờ xíu nha 🎡", "Đang làm nè, đừng đi đâu nha! 🐭💨", "Sắp xong rồi, chích chòe ơi! 🎡"];
  const BEG = ["Xin một miếng nữa… 🥺", "Thử lại đi mà, mình đói 🥺", "Bijna! Cố lên, cho mình ăn với 🥺"];
  const store = {
    get(k, d) { try { const v = localStorage.getItem("rat_" + k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem("rat_" + k, JSON.stringify(v)); } catch (e) { /* storage off */ } }
  };
  let el, bubble, fx, stashEl, timer = null, food = store.get("food", 0), pile = store.get("pile", []), sleeping = store.get("sleep", false);
  const pick = a => a[Math.random() * a.length | 0];

  const SVG = `
<svg viewBox="22 24 164 164" aria-hidden="true">
  <g class="r-wheel"><circle cx="100" cy="112" r="86" fill="none" stroke="#f783ac" stroke-width="6"/>
    <circle cx="100" cy="112" r="78" fill="none" stroke="#ffc9de" stroke-width="2" stroke-dasharray="6 8"/>
    <g stroke="#ffc9de" stroke-width="3"><line x1="100" y1="26" x2="100" y2="198"/><line x1="14" y1="112" x2="186" y2="112"/><line x1="39" y1="51" x2="161" y2="173"/><line x1="161" y1="51" x2="39" y2="173"/></g></g>
  <g class="r-body">
    <path class="r-tail" d="M132 166 C162 178 182 158 176 136 C172 122 182 114 194 118" stroke="#f7a8c0" stroke-width="5" fill="none" stroke-linecap="round"/>
    <ellipse class="r-foot l" cx="80" cy="172" rx="13" ry="6" fill="#f7a8c0"/><ellipse class="r-foot r" cx="120" cy="172" rx="13" ry="6" fill="#f7a8c0"/>
    <ellipse cx="100" cy="140" rx="42" ry="35" fill="#e9dde3"/><ellipse cx="100" cy="147" rx="26" ry="23" fill="#fbf3f6"/>
    <g class="r-arms-down"><ellipse cx="68" cy="132" rx="8" ry="13" fill="#e0d0d9" transform="rotate(18 68 132)"/><ellipse cx="132" cy="132" rx="8" ry="13" fill="#e0d0d9" transform="rotate(-18 132 132)"/><circle cx="72" cy="144" r="5" fill="#f7a8c0"/><circle cx="128" cy="144" r="5" fill="#f7a8c0"/></g>
    <g class="r-arms-beg"><ellipse cx="86" cy="128" rx="8" ry="12" fill="#e0d0d9" transform="rotate(-25 86 128)"/><ellipse cx="114" cy="128" rx="8" ry="12" fill="#e0d0d9" transform="rotate(25 114 128)"/><path d="M80 136 Q100 154 120 136" stroke="#f7a8c0" stroke-width="8" fill="none" stroke-linecap="round"/></g>
    <g class="r-arms-heart"><path d="M100 150 C78 135 76 117 89 115 C96 114 100 119 100 124 C100 119 104 114 111 115 C124 117 122 135 100 150 Z" fill="#ff6b9a" stroke="#e0d0d9" stroke-width="7" stroke-linejoin="round"/></g>
    <g class="r-head">
      <g class="r-ear l"><circle cx="56" cy="80" r="29" fill="#e9dde3"/><circle cx="57" cy="82" r="21" fill="#f9b4c9"/></g>
      <g class="r-ear r"><circle cx="144" cy="80" r="29" fill="#e9dde3"/><circle cx="143" cy="82" r="21" fill="#f9b4c9"/></g>
      <ellipse cx="100" cy="90" rx="35" ry="30" fill="#efe4ea"/>
      <g class="r-puff"><circle cx="79" cy="103" r="10" fill="#efe4ea"/><circle cx="121" cy="103" r="10" fill="#efe4ea"/></g>
      <ellipse cx="100" cy="104" rx="16" ry="11" fill="#f8eef2"/>
      <g class="r-eyes-open"><circle cx="85" cy="88" r="6.5" fill="#2b1622"/><circle cx="115" cy="88" r="6.5" fill="#2b1622"/><circle cx="87" cy="86" r="2.2" fill="#fff"/><circle cx="117" cy="86" r="2.2" fill="#fff"/></g>
      <g class="r-eyes-happy" stroke="#2b1622" stroke-width="3" fill="none" stroke-linecap="round"><path d="M79 90 Q85 82 91 90"/><path d="M109 90 Q115 82 121 90"/></g>
      <g class="r-eyes-sleep" stroke="#2b1622" stroke-width="3" fill="none" stroke-linecap="round"><path d="M79 88 Q85 94 91 88"/><path d="M109 88 Q115 94 121 88"/></g>
      <g class="r-eyes-sad"><circle cx="85" cy="89" r="7" fill="#2b1622"/><circle cx="115" cy="89" r="7" fill="#2b1622"/><circle cx="87" cy="86" r="2.8" fill="#fff"/><circle cx="117" cy="86" r="2.8" fill="#fff"/><circle cx="83" cy="92" r="1.4" fill="#fff"/><circle cx="113" cy="92" r="1.4" fill="#fff"/><path d="M76 81 Q83 80 91 76 M124 81 Q117 80 109 76" stroke="#2b1622" stroke-width="2" stroke-linecap="round"/></g>
      <ellipse cx="76" cy="102" rx="6" ry="3.5" fill="#ff8fb1" opacity=".65"/><ellipse cx="124" cy="102" rx="6" ry="3.5" fill="#ff8fb1" opacity=".65"/>
      <ellipse cx="100" cy="100" rx="5" ry="4" fill="#ff6b9a"/>
      <path d="M100 104 Q100 109 95 110 M100 104 Q100 109 105 110" stroke="#c2255c" stroke-width="1.8" fill="none" stroke-linecap="round"/>
      <g stroke="#cdbac4" stroke-width="1.2"><line x1="84" y1="102" x2="60" y2="97"/><line x1="84" y1="105" x2="60" y2="107"/><line x1="116" y1="102" x2="140" y2="97"/><line x1="116" y1="105" x2="140" y2="107"/></g>
      <g class="r-hat" transform="translate(2 -13) rotate(-8 100 62)"><path d="M73 68 Q94 16 134 36 Q119 50 128 68 Z" fill="#f06595"/><rect x="68" y="61" width="66" height="13" rx="6.5" fill="#fff"/><circle cx="136" cy="36" r="8" fill="#fff"/></g>
    </g>
  </g>
</svg>`;

  function mount() {
    el = document.createElement("div");
    el.id = "rat"; el.className = "rat";
    el.innerHTML = `<div class="rat-bubble"></div><div class="rat-stage">${SVG}<div class="rat-fx"></div></div><div class="rat-stash" title="Phần thưởng bạn đã kiếm cho chuột"></div>`;
    document.body.appendChild(el);
    bubble = el.querySelector(".rat-bubble"); fx = el.querySelector(".rat-fx"); stashEl = el.querySelector(".rat-stash");
    el.querySelector(".rat-stage").onclick = () => sleeping ? wake() : pet();
    renderStash();
    if (sleeping) { setState("sleep"); zzz(); } else { setState("idle"); talk(`Hoi! Mình là ${NAME} 🐭 Lật thẻ hay tick tiến độ là mình được ăn phô mai 🧀`, 4500); }
  }
  function setState(s) { el.className = "rat " + s; }
  // ms = 0 keeps the bubble until the next message
  function talk(msg, ms = 2400) { bubble.textContent = msg; bubble.classList.add("show"); clearTimeout(talk.t); if (ms) talk.t = setTimeout(() => bubble.classList.remove("show"), ms); }
  function later(ms, fn) { clearTimeout(timer); timer = setTimeout(fn, ms); }
  function sleepFlag(v) { sleeping = v; store.set("sleep", v); fx.querySelectorAll(".zzz").forEach(z => z.remove()); }
  function renderStash() { stashEl.innerHTML = `🧀 <b>${food}</b> cục`; stashEl.title = `${NAME} đã ăn ${food} cục phô mai`; }
  function spawn(cls, txt, dur) { const s = document.createElement("span"); s.className = cls; s.textContent = txt; fx.appendChild(s); setTimeout(() => s.remove(), dur); return s; }
  function zzz() { if (!sleeping) return; ["z", "Z", "Z"].forEach((t, i) => { const s = document.createElement("span"); s.className = "zzz"; s.textContent = t; s.style.animationDelay = i * .8 + "s"; fx.appendChild(s); }); }
  function hearts() { for (let i = 0; i < 5; i++) setTimeout(() => { const h = spawn("fly-heart", pick(["💗", "💖", "💕"]), 1800); h.style.left = 25 + Math.random() * 50 + "%"; }, i * 180); }

  function reward() {
    if (!el) return;
    if (sleeping) sleepFlag(false);
    if (busyOn) busyOff();
    food++; store.set("food", food); renderStash();
    spawn("treat", "🧀", 1300);
    setState("eat"); talk(`${pick(YUM)} ${NAME} ăn được ${food} cục phô mai rồi!`, 2000);
    later(1500, () => setState("idle"));
  }
  function beg() {
    if (!el || busyOn) return;
    if (sleeping) sleepFlag(false);
    setState("beg"); talk(pick(BEG), 2200);
    later(2300, () => setState("idle"));
  }
  function done() {
    if (!el || busyOn) return;
    setState("heart"); talk("Học xong rồi! Yêu bạn nhiều 💗", 2600); hearts();
    later(2800, () => { setState("sleep"); sleepFlag(true); zzz(); talk("Zzz… mình ngủ đợi bạn học tiếp nhé 💤", 3500); });
  }
  function wake() {
    if (!el || busyOn) return;
    if (!sleeping) { setState("idle"); return; }
    sleepFlag(false); setState("wheel"); talk("Dậy rồi! Chạy vòng khởi động nào 🎡", 2600);
    later(2800, () => { setState("idle"); talk("Sẵn sàng! Học thôi 💪", 1800); });
  }
  function pet() { if (busyOn) return; setState("heart"); hearts(); talk(food ? `${NAME} đã ăn ${food} cục phô mai, cảm ơn bạn 💗` : "Lật thẻ đầu tiên để cho mình ăn phô mai nha 🧀", 2400); later(1800, () => setState("idle")); }

  /* long task: keep running in the wheel and remind the user to wait */
  let busyOn = false, busyTick = null;
  function busy(msg) {
    if (!el) return;
    if (sleeping) sleepFlag(false);
    clearTimeout(timer); busyOn = true; setState("wheel");
    talk(msg || pick(WAIT), 0);
    clearInterval(busyTick); busyTick = setInterval(() => talk(pick(WAIT), 0), 7000);
  }
  function busyOff() { busyOn = false; clearInterval(busyTick); }
  function finish(ok = true) {
    if (!el || !busyOn) return;
    busyOff();
    if (ok) { setState("heart"); hearts(); talk("Xong rồi nè! 🎉 Cảm ơn bạn đã chờ", 2600); }
    else { setState("beg"); talk("Ui, có lỗi rồi… thử lại nha 🥺", 2600); }
    later(2400, () => setState("idle"));
  }

  /* Christmas snow */
  function snow() {
    if (window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const s = document.createElement("div"); s.className = "snow"; s.setAttribute("aria-hidden", "true");
    for (let i = 0; i < 36; i++) {
      const f = document.createElement("i"); f.textContent = pick(["❄", "❅", "•", "✦", "❄"]);
      f.style.left = Math.random() * 100 + "%"; f.style.fontSize = 8 + Math.random() * 14 + "px";
      f.style.animationDuration = 9 + Math.random() * 12 + "s"; f.style.animationDelay = -Math.random() * 20 + "s";
      f.style.opacity = .35 + Math.random() * .5; s.appendChild(f);
    }
    document.body.appendChild(s);
  }

  document.addEventListener("DOMContentLoaded", () => { snow(); mount(); });
  return { reward, beg, done, wake, busy, finish };
})();
