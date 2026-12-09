"""Leer Nederlands - Dutch learning web app (Flask backend).

Env vars:
  GROQ_API_KEY / LLM_API_KEY   key for an OpenAI-compatible LLM endpoint (Groq by default)
  LLM_BASE_URL                 default https://api.groq.com/openai/v1
  LLM_MODEL                    default openai/gpt-oss-120b (falls back automatically if a model is retired)
  LLM_VISION_MODEL             default qwen/qwen3.8-27b (picture description)
  APP_PASSWORD                 if set, the whole site is behind HTTP Basic auth (any username)
  DATA_DIR                     where the SQLite DB lives (default ./data)
  YT_PROXY                     optional proxy URL for YouTube transcript fetching
"""
import asyncio
import hashlib
import hmac
import html as htmllib
import io
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from urllib.parse import parse_qs, urlparse

import requests
from flask import Flask, Response, jsonify, request, send_file, send_from_directory

BASE = os.path.dirname(os.path.abspath(__file__))


def _load_dotenv(path):
    """Minimal .env loader (KEY=VALUE lines) so local dev needs no extra package. Real env vars win."""
    if not os.path.isfile(path):
        return
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv(os.path.join(BASE, ".env"))
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(BASE, "data"))
os.makedirs(DATA_DIR, exist_ok=True)
DB_PATH = os.path.join(DATA_DIR, "app.db")

