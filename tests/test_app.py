"""API tests. The LLM is mocked, so they run offline and need no GROQ_API_KEY."""
import importlib
import io
import json
import os
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


@pytest.fixture()
def mod(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    import app as m
    m = importlib.reload(m)
    return m


@pytest.fixture()
def client(mod):
    return mod.app.test_client()


def fake_llm(reply):
    def _f(messages, **kw):
        return reply if isinstance(reply, str) else json.dumps(reply)
    return _f


def wait_job(client, jid, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/jobs/{jid}").get_json()
        if j["status"] != "running":
            return j
        time.sleep(0.05)
    raise AssertionError("job timed out")


# ------------------------------------------------------------------ basics
def test_no_hardcoded_key():
    src = open(os.path.join(ROOT, "app.py"), encoding="utf-8").read()
    assert "gsk_" not in src, "API key must come from the environment, never from source"


def test_health_and_index(client):
    assert client.get("/healthz").get_json()["ok"] is True
    r = client.get("/")
    assert r.status_code == 200 and b"Leer Nederlands" in r.data
    for f in ("/app.js", "/style.css", "/mascot.js"):
        assert client.get(f).status_code == 200


def test_password(mod, monkeypatch):
    monkeypatch.setattr(mod, "APP_PASSWORD", "s3cret")
    c = mod.app.test_client()
    assert c.get("/api/decks").status_code == 401
    assert c.get("/healthz").status_code == 200
    import base64
    h = {"Authorization": "Basic " + base64.b64encode(b"x:s3cret").decode()}
    assert c.get("/api/decks", headers=h).status_code == 200
    bad = {"Authorization": "Basic " + base64.b64encode(b"x:nope").decode()}
    assert c.get("/api/decks", headers=bad).status_code == 401


# ------------------------------------------------------------------ decks & cards
def test_deck_card_crud(client):
    did = client.post("/api/decks", json={"name": "Test"}).get_json()["id"]
    r = client.post(f"/api/decks/{did}/cards", json={"cards": [{"nl": "het huis", "en": "house"},
                                                               {"nl": "", "en": "x"}, "garbage"]})
    assert r.get_json()["added"] == 1
    cid = r.get_json()["ids"][0]
    client.post(f"/api/cards/{cid}/progress", json={"known": True})
    client.post(f"/api/cards/{cid}/progress", json={"known": True})
    decks = client.get("/api/decks").get_json()
    assert decks[0]["n"] == 1 and decks[0]["known"] == 1
    client.put(f"/api/cards/{cid}", json={"nl": "de fiets", "en": "bike", "example": "Ik fiets."})
    d = client.get(f"/api/decks/{did}").get_json()
    assert d["cards"][0]["nl"] == "de fiets" and d["cards"][0]["box"] == 2
    client.post(f"/api/decks/{did}/reset")
    assert client.get(f"/api/decks/{did}").get_json()["cards"][0]["box"] == 0
    client.patch(f"/api/decks/{did}", json={"name": "Renamed"})
    assert client.get(f"/api/decks/{did}").get_json()["name"] == "Renamed"
    client.delete(f"/api/cards/{cid}")
    client.delete(f"/api/decks/{did}")
    assert client.get(f"/api/decks/{did}").status_code == 404


def test_add_cards_to_missing_deck(client):
    assert client.post("/api/decks/999/cards", json={"nl": "a", "en": "b"}).status_code == 404


# ------------------------------------------------------------------ library
def test_library(client):
    lib = client.get("/api/library").get_json()
    lvl = next(iter(lib)); topic = next(iter(lib[lvl]))
    r = client.post("/api/library/add", json={"level": lvl, "topic": topic}).get_json()
    assert r["added"] == len(lib[lvl][topic])
    assert client.post("/api/library/add", json={"level": "Z9", "topic": "x"}).status_code == 404


def test_library_generate_bad_n_and_filters(client, mod, monkeypatch):
    monkeypatch.setattr(mod, "llm", fake_llm({"items": [{"nl": "de kat", "en": "cat"}, {"nl": "", "en": "x"}, 5]}))
    r = client.post("/api/library/generate", json={"level": "A1", "topic": "dieren", "n": "abc"})
    assert r.status_code == 200 and r.get_json()["added"] == 1


# ------------------------------------------------------------------ import / translate
def test_import_pairs_no_llm(client):
    text = "huis = house\nfiets = bike\nbrood = bread\nkat = cat"
    jid = client.post("/api/vocab/import", json={"text": text, "deck_name": "P"}).get_json()["job"]
    j = wait_job(client, jid)
    assert j["status"] == "done" and j["result"]["added"] == 4


def test_import_word_list_with_bad_llm_items(client, mod, monkeypatch):
    monkeypatch.setattr(mod, "llm", fake_llm({"items": [{"nl": "de hond", "en": "dog", "example": None},
                                                         {"nl": 3, "en": "x"}, "junk"]}))
    jid = client.post("/api/vocab/import", json={"text": "hond\nkat\nmuis"}).get_json()["job"]
    j = wait_job(client, jid)
    assert j["status"] == "done" and j["result"]["added"] == 1


def test_translate_validation(client, mod, monkeypatch):
    assert client.post("/api/translate", json={"words": [1, None, " "]}).status_code == 400
    monkeypatch.setattr(mod, "llm", fake_llm({"items": [{"nl": "het boek", "en": "book", "example": "Ik lees."}]}))
    r = client.post("/api/translate", json={"words": ["boek"]}).get_json()
    assert r["items"][0]["en"] == "book"


def test_parse_pairs():
    import app as m
    pairs, singles = m.parse_pairs("a = b\nc\td\nlonely")
    assert pairs == [["a", "b"], ["c", "d"]] and singles == ["lonely"]


# ------------------------------------------------------------------ docs + exam
def test_docs_and_exam(client, mod, monkeypatch):
    r = client.post("/api/docs/upload", data={"file": (io.BytesIO(("Hoofdstuk 1\n" + "Ik ben, jij bent. " * 20).encode()), "les.txt")},
                    content_type="multipart/form-data")
    did = r.get_json()["id"]
    assert client.get(f"/api/docs/{did}").get_json()["name"] == "les.txt"
    monkeypatch.setattr(mod, "llm", fake_llm({"questions": [
        {"type": "mcq", "q": "Ik ___ student.", "options": ["ben", "bent", "is"], "answer": "ben"},
        {"type": "mcq", "q": "Jij ___", "options": ["ben", "bent"], "answer": "B"},
        {"type": "mcq", "q": "broken", "options": ["a", "b"], "answer": 9},
        {"type": "fill", "q": "Wij ___ thuis.", "answer": "zijn"},
        {"q": ""}, "junk"]}))
    qs = client.post("/api/exam", json={"doc_ids": [did], "n": "x"}).get_json()["questions"]
    assert [q["answer"] for q in qs] == [0, 1, "zijn"]
    assert client.post("/api/exam", json={"doc_ids": []}).status_code == 400
    assert client.post("/api/exam", json={"doc_ids": ["abc"]}).status_code == 400
    client.delete(f"/api/docs/{did}")
    assert client.get(f"/api/docs/{did}").status_code == 404


def test_upload_empty_file(client):
    r = client.post("/api/docs/upload", data={"file": (io.BytesIO(b"hi"), "x.txt")}, content_type="multipart/form-data")
    assert r.status_code == 400


# ------------------------------------------------------------------ grammar notes
def test_grammar_transcript_and_download(client, mod, monkeypatch):
    monkeypatch.setattr(mod, "llm", fake_llm("### De werkwoorden\n- **zijn** = to be\n\n| a | b |\n|---|---|\n| 1 | 2 |"))
    jid = client.post("/api/grammar/youtube", json={"transcript": "Vandaag leren we zijn. Ik ben. Jij bent."}).get_json()["job"]
    j = wait_job(client, jid)
    assert j["status"] == "done", j
    nid = j["result"]["note_id"]
    assert client.get(f"/api/notes/{nid}").status_code == 200
    md = client.get(f"/api/notes/{nid}/download")
    assert md.status_code == 200 and "attachment" in md.headers["Content-Disposition"]
    dx = client.get(f"/api/notes/{nid}/download?fmt=docx")
    assert dx.status_code == 200 and dx.data[:2] == b"PK"
    client.delete(f"/api/notes/{nid}")
    assert client.get(f"/api/notes/{nid}").status_code == 404


def test_yt_id():
    import app as m
    assert m.yt_id("https://www.youtube.com/watch?v=abc123") == "abc123"
    assert m.yt_id("https://youtu.be/xyz?t=3") == "xyz"
    assert m.yt_id("https://www.youtube.com/shorts/sss") == "sss"
    assert m.yt_id("https://example.com") == ""


# ------------------------------------------------------------------ speaking
def test_speak(client, mod, monkeypatch):
    monkeypatch.setattr(mod, "llm", fake_llm("Hallo! Hoe gaat het?"))
    r = client.post("/api/speak/chat", json={"messages": [{"role": "user", "content": "hoi"}, {"role": "x"}, "junk"]})
    assert r.get_json()["reply"] == "Hallo! Hoe gaat het?"
    assert client.post("/api/speak/feedback", json={"messages": []}).status_code == 400
    monkeypatch.setattr(mod, "llm", fake_llm({"markdown": "## ok", "drills": [{"nl": "Ik ben moe."}, "junk", {"tip": "x"}]}))
    r = client.post("/api/speak/feedback", json={"messages": [{"role": "user", "content": "ik ben moe"}]}).get_json()
    assert r["markdown"] == "## ok" and len(r["drills"]) == 1
    assert client.post("/api/speak/describe_image", json={"image": "nope"}).status_code == 400


def test_llm_missing_key(client, mod, monkeypatch):
    monkeypatch.setattr(mod, "LLM_KEY", "")
    r = client.post("/api/speak/chat", json={"messages": []})
    assert r.status_code == 502 and "GROQ_API_KEY" in r.get_json()["error"]


def test_asgi_entrypoint_imports():
    import asgi
    assert callable(asgi.asgi_app)


# ------------------------------------------------------------------ text to speech
def test_tts(client, monkeypatch):
    import types
    calls = []

    class FakeComm:
        def __init__(self, text, voice, rate):
            calls.append((text, voice, rate))

        async def save(self, path):
            open(path, "wb").write(b"ID3fake-mp3")

    monkeypatch.setitem(sys.modules, "edge_tts", types.SimpleNamespace(Communicate=FakeComm))
    v = client.get("/api/tts/voices").get_json()
    assert v["default"] == "nl-NL-FennaNeural" and any(x["id"] == "nl-NL-ColetteNeural" for x in v["voices"])
    r = client.get("/api/tts?t=Goedemorgen&r=-10")
    assert r.status_code == 200 and r.mimetype == "audio/mpeg" and r.data.startswith(b"ID3")
    assert calls == [("Goedemorgen", "nl-NL-FennaNeural", "-10%")]
    client.get("/api/tts?t=Goedemorgen&r=-10")  # cached: no second synthesis
    assert len(calls) == 1
    client.get("/api/tts?t=Hoi&v=evil-voice&r=999")  # unknown voice -> default, rate clamped
    assert calls[-1] == ("Hoi", "nl-NL-FennaNeural", "+50%")
    assert client.get("/api/tts?t=").status_code == 400


# ------------------------------------------------------------------ example sentences
def test_deck_examples(client, mod, monkeypatch):
    did = client.post("/api/decks", json={"name": "A1 · Eten"}).get_json()["id"]
    client.post(f"/api/decks/{did}/cards", json={"cards": [
        {"nl": "de giraf", "en": "giraffe"}, {"nl": "de olifant", "en": "elephant", "example": "Oud voorbeeld."}]})
    prompts = []

    def fake(messages, **kw):
        prompts.append(messages[-1]["content"])
        return json.dumps({"items": [{"i": 1, "example": "Ik zie een giraf in de dierentuin."},
                                     {"i": 2, "example": "Wil je melk in je koffie?"}, {"i": 99, "example": "x"}, "junk"]})
    monkeypatch.setattr(mod, "llm", fake)
    j = wait_job(client, client.post(f"/api/decks/{did}/examples", json={"level": "A1"}).get_json()["job"])
    assert j["status"] == "done" and j["result"]["updated"] == 1  # only the empty card is filled
    assert "Level A1" in prompts[0] and "de giraf" in prompts[0] and "de olifant" not in prompts[0]
    ex = {c["nl"]: c["example"] for c in client.get(f"/api/decks/{did}").get_json()["cards"]}
    assert ex == {"de giraf": "Ik zie een giraf in de dierentuin.", "de olifant": "Oud voorbeeld."}
    j = wait_job(client, client.post(f"/api/decks/{did}/examples", json={"overwrite": True}).get_json()["job"])
    assert j["result"]["updated"] == 2
    assert client.post("/api/decks/999/examples", json={}).status_code == 404


def test_library_has_examples_for_every_word(client):
    lib = client.get("/api/library").get_json()
    words = [w for lvl in lib.values() for t in lvl.values() for w in t]
    assert len(words) > 200 and all(w["example"].strip() for w in words)
    r = client.post("/api/library/add", json={"level": "A1", "topic": "Eten & drinken"}).get_json()
    cards = client.get(f"/api/decks/{r['deck_id']}").get_json()["cards"]
    assert all(c["example"] for c in cards)


def test_old_library_decks_are_backfilled_without_ai(client, mod, monkeypatch):
    did = client.post("/api/decks", json={"name": "A1 · Begroetingen"}).get_json()["id"]
    client.post(f"/api/decks/{did}/cards", json={"cards": [{"nl": "hallo", "en": "hello"}, {"nl": "de kat", "en": "cat"}]})
    mod.backfill_library_examples()  # runs at startup
    ex = {c["nl"]: c["example"] for c in client.get(f"/api/decks/{did}").get_json()["cards"]}
    assert ex["hallo"] == "Hallo, hoe gaat het met je?" and ex["de kat"] == ""
    # the button: built-in sentences need no AI; only unknown words go to the AI, with the deck topic
    prompts = []
    monkeypatch.setattr(mod, "llm", lambda m, **kw: prompts.append(m[-1]["content"]) or json.dumps({"items": [{"i": 1, "example": "De kat slaapt op de bank."}]}))
    j = wait_job(client, client.post(f"/api/decks/{did}/examples", json={}).get_json()["job"])
    assert j["status"] == "done" and j["result"]["updated"] == 1
    assert "Begroetingen" in prompts[0] and "hallo" not in prompts[0]


def test_set_box_directly(client):
    did = client.post("/api/decks", json={"name": "B"}).get_json()["id"]
    cid = client.post(f"/api/decks/{did}/cards", json={"nl": "de kat", "en": "cat"}).get_json()["ids"][0]
    assert client.post(f"/api/cards/{cid}/box", json={"box": 3}).get_json()["box"] == 3
    assert client.post(f"/api/cards/{cid}/box", json={"box": 99}).get_json()["box"] == 5
    assert client.post(f"/api/cards/{cid}/box", json={"box": "x"}).get_json()["box"] == 0
    assert client.get(f"/api/decks/{did}").get_json()["cards"][0]["box"] == 0


def test_import_limit_notes(client, mod, monkeypatch):
    monkeypatch.setattr(mod, "llm", fake_llm({"items": [{"nl": "de taal", "en": "language"}]}))
    words = "\n".join(f"woord{i}" for i in range(350))
    j = wait_job(client, client.post("/api/vocab/import", json={"text": words}).get_json()["job"])
    assert j["status"] == "done" and any("300" in n for n in j["result"]["notes"])
    long_text = ("Dit is een lange zin over het leven in Nederland en de taal. " * 60 + "\n\n") * 10
    j = wait_job(client, client.post("/api/vocab/import", json={"text": long_text}).get_json()["job"])
    assert j["status"] == "done" and any("chỉ đọc" in n for n in j["result"]["notes"])
    j = wait_job(client, client.post("/api/vocab/import", json={"text": "a = b\nc = d\ne = f"}).get_json()["job"])
    assert j["result"]["notes"] == []


def test_llm_switches_when_model_retired(mod, monkeypatch):
    class R:
        def __init__(self, code, data):
            self.status_code, self._d = code, data
            self.text = json.dumps(data)
            self.ok = code < 400

        def json(self):
            return self._d

    sent = []

    def post(url, headers=None, json=None, timeout=None):
        sent.append(json)
        if json["model"] == "old-model":
            return R(404, {"error": {"message": "The model `old-model` does not exist", "code": "model_not_found"}})
        return R(200, {"choices": [{"message": {"content": "Hallo!"}}]})

    monkeypatch.setattr(mod.requests, "post", post)
    monkeypatch.setattr(mod.requests, "get", lambda *a, **k: R(200, {"data": [{"id": "qwen/qwen3.8-27b"}, {"id": "openai/gpt-oss-120b"}]}))
    monkeypatch.setattr(mod, "LLM_MODEL", "old-model")
    monkeypatch.setattr(mod, "_MODEL_SWAP", {})
    assert mod.llm([{"role": "user", "content": "hoi"}]) == "Hallo!"
    assert sent[-1]["model"] == "openai/gpt-oss-120b" and sent[-1]["reasoning_effort"] == "low"
    assert mod.active_model("old-model") == "openai/gpt-oss-120b"
    n = len(sent)
    mod.llm([{"role": "user", "content": "nog eens"}])   # remembered: no second failing call
    assert len(sent) == n + 1


# ------------------------------------------------------------------ OCR + note -> vocab
def _image_only_pdf():
    import pymupdf

    img = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60, 60), False)
    img.set_rect(img.irect, (255, 200, 220))
    doc = pymupdf.open()
    for _ in range(2):
        doc.new_page().insert_image(pymupdf.Rect(50, 50, 300, 300), pixmap=img)
    text_page = doc.new_page()
    text_page.insert_text((72, 72), "Hoofdstuk 3: het werkwoord zijn in de tegenwoordige tijd")
    return doc.tobytes()


