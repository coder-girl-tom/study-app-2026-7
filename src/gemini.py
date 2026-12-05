import io, json, os, sys, urllib.request, urllib.error

MAX_CHARS = 60000


class GeminiError(Exception):
    pass


def extract_pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    out, size = [], 0
    for page in reader.pages:
        t = (page.extract_text() or "").strip()
        if t:
            out.append(t)
            size += len(t)
        if size > MAX_CHARS:
            break
    return "\n".join(out)[:MAX_CHARS]


def extract_pdf_pages(data: bytes) -> str:
    """Text with [Page N] markers so answers can cite pages."""
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    out, size = [], 0
    for n, page in enumerate(reader.pages, 1):
        t = (page.extract_text() or "").strip()
        if t:
            out.append(f"[Page {n}]\n{t}")
            size += len(t)
        if size > MAX_CHARS:
            break
    return "\n".join(out)[:MAX_CHARS]


def generate_text(prompt: str) -> str:
    return _call(prompt, json_mode=False)


def generate_json(prompt: str):
    text = _call(prompt, json_mode=True)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        raise GeminiError("Gemini's answer wasn't usable. Please try again.")


def _http_post(url, headers, body):
    """POST and return (status, text). Cloudflare Workers use their own fetch, not urllib."""
    if sys.platform == "emscripten":
        from pyodide.ffi import run_sync
        from workers import fetch
        resp = run_sync(fetch(url, method="POST", headers=headers, body=body.decode()))
        return resp.status, run_sync(resp.text())
    req = urllib.request.Request(url, data=body, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, ""


def _call(prompt: str, json_mode: bool) -> str:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        raise GeminiError("Gemini isn't set up yet. Add GEMINI_API_KEY as a secret.")
    model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": ({"responseMimeType": "application/json", "temperature": 0.4} if json_mode
                             else {"temperature": 0.5}),
    }).encode()
    try:
        status, text = _http_post(url, {"Content-Type": "application/json", "x-goog-api-key": key}, body)
    except Exception:
        raise GeminiError("Couldn't reach Gemini. Check the connection and try again.")
    if status != 200:
        raise GeminiError(f"Gemini returned an error ({status}). Check your key and model name.")
    try:
        return json.loads(text)["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, ValueError):
        raise GeminiError("Gemini's answer wasn't usable. Please try again.")


def normalize(kind, data):
    items = data.get("items") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise GeminiError("Gemini's answer wasn't usable. Please try again.")
    clean = []
    for it in items:
        if not isinstance(it, dict):
            continue
        s = lambda k: str(it.get(k, "")).strip()
        if kind == "flashcards" and s("front") and s("back"):
            clean.append(dict(front=s("front"), back=s("back"), topic=s("topic")))
        elif kind == "mcqs":
            opts = it.get("options")
            ans = it.get("answer")
            notes = it.get("option_notes")
            notes = [str(n) for n in notes] if isinstance(notes, list) and len(notes) == 4 else []
            if s("q") and isinstance(opts, list) and len(opts) == 4 and isinstance(ans, int) and 0 <= ans < 4:
                clean.append(dict(q=s("q"), options=[str(o) for o in opts], answer=ans, option_notes=notes,
                                  hint=s("hint"), explanation=s("explanation"), topic=s("topic")))
        elif kind in ("short", "long") and s("q") and s("model_answer"):
            clean.append(dict(q=s("q"), marks=s("marks"), model_answer=s("model_answer"), topic=s("topic")))
        elif kind == "conceptual" and s("q") and s("model_answer"):
            clean.append(dict(q=s("q"), hint=s("hint"), model_answer=s("model_answer"), topic=s("topic")))
    if not clean:
        raise GeminiError("Gemini didn't return any usable questions. Please try again.")
    return clean