# Never hardcode the key: set GROQ_API_KEY in the environment (or a local, git-ignored .env file).
LLM_KEY = os.environ.get("GROQ_API_KEY") or os.environ.get("LLM_API_KEY", "")
LLM_BASE = os.environ.get("LLM_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
LLM_MODEL = os.environ.get("LLM_MODEL", "openai/gpt-oss-120b")
LLM_VISION_MODEL = os.environ.get("LLM_VISION_MODEL", "qwen/qwen3.8-27b")
APP_PASSWORD = os.environ.get("APP_PASSWORD", "").strip()

app = Flask(__name__, static_folder="static", static_url_path="")
app.config["MAX_CONTENT_LENGTH"] = 60 * 1024 * 1024

with open(os.path.join(BASE, "wordlists.json"), encoding="utf-8") as f:
    WORDLISTS = json.load(f)


# --------------------------------------------------------------------------- auth
@app.before_request
def _auth():
    if not APP_PASSWORD or request.path == "/healthz":
        return None
    a = request.authorization
    if a and a.password and hmac.compare_digest(a.password.encode("utf-8"), APP_PASSWORD.encode("utf-8")):
        return None
    return Response("Login required", 401, {"WWW-Authenticate": 'Basic realm="Leer Nederlands"'})


# --------------------------------------------------------------------------- db
def db():
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def q(sql, args=(), one=False):
    c = db()
    try:
        rows = c.execute(sql, args).fetchall()
    finally:
        c.close()
    rows = [dict(r) for r in rows]
    return (rows[0] if rows else None) if one else rows


def x(sql, args=()):
    c = db()
    try:
        cur = c.execute(sql, args)
        c.commit()
        return cur.lastrowid
    finally:
        c.close()


def init_db():
    c = db()
    c.executescript(
        """
        CREATE TABLE IF NOT EXISTS decks(id INTEGER PRIMARY KEY, name TEXT, created REAL);
        CREATE TABLE IF NOT EXISTS cards(id INTEGER PRIMARY KEY, deck_id INTEGER, nl TEXT, en TEXT,
            example TEXT DEFAULT '', box INTEGER DEFAULT 0, created REAL);
        CREATE TABLE IF NOT EXISTS docs(id INTEGER PRIMARY KEY, name TEXT, kind TEXT, text TEXT,
            chars INTEGER, created REAL);
        CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY, title TEXT, source TEXT, md TEXT,
            created REAL);
        """
    )
    c.commit()
    c.close()


init_db()


# --------------------------------------------------------------------------- LLM
class LLMError(Exception):
    pass


class InputTooLarge(LLMError):
    """The text sent is bigger than the provider's tokens-per-minute limit (Groq HTTP 413). Retrying the same
    request can never work: the caller must send less text (e.g. split it)."""


def _tpm_numbers(text):
    """Groq body '... tokens per minute (TPM): Limit 8000, Requested 11169 ...' -> (8000, 11169).
    Measured on Groq: 'Requested' counts only the prompt, max_tokens does not change it."""
    m = re.search(r"Limit\s+(\d+),\s*Requested\s+(\d+)", text or "")
    return (int(m.group(1)), int(m.group(2))) if m else (None, None)


def _too_large(r):
    if r.status_code == 413:
        return True
    limit, requested = _tpm_numbers(r.text) if r.status_code == 429 else (None, None)
    return bool(limit and requested and requested > limit)


# Providers retire models (Groq removed llama-3.3-70b-versatile). If the configured model is gone, the app
# picks the first available model from these lists instead of failing.
TEXT_FALLBACKS = ["openai/gpt-oss-120b", "qwen/qwen3.8-27b", "openai/gpt-oss-20b"]
VISION_FALLBACKS = ["qwen/qwen3.8-27b"]
_MODEL_SWAP = {}  # retired model -> replacement, remembered for the life of the process


def _model_gone(r):
    t = r.text.lower()
    return r.status_code in (400, 404) and ("model_not_found" in t or "decommissioned" in t or "does not exist" in t)


def _replacement(model, vision):
    try:
        r = requests.get(LLM_BASE + "/models", headers={"Authorization": "Bearer " + LLM_KEY}, timeout=20)
        ids = {m["id"] for m in r.json().get("data", []) if m.get("active", True)}
    except Exception:  # noqa: BLE001
        return None
    for cand in (VISION_FALLBACKS if vision else TEXT_FALLBACKS):
        if cand in ids and cand != model:
            return cand
    return None


def retry_after(r):
    """Seconds to wait after a 429: Retry-After header, else 'try again in 1m2.5s / 12.3s / 450ms' in the body."""
    try:
        return float(r.headers.get("retry-after"))
    except (TypeError, ValueError):
        pass
    m = re.search(r"try again in (?:(\d+)m)?([\d.]+)(ms|s)", r.text or "")
    if not m:
        return None
    secs = float(m.group(2)) / (1000 if m.group(3) == "ms" else 1)
    return secs + 60 * int(m.group(1) or 0)


def active_model(model):
    return _MODEL_SWAP.get(model, model)


def llm(messages, temperature=0.4, json_mode=False, max_tokens=4096, model=None):
    if not LLM_KEY:
        raise LLMError("Chưa cấu hình GROQ_API_KEY (đặt trong Environment của Render hoặc biến môi trường local).")
    want = model or LLM_MODEL
    vision = want == LLM_VISION_MODEL
    use = active_model(want)
    body = {"model": use, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
    if use.startswith("openai/gpt-oss"):
        # reasoning model: keep thinking short, and leave room for it on top of the answer
        body["reasoning_effort"] = "low"
        body["max_tokens"] = max_tokens + 1500
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    last = ""
    for attempt in range(7):
        try:
            r = requests.post(
                LLM_BASE + "/chat/completions",
                headers={"Authorization": "Bearer " + LLM_KEY, "Content-Type": "application/json"},
                json=body,
                timeout=150,
            )
        except requests.RequestException as e:
            last = str(e)
            time.sleep(2 * (attempt + 1))
            continue
        if _too_large(r):
            limit, requested = _tpm_numbers(r.text)
            raise InputTooLarge(
                f"Đoạn văn bản quá dài cho giới hạn {limit or '?'} token/phút của gói Groq miễn phí "
                f"(cần {requested or '?'} token). Hãy chia nhỏ tài liệu / video rồi thử lại.")
        if r.status_code == 429:
            # rate limit (free tier: tokens per minute). Wait exactly as long as the provider asks.
            last = f"{r.status_code}: {r.text[:200]}"
            time.sleep(min(retry_after(r) or 5 * (attempt + 1), 65) + 0.5)
            continue
        if r.status_code >= 500:
            last = f"{r.status_code}: {r.text[:200]}"
            time.sleep(5 * (attempt + 1))
            continue
        if _model_gone(r) and want not in _MODEL_SWAP:
            new = _replacement(use, vision)
            if new:
                app.logger.warning("Model %s is not available, switching to %s", use, new)
                _MODEL_SWAP[want] = new
                return llm(messages, temperature, json_mode, max_tokens, model)
        if r.status_code >= 400:
            raise LLMError(f"LLM lỗi {r.status_code}: {r.text[:300]}")
        return r.json()["choices"][0]["message"]["content"] or ""
    raise LLMError("LLM không phản hồi / bị giới hạn tốc độ: " + last)


def parse_json(text):
    try:
        return json.loads(text)
    except Exception:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            return json.loads(m.group(0))
        raise LLMError("LLM trả về JSON không hợp lệ")


def to_int(v, default, lo, hi):
    """Parse a client-supplied number safely and clamp it (bad input must not cause a 500)."""
    try:
        n = int(v)
    except (TypeError, ValueError):
        n = default
    return max(lo, min(n, hi))


# --------------------------------------------------------------------------- jobs
JOBS = {}


def start_job(fn, *args):
    jid = uuid.uuid4().hex[:12]
    JOBS[jid] = {"status": "running", "progress": "Đang bắt đầu…", "result": None, "error": None, "t": time.time()}

    def run():
        try:
            JOBS[jid]["result"] = fn(jid, *args)
            JOBS[jid]["status"] = "done"
        except Exception as e:  # noqa: BLE001
            JOBS[jid]["error"] = str(e)
            JOBS[jid]["status"] = "error"

    threading.Thread(target=run, daemon=True).start()
    # list() snapshot: other request threads may add jobs while we iterate
    for k in [k for k, v in list(JOBS.items()) if time.time() - v["t"] > 3600]:
        JOBS.pop(k, None)
    return jid


def prog(jid, msg):
    JOBS[jid]["progress"] = msg


@app.get("/api/jobs/<jid>")
def job_get(jid):
    j = JOBS.get(jid)
    if not j:
        return jsonify(error="Không tìm thấy job"), 404
    return jsonify(status=j["status"], progress=j["progress"], result=j["result"], error=j["error"])


# --------------------------------------------------------------------------- text extraction / chunking
OCR_MAX_PAGES = 40
IMAGE_EXTS = ("png", "jpg", "jpeg", "webp")
OCR_PROMPT = ("Transcribe ALL text on this page exactly as written, in reading order (any language: Dutch, "
              "Vietnamese, English...). Keep tables as Markdown tables and headings as Markdown headings. "
              "Skip browser headers/footers such as dates, URLs and page numbers. Output only the text.")


def ocr_image(jpeg):
    """Read the text in a page image with the vision model (for scanned / 'Print to PDF' files)."""
    import base64

    url = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()
    return llm([{"role": "user", "content": [{"type": "text", "text": OCR_PROMPT},
                                              {"type": "image_url", "image_url": {"url": url}}]}],
               temperature=0, max_tokens=2000, model=LLM_VISION_MODEL).strip()


def image_to_jpeg(data):
    import pymupdf

    pix = pymupdf.Pixmap(data)
    if pix.alpha or pix.n > 3:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    return pix.tobytes("jpeg", jpg_quality=85)


def _blank_pages(doc):
    """Pages without a text layer (scans, 'Microsoft Print to PDF' output)."""
    return [i for i, p in enumerate(doc) if len((p.get_text() or "").strip()) < 20]


def pages_to_ocr(filename, data):
    """How many page images this upload needs the AI to read (0 = plain text extraction is enough)."""
    ext = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    if ext in IMAGE_EXTS:
        return 1
    if ext == "pdf":
        import pymupdf

        try:
            return min(len(_blank_pages(pymupdf.open(stream=data, filetype="pdf"))), OCR_MAX_PAGES)
        except Exception:  # noqa: BLE001  (broken PDF: let extract_text report it)
            return 0
    return 0


def pdf_text(data, progress=None):
    """Text of every page; pages with no text layer are OCR'd one by one (the free tier allows ~3 pages/minute,
    llm() waits as long as the provider asks when the limit is hit)."""
    import pymupdf

    doc = pymupdf.open(stream=data, filetype="pdf")
    texts = [p.get_text() or "" for p in doc]
    blank = _blank_pages(doc)[:OCR_MAX_PAGES]
    if blank and not LLM_KEY:
        raise LLMError("PDF này là ảnh (không có lớp chữ). Cần GROQ_API_KEY để AI đọc chữ trên ảnh (OCR).")
    for k, i in enumerate(blank, 1):
        if progress:
            progress(f"AI đang đọc chữ trên trang {i + 1} ({k}/{len(blank)} trang ảnh)…")
        texts[i] = ocr_image(doc[i].get_pixmap(dpi=110).tobytes("jpeg", jpg_quality=80))
    return "\n\n".join(f"--- Trang {i + 1} ---\n{t.strip()}" for i, t in enumerate(texts) if t.strip())


def extract_text(filename, data, progress=None):
    ext = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    if ext == "pdf":
        return pdf_text(data, progress)
    if ext in IMAGE_EXTS:
        if not LLM_KEY:
            raise LLMError("Cần GROQ_API_KEY để AI đọc chữ trên ảnh.")
        if progress:
            progress("AI đang đọc chữ trên ảnh…")
        return ocr_image(image_to_jpeg(data))
    if ext == "pptx":
        from pptx import Presentation

        prs = Presentation(io.BytesIO(data))
        out = []
        for i, slide in enumerate(prs.slides, 1):
            parts = []
            for sh in slide.shapes:
                if sh.has_text_frame:
                    parts.append(sh.text_frame.text)
                if getattr(sh, "has_table", False) and sh.has_table:
                    for row in sh.table.rows:
                        parts.append(" | ".join(c.text for c in row.cells))
            out.append(f"--- Slide {i} ---\n" + "\n".join(parts))
        return "\n\n".join(out)
    if ext == "docx":
        import docx

        d = docx.Document(io.BytesIO(data))
        out = []
        for p in d.paragraphs:
            if p.style is not None and p.style.name.lower().startswith("heading"):
                out.append("# " + p.text)
            else:
                out.append(p.text)
        for t in d.tables:
            for row in t.rows:
                out.append(" | ".join(c.text for c in row.cells))
        return "\n".join(out)
    return data.decode("utf-8", errors="replace")


def chunk_text(t, size=1800):
    chunks, cur = [], ""
    for p in re.split(r"\n\s*\n", t):
        if cur and len(cur) + len(p) > size:
            chunks.append(cur.strip())
            cur = ""
        cur += p + "\n\n"
    if cur.strip():
        chunks.append(cur.strip())
    return chunks


def retrieve(doc_ids, query, k=4, maxchars=6500):
    """Tiny keyword retriever over the user's uploaded course material."""
    if not doc_ids:
        return ""
    chunks = []
    for did in doc_ids:
        d = q("SELECT name,text FROM docs WHERE id=?", (int(did),), one=True)
        if d:
            chunks += [(d["name"], c) for c in chunk_text(d["text"])]
    if not chunks:
        return ""
    words = {w for w in re.findall(r"\w{3,}", (query or "").lower())}
    if words:
        scored = sorted(chunks, key=lambda nc: -len(words & set(re.findall(r"\w{3,}", nc[1].lower()))))
        top = scored[:k]
    else:
        step = max(1, len(chunks) // k)
        top = chunks[::step][:k]
    out, total = [], 0
    for name, c in top:
        c = c[:2200]
        if total + len(c) > maxchars:
            break
        out.append(f"[{name}]\n{c}")
        total += len(c)
    return "\n\n".join(out)


def html_to_text(h):
    h = re.sub(r"(?is)<(script|style|noscript|svg).*?</\1>", " ", h)
    h = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|h\d)>", "\n", h)
    h = re.sub(r"<[^>]+>", " ", h)
    h = htmllib.unescape(h)
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n", h)).strip()


# --------------------------------------------------------------------------- docs
@app.post("/api/docs/upload")
def docs_upload():
    f = request.files.get("file")
    if not f:
        return jsonify(error="Thiếu file"), 400
    data = f.read()
    n_ocr = pages_to_ocr(f.filename, data)
    if n_ocr:
        # image pages: the AI reads them one by one (can take minutes) -> background job the browser polls
        if not LLM_KEY:
            return jsonify(error="File này là ảnh / PDF dạng ảnh. Cần GROQ_API_KEY để AI đọc chữ (OCR)."), 400
        return jsonify(job=start_job(job_upload, f.filename, data), ocr_pages=n_ocr)
    try:
        return jsonify(save_doc(f.filename, extract_text(f.filename, data)))
    except LLMError as e:
        return jsonify(error=str(e)), 400
    except Exception as e:  # noqa: BLE001
        return jsonify(error=f"Không đọc được file: {e}"), 400


def save_doc(filename, text):
    if len(text.strip()) < 20:
        raise LLMError("Không tìm thấy chữ nào trong file (kể cả khi AI đọc ảnh). Hãy kiểm tra file có nội dung chữ rõ ràng.")
    kind = filename.rsplit(".", 1)[-1].lower() if "." in filename else "txt"
    did = x("INSERT INTO docs(name,kind,text,chars,created) VALUES(?,?,?,?,?)",
            (filename, kind, text, len(text), time.time()))
    return {"id": did, "name": filename, "chars": len(text)}


def job_upload(jid, filename, data):
    return save_doc(filename, extract_text(filename, data, lambda m: prog(jid, m)))


@app.get("/api/docs")
def docs_list():
    return jsonify(q("SELECT id,name,kind,chars,created FROM docs ORDER BY id DESC"))


@app.get("/api/docs/<int:did>")
def docs_get(did):
    d = q("SELECT id,name,kind,chars,substr(text,1,4000) AS preview FROM docs WHERE id=?", (did,), one=True)
    return jsonify(d) if d else (jsonify(error="not found"), 404)


@app.delete("/api/docs/<int:did>")
def docs_del(did):
    x("DELETE FROM docs WHERE id=?", (did,))
    return jsonify(ok=True)


# --------------------------------------------------------------------------- vocab: decks & cards
@app.get("/api/decks")
def decks_list():
    rows = q("""SELECT d.id,d.name,d.created,COUNT(c.id) AS n,COALESCE(SUM(c.box>=2),0) AS known
                FROM decks d LEFT JOIN cards c ON c.deck_id=d.id GROUP BY d.id ORDER BY d.id DESC""")
    return jsonify(rows)


@app.post("/api/decks")
def decks_create():
    name = (request.json or {}).get("name", "").strip() or "Bộ thẻ mới"
    return jsonify(id=x("INSERT INTO decks(name,created) VALUES(?,?)", (name, time.time())), name=name)


@app.get("/api/decks/<int:did>")
def decks_get(did):
    d = q("SELECT * FROM decks WHERE id=?", (did,), one=True)
    if not d:
        return jsonify(error="not found"), 404
    d["cards"] = q("SELECT * FROM cards WHERE deck_id=? ORDER BY id", (did,))
    return jsonify(d)


@app.patch("/api/decks/<int:did>")
def decks_rename(did):
    x("UPDATE decks SET name=? WHERE id=?", ((request.json or {}).get("name", "").strip() or "Bộ thẻ", did))
    return jsonify(ok=True)


@app.delete("/api/decks/<int:did>")
def decks_del(did):
    x("DELETE FROM cards WHERE deck_id=?", (did,))
    x("DELETE FROM decks WHERE id=?", (did,))
    return jsonify(ok=True)


@app.post("/api/decks/<int:did>/cards")
def cards_add(did):
    j = request.get_json(silent=True) or {}
    if not q("SELECT id FROM decks WHERE id=?", (did,), one=True):
        return jsonify(error="not found"), 404
    items = j.get("cards") or [j]
    ids = []
    for it in items:
        if not isinstance(it, dict):
            continue
        nl, en = str(it.get("nl") or "").strip(), str(it.get("en") or "").strip()
        if nl and en:
            ids.append(x("INSERT INTO cards(deck_id,nl,en,example,created) VALUES(?,?,?,?,?)",
                         (did, nl, en, (it.get("example") or "").strip(), time.time())))
    return jsonify(added=len(ids), ids=ids)


@app.put("/api/cards/<int:cid>")
def cards_update(cid):
    j = request.json or {}
    x("UPDATE cards SET nl=?,en=?,example=? WHERE id=?",
      ((j.get("nl") or "").strip(), (j.get("en") or "").strip(), (j.get("example") or "").strip(), cid))
    return jsonify(ok=True)


@app.delete("/api/cards/<int:cid>")
def cards_del(cid):
    x("DELETE FROM cards WHERE id=?", (cid,))
    return jsonify(ok=True)


@app.post("/api/cards/<int:cid>/progress")
def cards_progress(cid):
    known = bool((request.json or {}).get("known"))
    x("UPDATE cards SET box=CASE WHEN ?=1 THEN MIN(box+1,5) ELSE 0 END WHERE id=?", (1 if known else 0, cid))
    return jsonify(ok=True)


def job_examples(jid, did, overwrite, level):
    deck = q("SELECT name FROM decks WHERE id=?", (did,), one=True) or {"name": ""}
    cards = q("SELECT id,nl,en,example FROM cards WHERE deck_id=? ORDER BY id", (did,))
    todo = [c for c in cards if overwrite or not (c["example"] or "").strip()]
    updated = 0
    # 1) curated library sentences first: instant, no AI key needed
    builtin, rest = builtin_examples(), []
    for c in todo:
        ex = builtin.get(c["nl"].lower())
        if ex and ex != c["example"]:
            x("UPDATE cards SET example=? WHERE id=?", (ex, c["id"]))
            updated += 1
        elif not ex:
            rest.append(c)
    todo = rest
    if not todo:
        return {"updated": updated}
    # the deck name usually holds level + topic, e.g. "A1 · Eten & drinken"
    topic = re.sub(r"\b(A1|A2|B1|B2)\b|·|\(AI\)", " ", deck["name"]).strip()
    topic_rule = (f" Every sentence must fit the deck's topic '{topic}' (a typical situation for that topic)."
                  if topic else "")
    for i in range(0, len(todo), 25):
        batch = todo[i:i + 25]
        prog(jid, f"Đang viết câu ví dụ {min(i + 25, len(todo))}/{len(todo)}…")
        lines = "\n".join(f"{k + 1}. {c['nl']} = {c['en']}" for k, c in enumerate(batch))
        msg = [
            {"role": "system", "content": "You are a friendly Dutch teacher writing flashcards. Return ONLY JSON."},
            {"role": "user", "content": (
                "Write one example sentence for each numbered Dutch word below (the English meaning is given so you "
                "use the right sense). " + example_rule(level) + topic_rule + "\nJSON: {\"items\":[{\"i\":1,\"example\":\"\"}]} "
                "with one item per number.\n\n" + lines)},
        ]
        data = parse_json(llm(msg, temperature=0.3, json_mode=True))
        for it in data.get("items") or [] if isinstance(data, dict) else []:
            if not isinstance(it, dict):
                continue
            k, ex = to_int(it.get("i"), 0, -1, 10 ** 6), it.get("example")  # no clamping: bad index = skip
            if 1 <= k <= len(batch) and isinstance(ex, str) and ex.strip():
                x("UPDATE cards SET example=? WHERE id=?", (ex.strip(), batch[k - 1]["id"]))
                updated += 1
    return {"updated": updated}


@app.post("/api/decks/<int:did>/examples")
def deck_examples(did):
    if not q("SELECT id FROM decks WHERE id=?", (did,), one=True):
        return jsonify(error="not found"), 404
    j = request.get_json(silent=True) or {}
    return jsonify(job=start_job(job_examples, did, bool(j.get("overwrite")), str(j.get("level") or "A2")))


@app.post("/api/cards/<int:cid>/box")
def cards_set_box(cid):
    """Set a card's progress directly (0-5), e.g. by clicking the progress dots."""
    box = to_int((request.get_json(silent=True) or {}).get("box"), 0, 0, 5)
    x("UPDATE cards SET box=? WHERE id=?", (box, cid))
    return jsonify(ok=True, box=box)


@app.post("/api/decks/<int:did>/reset")
def deck_reset(did):
    x("UPDATE cards SET box=0 WHERE deck_id=?", (did,))
    return jsonify(ok=True)


# --------------------------------------------------------------------------- vocab: import / translate
PAIR_SEPS = ["\t", ";", " = ", " - ", " – ", " — ", "|", " : "]


def parse_pairs(text):
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    csv_like = len(lines) >= 3 and sum(1 for l in lines if l.count(",") == 1 and len(l) < 80) >= 0.7 * len(lines)
    pairs, singles = [], []
    for line in lines:
        parts = None
        for sep in PAIR_SEPS + ([","] if csv_like else []):
            if sep in line:
                parts = [p.strip().strip('"') for p in line.split(sep, 1)]
                break
        if parts and len(parts) == 2 and parts[0] and parts[1]:
            pairs.append(parts)
        else:
            singles.append(line)
    return pairs, singles


def valid_items(data):
    """Keep only {nl, en, example} vocab items with non-empty string fields from an LLM JSON reply."""
    out = []
    for it in (data.get("items") if isinstance(data, dict) else None) or []:
        if isinstance(it, dict) and isinstance(it.get("nl"), str) and isinstance(it.get("en"), str)                 and it["nl"].strip() and it["en"].strip():
            ex = it.get("example")
            out.append({"nl": it["nl"].strip(), "en": it["en"].strip(), "example": ex.strip() if isinstance(ex, str) else ""})
    return out


def example_rule(level="A2"):
    """One shared definition of a good flashcard example sentence, used by every vocab prompt."""
    lvl = level if level in ("A1", "A2", "B1", "B2") else "A2"
    hard = lvl in ("B1", "B2")
    return (
        "EXAMPLE SENTENCE RULES ('example'): exactly ONE Dutch sentence that people really say in everyday life "
        "(at home, in a shop, at work or school, with friends, on the phone, in the street). "
        + (f"Level {lvl}: natural spoken Dutch, max 12 words, a subordinate clause is fine. " if hard else
           f"Level {lvl}: 4-9 words, present tense (or a very common perfect tense), common words only, "
           "simple main-clause word order. ")
        + "Use the target word naturally and in a normal form; the sentence must make its meaning clear. "
        "Prefer 'ik', 'je', 'we' and daily situations. No names, no rare words, no idioms, no textbook-style or "
        "artificial sentences, no definitions. Correct Dutch with correct de/het and verb forms, ending in . ? or !"
    )


def translate_words(words, jid=None):
    """Dutch words/phrases -> [{nl,en,example}] using the LLM, batched."""
    out = []
    for i in range(0, len(words), 30):
        batch = words[i:i + 30]
        if jid:
            prog(jid, f"Đang dịch {min(i + 30, len(words))}/{len(words)} từ…")
        msg = [
            {"role": "system", "content": "You are a Dutch-English dictionary. Return ONLY JSON."},
            {"role": "user", "content": (
                "For each Dutch word or phrase below give a concise English translation and one example sentence. "
                + example_rule() + "\nKeep the Dutch word as given, but if it is a noun without its article add 'de' or "
                "'het'. If an item is not Dutch (e.g. English), translate it to Dutch as 'nl' and keep the original as "
                "'en'. Output JSON: {\"items\":[{\"nl\":\"\",\"en\":\"\",\"example\":\"\"}]} in the same order.\n\n"
                + "\n".join(batch))},
        ]
        data = parse_json(llm(msg, temperature=0.1, json_mode=True))
        out += valid_items(data)
    return out


# Import limits (keep in sync with the note in static/app.js importPanel)
MAX_WORDS = 300          # word-only lists: AI translates at most this many lines
EXTRACT_CHUNK = 3500     # long text / web page / file: characters per AI call
EXTRACT_PARTS = 6        # ... and at most this many calls (= ~21,000 characters)


def add_note(jid, msg):
    if jid and jid in JOBS:
        JOBS[jid].setdefault("notes", []).append(msg)


def extract_vocab_from_text(text, jid=None, max_chunks=EXTRACT_PARTS):
    items = []
    all_chunks = chunk_text(text, EXTRACT_CHUNK)
    chunks = all_chunks[:max_chunks]
    if len(all_chunks) > max_chunks:
        used = sum(len(c) for c in chunks)
        add_note(jid, f"Nguồn quá dài: chỉ đọc {used:,} / {len(text):,} ký tự đầu ({max_chunks}/{len(all_chunks)} phần). "
                      "Hãy chia nhỏ (mỗi lần 1 bài / 1 chương) để lấy hết từ.")
    for i, c in enumerate(chunks, 1):
        if jid:
            prog(jid, f"Đang trích từ vựng phần {i}/{len(chunks)}…")
        msg = [
            {"role": "system", "content": "You extract Dutch vocabulary for language learners. Return ONLY JSON."},
            {"role": "user", "content": (
                "From the material below, extract the useful Dutch vocabulary (words and short phrases a learner "
                "should study). STRICT RULES: only words/phrases that literally appear in the material - never add "
                "related words that are not in it; 'nl' = the dictionary form in lowercase: EVERY noun with its "
                "article ('de tijd', 'het geld', 'de naam' - never just 'tijd'), verbs in the infinitive ('begrijpen', "
                "not 'begrijp'/'begrijpt'; 'ben/bent/is' -> one item 'zijn'), adjectives in the base form; useful "
                "fixed phrases may stay as phrases ('hoe gaat het?'); 'en' = only the English meaning (no article "
                "notes, no '(de)'); each word only once. "
                "Give an example sentence that uses the word exactly as written in 'nl' (you may reuse the "
                "material's own sentence only if it already follows the rules). " + example_rule()
                + "\nSkip names, numbers and grammar terms. Max 40 items. JSON: "
                "{\"items\":[{\"nl\":\"\",\"en\":\"\",\"example\":\"\"}]}\n\nMATERIAL:\n" + c)},
        ]
        data = parse_json(llm(msg, temperature=0.1, json_mode=True))
        items += [fix_article(it) for it in valid_items(data)]
    source = text.lower()
    seen, by_meaning, uniq, invented = set(), {}, [], 0
    for it in items:
        k = vocab_key(it["nl"])
        if not in_source(k, source):
            invented += 1  # the model added a word that is not in the material
            continue
        if k in seen:
            continue
        # parts of the text are read separately, so the same verb can come back as 'begrijp' and 'begrijpen':
        # same meaning + same stem = one card, keeping the infinitive
        mk = meaning_key(it["en"])
        prev = by_meaning.get(mk)
        if prev is not None and same_stem(uniq[prev]["nl"], it["nl"]):
            if it["nl"].endswith("en") and not uniq[prev]["nl"].endswith("en"):
                uniq[prev] = it
            seen.add(k)
            continue
        seen.add(k)
        by_meaning.setdefault(mk, len(uniq))
        uniq.append(it)
    if invented:
        app.logger.info("vocab extraction: dropped %d words not found in the source", invented)
    return uniq


ARTICLE_RE = re.compile(r"^(de|het|een|'t)\s+", re.I)


def vocab_key(nl):
    """'De koffie' / 'koffie' / 'pas op!' -> 'koffie' / 'koffie' / 'pas op' (for duplicates and source checks)."""
    return re.sub(r"[^\w\s'-]", "", ARTICLE_RE.sub("", nl.strip().lower())).strip()


def meaning_key(en):
    return re.sub(r"\(.*?\)|\b(to|the|a|an)\b|[^a-z ]", " ", en.lower()).split().__str__()


def same_stem(a, b):
    a, b = vocab_key(a), vocab_key(b)
    n = max(3, min(len(a), len(b)) - 2)
    return a[:n] == b[:n]


def in_source(key, source_lower):
    """Is this word really in the material? Compares word stems, so the infinitive 'begrijpen' still matches
    'begrijp' in the text, while an invented 'tafel' does not."""
    if not key:
        return False
    if key in source_lower:
        return True
    words = [w for w in key.split() if len(w) >= 3]
    return bool(words) and all(w[:max(3, len(w) - 3)] in source_lower for w in words)


def fix_article(it):
    """Models sometimes write 'tijd' + 'time (de)': move the article to the Dutch side. Also 'Begrijpen' -> lowercase."""
    nl = it["nl"]
    if len(nl) > 1 and nl[0].isupper() and nl[1:] == nl[1:].lower():
        it = dict(it, nl=nl[0].lower() + nl[1:])
    m = re.search(r"\s*\((de|het)\)\s*", it["en"], re.I)
    if m:
        it = dict(it, en=(it["en"][:m.start()] + " " + it["en"][m.end():]).strip())
        if not ARTICLE_RE.match(it["nl"]):
            it["nl"] = m.group(1).lower() + " " + it["nl"]
    return it


def smart_vocab(text, order, jid):
    pairs, singles = parse_pairs(text)
    items = []
    if len(pairs) >= 3 and len(pairs) >= len(singles):
        for a, b in pairs:
            nl, en = (a, b) if order == "nl-en" else (b, a)
            items.append({"nl": nl, "en": en, "example": ""})
        if singles:
            if len(singles) > MAX_WORDS:
                add_note(jid, f"Chỉ dịch {MAX_WORDS} / {len(singles)} từ lẻ đầu tiên.")
            items += translate_words(singles[:MAX_WORDS], jid)
        return items
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if len(lines) >= 3 and sum(len(l) for l in lines) / len(lines) < 30:
        if len(lines) > MAX_WORDS:
            add_note(jid, f"Danh sách có {len(lines)} từ: chỉ dịch {MAX_WORDS} từ đầu. Hãy import phần còn lại ở lần sau.")
        return translate_words(lines[:MAX_WORDS], jid)
    return extract_vocab_from_text(text, jid)


def job_import(jid, deck_name, deck_id, text, url, doc_id, order):
    if url:
        prog(jid, "Đang tải liên kết…")
        r = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0 (LeerNederlands)"})
        r.raise_for_status()
        ctype = r.headers.get("content-type", "")
        if "html" in ctype:
            text = html_to_text(r.text)
            items = extract_vocab_from_text(text, jid)
        else:
            items = smart_vocab(r.text, order, jid)
    elif doc_id:
        d = q("SELECT name,text FROM docs WHERE id=?", (int(doc_id),), one=True)
        if not d:
            raise LLMError("Không tìm thấy tài liệu")
        deck_name = deck_name or d["name"]
        items = smart_vocab(d["text"], order, jid)
    else:
        items = smart_vocab(text or "", order, jid)
    if not items:
        raise LLMError("Không tìm được từ vựng nào trong nguồn này.")
    if not deck_id:
        deck_id = x("INSERT INTO decks(name,created) VALUES(?,?)", (deck_name or "Bộ thẻ import", time.time()))
    for it in items:
        x("INSERT INTO cards(deck_id,nl,en,example,created) VALUES(?,?,?,?,?)",
          (deck_id, it["nl"].strip(), it["en"].strip(), (it.get("example") or "").strip(), time.time()))
    return {"deck_id": deck_id, "added": len(items), "notes": JOBS.get(jid, {}).get("notes", [])}


@app.post("/api/vocab/import")
def vocab_import():
    j = request.json or {}
    jid = start_job(job_import, j.get("deck_name"), j.get("deck_id"), j.get("text"), j.get("url"),
                    j.get("doc_id"), j.get("order", "nl-en"))
    return jsonify(job=jid)


@app.post("/api/translate")
def translate():
    raw = (request.get_json(silent=True) or {}).get("words") or []
    words = [w.strip() for w in raw if isinstance(w, str) and w.strip()] if isinstance(raw, list) else []
    if not words:
        return jsonify(error="Thiếu từ cần dịch"), 400
    try:
        return jsonify(items=translate_words(words[:60]))
    except LLMError as e:
        return jsonify(error=str(e)), 502


# --------------------------------------------------------------------------- word library (level/topic)
@app.get("/api/library")
def library():
    out = {}
    for lvl, topics in WORDLISTS.items():
        out[lvl] = {t: [{"nl": w[0], "en": w[1], "example": w[2] if len(w) > 2 else ""} for w in words]
                    for t, words in topics.items()}
    return jsonify(out)


@app.post("/api/library/add")
def library_add():
    j = request.json or {}
    lvl, topic = j.get("level"), j.get("topic")
    words = WORDLISTS.get(lvl, {}).get(topic)
    if words is None:
        return jsonify(error="Không có topic này"), 404
    did = x("INSERT INTO decks(name,created) VALUES(?,?)", (f"{lvl} · {topic}", time.time()))
    for w in words:
        x("INSERT INTO cards(deck_id,nl,en,example,created) VALUES(?,?,?,?,?)",
          (did, w[0], w[1], w[2] if len(w) > 2 else "", time.time()))
    return jsonify(deck_id=did, added=len(words))


def builtin_examples():
    """{dutch word (lowercase): example} from the curated library word lists."""
    return {w[0].lower(): w[2] for topics in WORDLISTS.values() for words in topics.values()
            for w in words if len(w) > 2 and w[2]}


def backfill_library_examples():
    """Decks created from the library before examples existed: fill their empty examples (no AI needed)."""
    ex = builtin_examples()
    c = db()
    try:
        rows = c.execute("SELECT id,nl FROM cards WHERE COALESCE(TRIM(example),'')=''").fetchall()
        for r in rows:
            if r["nl"].lower() in ex:
                c.execute("UPDATE cards SET example=? WHERE id=?", (ex[r["nl"].lower()], r["id"]))
        c.commit()
    finally:
        c.close()


backfill_library_examples()


@app.post("/api/library/generate")
def library_generate():
    j = request.json or {}
    level, topic, n = j.get("level", "A2"), j.get("topic", "algemeen"), to_int(j.get("n"), 20, 1, 40)
    msg = [
        {"role": "system", "content": "You are a Dutch teacher. Return ONLY JSON."},
        {"role": "user", "content": (
            f"Give {n} useful Dutch vocabulary items at CEFR level {level} for the topic '{topic}'. Nouns with de/het. "
            "Each item has an example sentence. "
            + example_rule(level) + "\nJSON: {\"items\":[{\"nl\":\"\",\"en\":\"\",\"example\":\"\"}]}")},
    ]
    try:
        items = parse_json(llm(msg, temperature=0.5, json_mode=True)).get("items", [])
    except LLMError as e:
        return jsonify(error=str(e)), 502
    items = [it for it in items if isinstance(it, dict) and it.get("nl") and it.get("en")]
    if not items:
        return jsonify(error="AI không trả về từ nào, hãy thử lại."), 502
    did = x("INSERT INTO decks(name,created) VALUES(?,?)", (f"{level} · {topic} (AI)", time.time()))
    for it in items:
        x("INSERT INTO cards(deck_id,nl,en,example,created) VALUES(?,?,?,?,?)",
          (did, str(it["nl"]), str(it["en"]), str(it.get("example") or ""), time.time()))
    return jsonify(deck_id=did, added=len(items))


# --------------------------------------------------------------------------- exam from documents
@app.post("/api/exam")
def exam():
    j = request.json or {}
    doc_ids, n, kind = j.get("doc_ids") or [], to_int(j.get("n"), 10, 1, 25), j.get("kind", "mixed")
    try:
        doc_ids = [int(d) for d in doc_ids]
    except (TypeError, ValueError):
        return jsonify(error="doc_ids không hợp lệ"), 400
    focus = j.get("focus", "")
    material = retrieve(doc_ids, focus, k=4, maxchars=5000)
    if not material:
        return jsonify(error="Hãy chọn ít nhất một tài liệu."), 400
    kinds = {"mcq": "multiple-choice only", "fill": "fill-in-the-blank only", "mixed": "a mix of multiple-choice and fill-in-the-blank"}[kind if kind in ("mcq", "fill", "mixed") else "mixed"]
    msg = [
        {"role": "system", "content": "You are a Dutch exam writer. Return ONLY JSON."},
        {"role": "user", "content": (
            f"Using ONLY the course material below (vocabulary, grammar, texts), write {n} exam questions, {kinds}"
            + (f", focusing on: {focus}" if focus else "")
            + ". Questions are in Dutch (add English hints only when needed). Each has an explanation in English. "
            "JSON: {\"questions\":[{\"type\":\"mcq\",\"q\":\"\",\"options\":[\"\",\"\",\"\",\"\"],\"answer\":0,\"explanation\":\"\"},"
            "{\"type\":\"fill\",\"q\":\"sentence with ___\",\"answer\":\"\",\"explanation\":\"\"}]} "
            "('answer' for mcq is the index of the correct option.)\n\nMATERIAL:\n" + material)},
    ]
    try:
        try:
            data = parse_json(llm(msg, temperature=0.4, json_mode=True, max_tokens=4000))
        except InputTooLarge:
            msg[-1]["content"] = msg[-1]["content"].replace(material, material[:2500])
            data = parse_json(llm(msg, temperature=0.4, json_mode=True, max_tokens=4000))
    except LLMError as e:
        return jsonify(error=str(e)), 502
    return jsonify(questions=clean_questions(data.get("questions", [])))


def clean_questions(raw):
    """LLM output is not trusted: drop malformed questions and normalise MCQ answers to an option index
    (models sometimes return the answer text or a letter instead of the index), so the UI never crashes."""
    out = []
    for qd in raw if isinstance(raw, list) else []:
        if not isinstance(qd, dict) or not str(qd.get("q") or "").strip():
            continue
        opts = qd.get("options")
        if isinstance(opts, list) and len(opts) >= 2:
            opts = [str(o) for o in opts]
            ans = qd.get("answer")
            idx = None
            if isinstance(ans, int) and 0 <= ans < len(opts):
                idx = ans
            elif isinstance(ans, str):
                a = ans.strip()
                if a.isdigit() and int(a) < len(opts):
                    idx = int(a)
                elif len(a) == 1 and a.upper() in "ABCDEFGH" and "ABCDEFGH".index(a.upper()) < len(opts):
                    idx = "ABCDEFGH".index(a.upper())
                else:
                    idx = next((i for i, o in enumerate(opts) if o.strip().lower() == a.lower()), None)
            if idx is None:
                continue
            out.append({"type": "mcq", "q": str(qd["q"]), "options": opts, "answer": idx,
                        "explanation": str(qd.get("explanation") or "")})
        elif str(qd.get("answer") or "").strip():
            out.append({"type": "fill", "q": str(qd["q"]), "answer": str(qd["answer"]),
                        "explanation": str(qd.get("explanation") or "")})
    return out


# --------------------------------------------------------------------------- grammar notes
LANGS = {"vi": "Vietnamese", "en": "English"}


def grammar_prompt(lang, kind, title):
    return (
        f"You are an expert Dutch teacher. From the {kind} excerpt below, write COMPLETE and accurate study notes "
        f"in Markdown. Write explanations in {LANGS.get(lang, 'Vietnamese')}; keep Dutch terms and examples in Dutch "
        "with an English translation in parentheses. Cover EVERY grammar point present: the rule, how to form it, word "
        "order, exceptions, common mistakes, 3+ example sentences, and where useful a small table. Also list new "
        "vocabulary with de/het. Do not invent rules that are not supported by Dutch grammar; if the excerpt is "
        "unclear, say so. Use '###' headings (the section title is already given as a higher-level heading)."
        + (f" Context: {title}" if title else "")
    )


def notes_for_chunk(lang, kind, title, text, depth=0):
    """Notes for one piece of text. If the piece is too big for the per-minute token limit, split it in half
    at a sentence end and note each half (at most 3 levels deep)."""
    try:
        return llm([{"role": "system", "content": grammar_prompt(lang, kind, title)},
                    {"role": "user", "content": text}], temperature=0.2, max_tokens=3500)
    except InputTooLarge:
        if depth >= 3 or len(text) < 800:
            raise
        a, b = split_half(text)
        return (notes_for_chunk(lang, kind, title, a, depth + 1) + "\n\n"
                + notes_for_chunk(lang, kind, title, b, depth + 1))


def split_half(text):
    """Split near the middle, preferably after a sentence ('. ') or a paragraph."""
    mid = len(text) // 2
    cut = max(text.rfind("\n", 0, mid), text.rfind(". ", 0, mid))
    cut = cut + 1 if cut > len(text) // 4 else mid
    return text[:cut].strip(), text[cut:].strip()


def yt_id(url):
    u = urlparse(url.strip())
    if u.hostname and "youtu.be" in u.hostname:
        return u.path.strip("/").split("/")[0]
    if u.hostname and "youtube" in u.hostname:
        if u.path.startswith(("/shorts/", "/embed/", "/live/")):
            return u.path.split("/")[2]
        return (parse_qs(u.query).get("v") or [""])[0]
    return ""


def fetch_transcript(vid):
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
    except ImportError as e:
        raise LLMError("Thiếu thư viện youtube-transcript-api") from e
    langs = ["nl", "nl-NL", "en", "en-US", "en-GB", "vi"]
    proxy = os.environ.get("YT_PROXY")
    try:
        if hasattr(YouTubeTranscriptApi, "get_transcript"):  # old API (<1.0)
            kw = {"proxies": {"http": proxy, "https": proxy}} if proxy else {}
            items = YouTubeTranscriptApi.get_transcript(vid, languages=langs, **kw)
            return " ".join(i["text"] for i in items)
        if proxy:
            from youtube_transcript_api.proxies import GenericProxyConfig

            api = YouTubeTranscriptApi(proxy_config=GenericProxyConfig(http_url=proxy, https_url=proxy))
        else:
            api = YouTubeTranscriptApi()
        return " ".join(s.text for s in api.fetch(vid, languages=langs))
    except Exception as e:  # noqa: BLE001
        raise LLMError(
            "Không lấy được phụ đề YouTube tự động (YouTube thường chặn IP của server cloud). "
            "Bạn hãy mở video → '…' → 'Hiện bản ghi âm' rồi dán transcript vào ô bên dưới. Chi tiết: " + str(e)[:150]
        ) from e


def yt_title(url):
    try:
        r = requests.get("https://www.youtube.com/oembed", params={"url": url, "format": "json"}, timeout=10)
        return r.json().get("title", "")
    except Exception:  # noqa: BLE001
        return ""


def assemble(title, parts, lang, jid):
    prog(jid, "Đang viết phần tóm tắt tổng quan…")
    body = "\n\n".join(parts)
    h_sum, h_check = ("Quick summary", "Review checklist") if lang == "en" else ("Tóm tắt nhanh", "Checklist ôn tập")
    summary, size = "", 7000   # Vietnamese text uses many tokens: ~7,000 characters fit the free tier
    while not summary:
        try:
            summary = llm([
                {"role": "system", "content": f"You are a Dutch teacher. Write in {LANGS.get(lang,'Vietnamese')}."},
                {"role": "user", "content": "Based on these detailed Dutch grammar notes, write a short Markdown "
                 f"overview: '## {h_sum}' (5-8 bullets of the key points) and '## {h_check}' (5 self-test "
                 "questions). Do not repeat the full notes.\n\n" + body[:size]}], temperature=0.2, max_tokens=1200)
        except InputTooLarge:
            if size <= 1500:
                raise
            size //= 2
    return f"# {title}\n\n{summary}\n\n---\n\n{body}\n"


def job_youtube(jid, url, transcript, lang):
    title = yt_title(url) if url else ""
    if not transcript:
        vid = yt_id(url)
        if not vid:
            raise LLMError("Link YouTube không hợp lệ")
        prog(jid, "Đang lấy phụ đề video…")
        transcript = fetch_transcript(vid)
    chunks = chunk_text(re.sub(r"\s+", " ", transcript).replace(". ", ".\n\n"), 4500)[:20]
    parts = []
    for i, c in enumerate(chunks, 1):
        prog(jid, f"Đang tạo note phần {i}/{len(chunks)}…")
        parts.append(f"## {'Part' if lang == 'en' else 'Phần'} {i}\n\n" + notes_for_chunk(lang, "video transcript", title, c))
    title = title or "Ghi chú ngữ pháp từ video"
    md = assemble(title, parts, lang, jid)
    nid = x("INSERT INTO notes(title,source,md,created) VALUES(?,?,?,?)", (title, url or "transcript", md, time.time()))
    return {"note_id": nid}


CHAPTER_RE = re.compile(r"^\s*(?:#+\s*)?(hoofdstuk|chapter|les|lesson|thema|unit|week|lektion|bài)\s*\d+.*$", re.I | re.M)


def split_chapters(text):
    ms = list(CHAPTER_RE.finditer(text))
    if len(ms) >= 2:
        segs = []
        for i, m in enumerate(ms):
            end = ms[i + 1].start() if i + 1 < len(ms) else len(text)
            body = text[m.end():end].strip()
            if len(body) > 150:
                segs.append((m.group(0).strip(), body))
        if len(segs) >= 2:
            return segs
    chunks = chunk_text(text, 7000)
    return [(f"Phần {i}", c) for i, c in enumerate(chunks, 1)]


def job_book(jid, doc_id, lang, focus):
    d = q("SELECT name,text FROM docs WHERE id=?", (int(doc_id),), one=True)
    if not d:
        raise LLMError("Không tìm thấy tài liệu")
    all_segs = split_chapters(d["text"])
    segs = all_segs[:40]
    if len(all_segs) > 40:
        add_note(jid, f"Sách có {len(all_segs)} phần: chỉ note 40 phần đầu.")
    parts, t0 = [], time.time()
    for i, (title, body) in enumerate(segs, 1):
        eta = ""
        if i > 1:  # average time per finished chapter -> remaining estimate
            left = (time.time() - t0) / (i - 1) * (len(segs) - i + 1)
            eta = f" · còn khoảng {max(1, round(left / 60))} phút" if left >= 60 else f" · còn khoảng {int(left)} giây"
        prog(jid, f"Đang note chương {i}/{len(segs)}: {title[:50]}{eta}")
        subs = chunk_text(body, 5000)[:6]
        sec = [notes_for_chunk(lang, "textbook chapter", f"{d['name']} - {title}"
                               + (f" (focus: {focus})" if focus else ""), s) for s in subs]
        parts.append(f"## {title}\n\n" + "\n\n".join(sec))
    title = f"Ghi chú ngữ pháp - {d['name']}"
    md = assemble(title, parts, lang, jid)
    nid = x("INSERT INTO notes(title,source,md,created) VALUES(?,?,?,?)", (title, d["name"], md, time.time()))
    return {"note_id": nid, "chapters": len(segs)}


@app.post("/api/grammar/youtube")
def grammar_youtube():
    j = request.json or {}
    if not (j.get("url") or j.get("transcript")):
        return jsonify(error="Cần link YouTube hoặc transcript"), 400
    return jsonify(job=start_job(job_youtube, j.get("url", ""), j.get("transcript", ""), j.get("lang", "vi")))


@app.post("/api/grammar/book")
def grammar_book():
    j = request.json or {}
    if not j.get("doc_id"):
        return jsonify(error="Chọn tài liệu"), 400
    return jsonify(job=start_job(job_book, j["doc_id"], j.get("lang", "vi"), j.get("focus", "")))


@app.get("/api/notes")
def notes_list():
    return jsonify(q("SELECT id,title,source,created FROM notes ORDER BY id DESC"))


@app.get("/api/notes/<int:nid>")
def notes_get(nid):
    n = q("SELECT * FROM notes WHERE id=?", (nid,), one=True)
    return jsonify(n) if n else (jsonify(error="not found"), 404)


def job_note_vocab(jid, nid, deck_id):
    n = q("SELECT title,md FROM notes WHERE id=?", (nid,), one=True)
    if not n:
        raise LLMError("Không tìm thấy note")
    items = extract_vocab_from_text(n["md"], jid)
    if not items:
        raise LLMError("Không tìm thấy từ vựng nào trong note này.")
    if deck_id and q("SELECT id FROM decks WHERE id=?", (deck_id,), one=True):
        have = {r["nl"].lower() for r in q("SELECT nl FROM cards WHERE deck_id=?", (deck_id,))}
    else:
        deck_id, have = x("INSERT INTO decks(name,created) VALUES(?,?)", (n["title"][:80], time.time())), set()
    added = 0
    for it in items:
        if it["nl"].lower() in have:
            continue  # already in this deck
        have.add(it["nl"].lower())
        x("INSERT INTO cards(deck_id,nl,en,example,created) VALUES(?,?,?,?,?)",
          (deck_id, it["nl"], it["en"], it.get("example") or "", time.time()))
        added += 1
    return {"deck_id": deck_id, "added": added, "skipped": len(items) - added,
            "notes": JOBS.get(jid, {}).get("notes", [])}


@app.post("/api/notes/<int:nid>/vocab")
def notes_vocab(nid):
    """Turn the vocabulary of a grammar note into flashcards (new deck, or an existing one)."""
    if not q("SELECT id FROM notes WHERE id=?", (nid,), one=True):
        return jsonify(error="not found"), 404
    deck_id = to_int((request.get_json(silent=True) or {}).get("deck_id"), 0, 0, 10 ** 9)
    return jsonify(job=start_job(job_note_vocab, nid, deck_id))


@app.delete("/api/notes/<int:nid>")
def notes_del(nid):
    x("DELETE FROM notes WHERE id=?", (nid,))
    return jsonify(ok=True)


def md_to_docx(md, title):
    import docx

    d = docx.Document()

    def add_runs(par, text):
        for i, seg in enumerate(re.split(r"\*\*", text)):
            r = par.add_run(seg.replace("`", ""))
            r.bold = i % 2 == 1

    lines = md.splitlines()
    i = 0
    while i < len(lines):
        ln = lines[i]
        m = re.match(r"^(#{1,4})\s+(.*)", ln)
        if m:
            d.add_heading(m.group(2).replace("**", ""), level=min(len(m.group(1)), 4) - 1 if len(m.group(1)) > 1 else 0)
        elif ln.strip().startswith("|"):
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
                    rows.append(cells)
                i += 1
            i -= 1
            if rows:
                t = d.add_table(rows=len(rows), cols=max(len(r) for r in rows))
                t.style = "Table Grid"
                for ri, r in enumerate(rows):
                    for ci, c in enumerate(r):
                        t.cell(ri, ci).text = c.replace("**", "")
        elif re.match(r"^\s*[-*]\s+", ln):
            add_runs(d.add_paragraph(style="List Bullet"), re.sub(r"^\s*[-*]\s+", "", ln))
        elif re.match(r"^\s*\d+[.)]\s+", ln):
            add_runs(d.add_paragraph(style="List Number"), re.sub(r"^\s*\d+[.)]\s+", "", ln))
        elif ln.strip() == "---":
            pass
        elif ln.strip():
            add_runs(d.add_paragraph(), ln)
        i += 1
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _disposition(name, ext):
    import unicodedata
    from urllib.parse import quote

    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode() or "note"
    ascii_name = re.sub(r"[^\w\- ]+", "", ascii_name).strip() or "note"
    return f"attachment; filename=\"{ascii_name}.{ext}\"; filename*=UTF-8''{quote(name)}.{ext}"


@app.get("/api/notes/<int:nid>/download")
def notes_download(nid):
    n = q("SELECT * FROM notes WHERE id=?", (nid,), one=True)
    if not n:
        return jsonify(error="not found"), 404
    safe = re.sub(r"[^\w\- ]+", "", n["title"])[:60].strip() or "note"
    if request.args.get("fmt") == "docx":
        return Response(md_to_docx(n["md"], n["title"]),
                        mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        headers={"Content-Disposition": _disposition(safe, "docx")})
    return Response(n["md"], mimetype="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": _disposition(safe, "md")})


# --------------------------------------------------------------------------- speaking room
def speak_system(scenario, level, ctx, image_desc):
    s = (
        "You are a friendly, patient Dutch speaking partner and examiner for a learner whose CEFR level is "
        f"{level}. The learner's instruction for this session:\n\"\"\"{scenario or 'Have a casual conversation.'}\"\"\"\n\n"
        "Rules:\n- Speak Dutch at the learner's level (simple vocabulary, short turns of 1-3 sentences).\n"
        "- Ask ONE question at a time and wait for the answer. Start the session yourself.\n"
        "- If the learner role-plays or asks for an exam (e.g. past-tense story, picture description, interview), "
        "behave exactly like that role/examiner, in character.\n"
        "- Do NOT lecture or list corrections during the conversation; at most naturally rephrase a mistake correctly "
        "in your reply. A detailed review happens when the learner ends the session.\n"
        "- If the learner writes in English/Vietnamese, answer briefly in Dutch and invite them to try in Dutch.\n"
    )
    if image_desc:
        s += ("\nThe learner is looking at a picture. Hidden description (do NOT read it out; use it to ask them to "
              f"describe the picture and to ask follow-up questions):\n{image_desc}\n")
    if ctx:
        s += "\nCourse material from the learner's teacher. Align vocabulary/grammar/question styles with it:\n" + ctx
    return s


def clean_msgs(raw):
    """Keep only well-formed chat turns {role: user|assistant, content: str}."""
    return [{"role": m["role"], "content": m["content"]} for m in (raw if isinstance(raw, list) else [])
            if isinstance(m, dict) and m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str)]