def types_ns(d):
    import types
    return types.SimpleNamespace(**d)


def test_retry_after_parsing(mod):
    class R:
        def __init__(self, h, t):
            self.headers, self.text = h, t
    assert mod.retry_after(R({"retry-after": "7"}, "")) == 7
    assert mod.retry_after(R({}, "Please try again in 1m2.5s.")) == 62.5
    assert mod.retry_after(R({}, "Please try again in 450ms.")) == 0.45
    assert mod.retry_after(R({}, "nothing")) is None


def test_image_pdf_is_ocrd(client, mod, monkeypatch):
    seen = []
    monkeypatch.setattr(mod, "ocr_image", lambda jpeg: seen.append(jpeg[:2]) or "Les 1: ik ben, jij bent, hij is.")
    r = client.post("/api/docs/upload", data={"file": (io.BytesIO(_image_only_pdf()), "print.pdf")},
                    content_type="multipart/form-data")
    assert r.status_code == 200 and r.get_json()["ocr_pages"] == 2   # image pages -> background job
    j = wait_job(client, r.get_json()["job"])
    assert j["status"] == "done", j
    r = types_ns(j["result"])
    assert len(seen) == 2 and all(s == b"\xff\xd8" for s in seen)  # only the 2 image pages, sent as JPEG
    prev = client.get(f"/api/docs/{r.id}").get_json()["preview"]
    assert "ik ben, jij bent" in prev and "Hoofdstuk 3" in prev