@app.post("/api/speak/chat")
def speak_chat():
    j = request.get_json(silent=True) or {}
    msgs = clean_msgs(j.get("messages"))[-24:]
    ctx = retrieve(j.get("doc_ids") or [], (j.get("scenario", "") + " " + (msgs[-1]["content"] if msgs else "")), k=3, maxchars=3500)
    system = speak_system(j.get("scenario", ""), j.get("level", "A2"), ctx, j.get("image_desc", ""))
    if not msgs:
        msgs = [{"role": "user", "content": "(Start the session now.)"}]
    try:
        reply = llm([{"role": "system", "content": system}] + msgs, temperature=0.7, max_tokens=500)
    except LLMError as e:
        return jsonify(error=str(e)), 502
    return jsonify(reply=reply.strip())


@app.post("/api/speak/describe_image")
def describe_image():
    img = (request.json or {}).get("image", "")
    if not img.startswith("data:image"):
        return jsonify(error="Ảnh không hợp lệ"), 400
    try:
        text = llm([{"role": "user", "content": [
            {"type": "text", "text": "Describe this picture in detail for a Dutch language exam examiner: people, "
             "actions, objects, setting, colours, mood. 120-180 words, in English."},
            {"type": "image_url", "image_url": {"url": img}}]}], temperature=0.2, max_tokens=500,
            model=LLM_VISION_MODEL)
    except LLMError as e:
        return jsonify(error=str(e)), 502
    return jsonify(description=text)


@app.post("/api/speak/feedback")
def speak_feedback():
    j = request.get_json(silent=True) or {}
    msgs = clean_msgs(j.get("messages"))
    if not any(m["role"] == "user" for m in msgs):
        return jsonify(error="Chưa có câu trả lời nào của bạn để chấm."), 400
    transcript = "\n".join(("LEARNER: " if m["role"] == "user" else "EXAMINER: ") + m["content"] for m in msgs)
    transcript = transcript[-9000:]  # keep the latest part of very long sessions (token limit)
    lang = LANGS.get(j.get("lang", "vi"), "Vietnamese")
    msg = [
        {"role": "system", "content": "You are a strict but kind Dutch examiner and teacher. Return ONLY JSON."},
        {"role": "user", "content": (
            f"Learner CEFR target level: {j.get('level','A2')}. Scenario: {j.get('scenario','')}\n\n"
            "Review ONLY the LEARNER's lines in this speaking session (they may be speech-to-text, so ignore "
            "punctuation/capitalisation). Write the review in " + lang + " (Dutch examples stay Dutch). JSON:\n"
            "{\"markdown\": \"...\", \"drills\": [{\"nl\":\"\",\"tip\":\"\"}]}\n"
            "'markdown' must contain these sections: '## Đánh giá tổng quan' (estimated CEFR level + score /10 for "
            "grammar, vocabulary, fluency/coherence, task completion), '## Điểm tốt', '## Lỗi cần sửa' (a table: "
            "what you said | correction | why/rule — quote the learner's real sentences), '## Từ vựng nâng cấp', "
            "'## Phiên bản trả lời tốt hơn' (rewrite 2-3 of the learner's answers at their level), '## Kế hoạch tập lại'. "
            "'drills' = 5 short Dutch sentences the learner should say out loud again (corrected versions of their own "
            "mistakes), each with a short pronunciation/grammar tip.\n\nSESSION:\n" + transcript)},
    ]
    try:
        data = parse_json(llm(msg, temperature=0.3, json_mode=True, max_tokens=3500))
    except LLMError as e:
        return jsonify(error=str(e)), 502
    drills = [d for d in data.get("drills") or [] if isinstance(d, dict) and d.get("nl")]
    return jsonify(markdown=str(data.get("markdown") or ""), drills=drills)