def test_image_pdf_without_key_explains(client, mod, monkeypatch):
    monkeypatch.setattr(mod, "LLM_KEY", "")
    r = client.post("/api/docs/upload", data={"file": (io.BytesIO(_image_only_pdf()), "print.pdf")},
                    content_type="multipart/form-data")
    assert r.status_code == 400 and "GROQ_API_KEY" in r.get_json()["error"]


def test_note_vocab_to_new_and_existing_deck(client, mod, monkeypatch):
    nid = mod.x("INSERT INTO notes(title,source,md,created) VALUES(?,?,?,?)",
                ("Easy Dutch 1", "yt", "## Woorden\n| hallo | hello |\n| de naam | name |", time.time()))
    monkeypatch.setattr(mod, "llm", fake_llm({"items": [{"nl": "hallo", "en": "hello", "example": "Hallo!"},
                                                         {"nl": "de naam", "en": "name", "example": "Wat is je naam?"}]}))
    j = wait_job(client, client.post(f"/api/notes/{nid}/vocab", json={}).get_json()["job"])
    assert j["status"] == "done" and j["result"]["added"] == 2
    did = j["result"]["deck_id"]
    assert client.get(f"/api/decks/{did}").get_json()["name"] == "Easy Dutch 1"
    j = wait_job(client, client.post(f"/api/notes/{nid}/vocab", json={"deck_id": did}).get_json()["job"])
    assert j["result"]["added"] == 0 and j["result"]["skipped"] == 2   # no duplicates in the same deck
    assert client.post("/api/notes/999/vocab", json={}).status_code == 404