# --------------------------------------------------------------------------- text to speech (natural Dutch voices)
# Microsoft neural voices via edge-tts (free, no key). Female NL voices first; the browser voice is the fallback.
TTS_VOICES = {
    "nl-NL-FennaNeural": "Fenna (nữ, Hà Lan)",
    "nl-NL-ColetteNeural": "Colette (nữ, Hà Lan)",
    "nl-BE-DenaNeural": "Dena (nữ, Bỉ/Vlaams)",
    "nl-NL-MaartenNeural": "Maarten (nam, Hà Lan)",
}
TTS_DEFAULT = "nl-NL-FennaNeural"
TTS_DIR = os.path.join(DATA_DIR, "tts")
os.makedirs(TTS_DIR, exist_ok=True)


@app.get("/api/tts/voices")
def tts_voices():
    return jsonify(default=TTS_DEFAULT, voices=[{"id": k, "name": v} for k, v in TTS_VOICES.items()])


@app.get("/api/tts")
def tts():
    text = re.sub(r"\s+", " ", request.args.get("t", "")).strip()[:1500]
    if not text:
        return jsonify(error="Thiếu text"), 400
    voice = request.args.get("v", TTS_DEFAULT)
    if voice not in TTS_VOICES:
        voice = TTS_DEFAULT
    pct = to_int(request.args.get("r"), 0, -50, 50)  # speed in percent, e.g. -10 = 10% slower
    rate = f"{pct:+d}%"
    key = hashlib.sha256(f"{voice}|{rate}|{text}".encode()).hexdigest()[:32]
    path = os.path.join(TTS_DIR, key + ".mp3")
    if not os.path.isfile(path):
        try:
            import edge_tts

            tmp = path + f".{uuid.uuid4().hex[:6]}.part"
            asyncio.run(edge_tts.Communicate(text, voice, rate=rate).save(tmp))
            os.replace(tmp, path)
        except Exception as e:  # noqa: BLE001
            return jsonify(error=f"TTS lỗi: {str(e)[:200]}"), 502
    r = send_file(path, mimetype="audio/mpeg", max_age=86400)
    return r


# --------------------------------------------------------------------------- misc
@app.get("/healthz")
def healthz():
    return jsonify(ok=True, llm=bool(LLM_KEY))


@app.get("/api/status")
def status():
    return jsonify(llm=bool(LLM_KEY), model=active_model(LLM_MODEL))


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


if __name__ == "__main__":
    # `python app.py` = same as: uvicorn asgi:asgi_app --reload
    import uvicorn

    uvicorn.run("asgi:asgi_app", host="127.0.0.1", port=int(os.environ.get("PORT", 5000)),
                reload=True, reload_excludes=[".venv", "data"])