def test_extraction_drops_invented_words_and_fixes_articles(client, mod, monkeypatch):
    text = "Ik heb geen tijd. Wil je koffie? De koffie is warm. Pas op!"
    monkeypatch.setattr(mod, "llm", fake_llm({"items": [
        {"nl": "tijd", "en": "time (de)", "example": "Ik heb geen tijd."},     # article in the wrong field
        {"nl": "koffie", "en": "coffee"}, {"nl": "de koffie", "en": "coffee"},  # duplicate
        {"nl": "de tafel", "en": "table"},                                     # not in the text: invented
        {"nl": "pas op!", "en": "watch out!"}]}))
    items = mod.extract_vocab_from_text(text)
    assert [(i["nl"], i["en"]) for i in items] == [("de tijd", "time"), ("koffie", "coffee"), ("pas op!", "watch out!")]


def test_extraction_merges_verb_forms(mod, monkeypatch):
    monkeypatch.setattr(mod, "llm", fake_llm({"items": [
        {"nl": "begrijp", "en": "to understand"}, {"nl": "begrijpen", "en": "understand"},
        {"nl": "de man", "en": "man"}, {"nl": "de vrouw", "en": "woman"}]}))
    items = mod.extract_vocab_from_text("Ik begrijp je niet. De man en de vrouw.")
    assert [i["nl"] for i in items] == ["begrijpen", "de man", "de vrouw"]


# ------------------------------------------------------------------ Groq 413: request too large for the TPM limit
class _Resp:
    def __init__(self, code, data):
        self.status_code, self._d = code, data
        self.text = json.dumps(data)
        self.headers = {}
        self.ok = code < 400

    def json(self):
        return self._d


TOO_LARGE = {"error": {"message": "Request too large for model `openai/gpt-oss-120b` on tokens per minute (TPM): "
                                  "Limit 8000, Requested 11169, please reduce your message size and try again."}}


@pytest.mark.parametrize("code", [413, 429])
def test_too_large_fails_fast_without_retries(mod, monkeypatch, code):
    calls = []
    monkeypatch.setattr(mod.requests, "post", lambda *a, **k: calls.append(1) or _Resp(code, TOO_LARGE))
    monkeypatch.setattr(mod.time, "sleep", lambda s: (_ for _ in ()).throw(AssertionError("must not wait/retry")))
    with pytest.raises(mod.InputTooLarge) as e:
        mod.llm([{"role": "user", "content": "x"}])
    assert len(calls) == 1 and "8000" in str(e.value) and "11169" in str(e.value)


def test_normal_rate_limit_still_waits_and_retries(mod, monkeypatch):
    seq = [_Resp(429, {"error": {"message": "Rate limit reached. Please try again in 1.5s."}}),
           _Resp(200, {"choices": [{"message": {"content": "ok"}}]})]
    waits = []
    monkeypatch.setattr(mod.requests, "post", lambda *a, **k: seq.pop(0))
    monkeypatch.setattr(mod.time, "sleep", waits.append)
    assert mod.llm([{"role": "user", "content": "x"}]) == "ok" and waits == [2.0]


def test_grammar_note_splits_text_that_is_too_large(mod, monkeypatch):
    sizes = []

    def fake(messages, **kw):
        n = len(messages[-1]["content"])
        sizes.append(n)
        if n > 3000:
            raise mod.InputTooLarge("too large")
        return f"notes({n})"
    monkeypatch.setattr(mod, "llm", fake)
    text = "Ik ben student. Jij bent docent. " * 300          # ~9,900 characters
    out = mod.notes_for_chunk("vi", "textbook chapter", "t", text)
    assert out.count("notes(") == 4 and all(s <= 3000 for s in sizes if f"notes({s})" in out)
    assert sum(int(x.split(")")[0]) for x in out.split("notes(")[1:]) >= len(text) - 10   # nothing lost


def test_overview_shrinks_until_it_fits(mod, monkeypatch):
    seen = []

    def fake(messages, **kw):
        seen.append(len(messages[-1]["content"]))
        if seen[-1] > 3000:
            raise mod.InputTooLarge("too large")
        return "## Tóm tắt nhanh"
    monkeypatch.setattr(mod, "llm", fake)
    jid = mod.start_job(lambda j: None)
    md = mod.assemble("T", ["x" * 20000], "vi", jid)
    assert md.startswith("# T") and "Tóm tắt nhanh" in md and len(seen) >= 2
