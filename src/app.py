import os, sys, secrets, json, time, hmac, hashlib, calendar, datetime as dt
from urllib.parse import urlparse, unquote
from functools import wraps
from flask import (Flask, g, render_template, request, redirect, url_for,
                   session, flash, abort, Response)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix
from patterns import TRACKS, KINDS, build_prompt
import features
from markupsafe import Markup
from gemini import extract_pdf_text, generate_json, normalize, GeminiError

IS_WORKERS = sys.platform == "emscripten"  # True when running as a Cloudflare Python Worker
try:
    import sqlite3
except ImportError:  # not available on Workers, which always use Postgres
    sqlite3 = None

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
app = Flask(__name__, template_folder=os.path.join(ROOT, "templates"),
            static_folder=os.path.join(ROOT, "public", "static"), static_url_path="/static")
app.config.update(
    SECRET_KEY=os.environ.get("SECRET_KEY", "dev-only-change-me"),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=IS_WORKERS or os.environ.get("COOKIE_SECURE", "0") == "1",
    MAX_CONTENT_LENGTH=10 * 1024 * 1024,
)
_key = app.config["SECRET_KEY"]
if (_key == "dev-only-change-me" or len(_key) < 24) and not IS_WORKERS and __name__ != "__main__" and os.environ.get("ALLOW_INSECURE_DEV") != "1":
    # a known key would let anyone forge a login cookie
    raise RuntimeError("Set SECRET_KEY to a long random string (24+ characters) in the environment.")

hops = int(os.environ.get("PROXY_HOPS", "0") or 0)
if hops:  # behind Cloudflare / a host proxy: trust that many X-Forwarded-* hops
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=hops, x_host=hops)

if not IS_WORKERS:
    os.makedirs(app.instance_path, exist_ok=True)
DB_PATH = os.path.join(app.instance_path, "space.db")
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
WORKERS_ENV = None  # the Worker's bindings and secrets, set on every request when running on Cloudflare
USE_PG = IS_WORKERS or DATABASE_URL.startswith(("postgres://", "postgresql://"))


class IntegrityError(Exception):
    """A unique-constraint violation, the same for SQLite and Postgres."""


THEMES = {"brown": "Warm brown", "dusk": "Dusk", "paper": "Paper", "forest": "Forest"}
MOODS = {1: "😞", 2: "😕", 3: "😐", 4: "🙂", 5: "😄"}
QUOTES = [
    ("The unexamined life is not worth living.", "Socrates"),
    ("You have power over your mind, not outside events.", "Marcus Aurelius"),
    ("One must imagine Sisyphus happy.", "Albert Camus"),
    ("He who has a why to live can bear almost any how.", "Friedrich Nietzsche"),
    ("I think, therefore I am.", "René Descartes"),
    ("Man is condemned to be free.", "Jean-Paul Sartre"),
    ("We suffer more often in imagination than in reality.", "Seneca"),
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id {PK}, name TEXT NOT NULL, username TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL, theme TEXT NOT NULL DEFAULT 'brown',
  license_id INTEGER, session_token TEXT);
CREATE TABLE IF NOT EXISTS licenses(
  id {PK}, client_name TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
  months INTEGER NOT NULL DEFAULT 12, code_hash TEXT NOT NULL, created TEXT NOT NULL,
  activated_at TEXT, expires_at TEXT, revoked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS journal(
  id {PK}, user_id INTEGER NOT NULL, day TEXT NOT NULL,
  body TEXT NOT NULL, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS habits(
  id {PK}, user_id INTEGER NOT NULL, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS habit_checks(
  habit_id INTEGER NOT NULL, day TEXT NOT NULL, PRIMARY KEY(habit_id, day));
CREATE TABLE IF NOT EXISTS moods(
  user_id INTEGER NOT NULL, day TEXT NOT NULL, mood INTEGER NOT NULL,
  PRIMARY KEY(user_id, day));
CREATE TABLE IF NOT EXISTS papers(
  id {PK}, user_id INTEGER NOT NULL, subject TEXT NOT NULL, title TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'todo', done_on TEXT, minutes INTEGER, marks {REAL}, out_of {REAL},
  notes TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS study_sets(
  id {PK}, user_id INTEGER NOT NULL, title TEXT NOT NULL,
  track TEXT NOT NULL, subject TEXT NOT NULL, kind TEXT NOT NULL,
  payload TEXT NOT NULL, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS countdowns(
  id {PK}, user_id INTEGER NOT NULL, title TEXT NOT NULL,
  target_date TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS attempts(key TEXT NOT NULL, ts {REAL} NOT NULL);
"""
SCHEMA += features.SCHEMA_EXTRA


def _is_unique_violation(e):
    if sqlite3 is not None and isinstance(e, sqlite3.IntegrityError):
        return True
    return "23505" in str(e) or "duplicate key" in str(e).lower()


def _pg_connect():
    import pg8000.dbapi as pg
    hd = getattr(WORKERS_ENV, "HYPERDRIVE", None) if IS_WORKERS else None
    if hd is not None:  # Cloudflare Hyperdrive: it handles TLS to Neon, so no ssl here
        return pg.connect(host=hd.host, port=int(hd.port), user=hd.user, password=hd.password,
                          database=hd.database, timeout=20)
    u = urlparse(DATABASE_URL)
    kw = dict(host=u.hostname, port=u.port or 5432, user=unquote(u.username or ""),
              password=unquote(u.password or ""), database=(u.path or "/").lstrip("/"), timeout=20)
    if u.hostname not in ("localhost", "127.0.0.1"):
        kw["ssl_context"] = True  # Neon requires TLS
    return pg.connect(**kw)


class _PgCursor:
    """Gives Postgres rows the same dict-style access SQLite rows have."""

    def __init__(self, cur):
        self.cur = cur
        self.cols = [c[0] for c in (cur.description or [])]
        self.rowcount = cur.rowcount

    def _row(self, r):
        return None if r is None else dict(zip(self.cols, r))

    def fetchone(self):
        return self._row(self.cur.fetchone())

    def fetchall(self):
        return [self._row(r) for r in self.cur.fetchall()]

    def __iter__(self):
        return iter(self.fetchall())


class DB:
    """Tiny wrapper so the same SQL runs on SQLite (local) and Postgres (Neon)."""

    def __init__(self):
        if USE_PG:
            self.conn = _pg_connect()
        else:
            self.conn = sqlite3.connect(DB_PATH)
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA foreign_keys = ON")

    def execute(self, sql, params=()):
        try:
            if USE_PG:
                cur = self.conn.cursor()
                cur.execute(sql.replace("?", "%s"), tuple(params))
                return _PgCursor(cur)
            return self.conn.execute(sql, params)
        except Exception as e:
            if _is_unique_violation(e):
                raise IntegrityError(str(e)) from e
            raise

    def commit(self):
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()

    def close(self):
        self.conn.close()


def db():
    if "db" not in g:
        g.db = DB()
    return g.db


@app.teardown_appcontext
def close_db(_):
    d = g.pop("db", None)
    if d:
        try:
            d.close()
        except Exception:
            pass


def init_db():
    pk, real = ("SERIAL PRIMARY KEY", "DOUBLE PRECISION") if USE_PG else ("INTEGER PRIMARY KEY", "REAL")
    schema = SCHEMA.replace("{PK}", pk).replace("{REAL}", real)
    d = DB()
    try:
        if USE_PG:
            d.execute("SELECT pg_advisory_lock(727001)")  # several workers may start at once
            for stmt in (x.strip() for x in schema.split(";")):
                if stmt:
                    d.execute(stmt)
            d.execute("SELECT pg_advisory_unlock(727001)")
        else:
            d.conn.executescript(schema)
            for col in ("license_id INTEGER", "session_token TEXT"):  # upgrade older SQLite files
                try:
                    d.execute("ALTER TABLE users ADD COLUMN " + col)
                except sqlite3.OperationalError:
                    pass
        d.commit()
    finally:
        d.close()


if not IS_WORKERS:  # on Cloudflare, create the tables once by running schema.sql in Neon
    init_db()


def client_ip():
    if IS_WORKERS:  # Cloudflare sets this header itself, a visitor cannot fake it
        return request.headers.get("CF-Connecting-IP", "?")
    return request.remote_addr or "?"


class WorkersEnv:
    """On Cloudflare, copies the Worker's secrets into the app before each request."""
    NAMES = ("SECRET_KEY", "ADMIN_PASSWORD", "GEMINI_API_KEY", "GEMINI_MODEL")

    def __init__(self, inner):
        self.inner = inner

    def __call__(self, environ, start_response):
        global WORKERS_ENV
        env = environ.get("workers.env")
        if env is not None:
            WORKERS_ENV = env
            for n in self.NAMES:
                v = getattr(env, n, None)
                if v:
                    os.environ[n] = str(v)
            key = os.environ.get("SECRET_KEY", "")
            if len(key) < 24:
                start_response("500 Internal Server Error", [("Content-Type", "text/plain")])
                return [b"SECRET_KEY is missing or too short. Add it as a Worker secret (24+ characters)."]
            app.config["SECRET_KEY"] = key
        return self.inner(environ, start_response)


if IS_WORKERS:
    from jinja2 import DictLoader
    from templates_bundle import TEMPLATES  # Workers cannot read template files, so they ship as code
    app.jinja_env.loader = DictLoader(TEMPLATES)
    app.wsgi_app = WorkersEnv(app.wsgi_app)


def today():
    return dt.date.today().isoformat()


def login_required(view):
    @wraps(view)
    def wrapped(*a, **kw):
        if "uid" not in session:
            return redirect(url_for("login"))
        return view(*a, **kw)
    return wrapped


@app.before_request
def csrf_protect():
    if request.method == "POST":
        if request.form.get("csrf") != session.get("csrf"):
            abort(400)


@app.context_processor
def inject():
    session.setdefault("csrf", secrets.token_hex(16))
    user = None
    if "uid" in session:
        user = db().execute("SELECT * FROM users WHERE id=?", (session["uid"],)).fetchone()
        if user is None:
            session.clear()
    return dict(csrf=session["csrf"], user=user,
                csrf_input=Markup('<input type="hidden" name="csrf" value="%s">' % session["csrf"]), themes=THEMES, moods=MOODS)


# ---------- access control ----------
DEFAULT_KEY = "dev-only-change-me"
CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def add_months(d, m):
    y, mo = divmod(d.month - 1 + m, 12)
    y += d.year
    mo += 1
    return dt.date(y, mo, min(d.day, calendar.monthrange(y, mo)[1]))


def norm_code(c):
    return "".join(ch for ch in c.upper() if ch.isalnum())


def code_hash(c):
    return hmac.new(app.config["SECRET_KEY"].encode(), norm_code(c).encode(), hashlib.sha256).hexdigest()


def make_code():
    raw = "".join(secrets.choice(CODE_CHARS) for _ in range(12))
    return "-".join(raw[i:i + 4] for i in (0, 4, 8))


def too_many(key, limit=5, window=600):
    now = time.time()
    db().execute("DELETE FROM attempts WHERE ts < ?", (now - window,))
    n = db().execute("SELECT COUNT(*) AS n FROM attempts WHERE key=?", (key,)).fetchone()["n"]
    db().commit()
    return n >= limit


def note_fail(key):
    db().execute("INSERT INTO attempts(key, ts) VALUES(?,?)", (key, time.time()))
    db().commit()


def clear_fails(key):
    db().execute("DELETE FROM attempts WHERE key=?", (key,))
    db().commit()


def license_state(l):
    if l["revoked"]:
        return "revoked"
    if not l["activated_at"]:
        return "waiting"
    return "expired" if today() > l["expires_at"] else "active"


@app.before_request
def guard():
    ep = request.endpoint
    if ep is None or ep == "static" or "uid" not in session:
        return
    u = db().execute("""SELECT u.id, u.session_token, u.license_id, l.revoked, l.expires_at
                        FROM users u LEFT JOIN licenses l ON l.id = u.license_id WHERE u.id=?""",
                     (session["uid"],)).fetchone()
    if u is None or u["session_token"] != session.get("tok"):
        other_device = u is not None
        session.clear()
        if ep in ("login", "activate", "logout"):
            return
        flash("You were signed out because your account was opened on another device."
              if other_device else "Please log in again.")
        return redirect(url_for("login"))
    if u["license_id"] is not None and (u["revoked"] or today() > (u["expires_at"] or "9999-12-31")):
        if ep not in ("expired", "logout", "export"):
            return redirect(url_for("expired"))


@app.route("/register")
def register():
    return redirect(url_for("activate"))


@app.route("/activate", methods=["GET", "POST"])
def activate():
    if request.method == "POST":
        key = "activate:" + client_ip()
        if too_many(key):
            flash("Too many tries. Wait ten minutes and try again.")
            return render_template("activate.html")
        name = request.form.get("name", "").strip()[:60]
        username = request.form.get("username", "").strip().lower()
        pw = request.form.get("password", "")
        if not name or not (3 <= len(username) <= 30) or not all(c.isalnum() or c in "._" for c in username) or len(pw) < 8:
            flash("Enter your name, a username (3-30 letters or numbers) and a password of 8+ characters.")
            return render_template("activate.html")
        lic = db().execute("SELECT * FROM licenses WHERE code_hash=? AND activated_at IS NULL AND revoked=0",
                           (code_hash(request.form.get("code", "")),)).fetchone()
        if not lic:
            note_fail(key)
            flash("That code isn't valid or has already been used.")
            return render_template("activate.html")
        now = dt.date.today()
        cur = db().execute("UPDATE licenses SET activated_at=?, expires_at=? WHERE id=? AND activated_at IS NULL",
                           (now.isoformat(), add_months(now, lic["months"]).isoformat(), lic["id"]))
        if cur.rowcount != 1:
            db().rollback()
            flash("That code isn't valid or has already been used.")
            return render_template("activate.html")
        tok = secrets.token_hex(16)
        try:
            u = db().execute("INSERT INTO users(name, username, password_hash, license_id, session_token) VALUES(?,?,?,?,?) RETURNING id",
                             (name, username, generate_password_hash(pw), lic["id"], tok))
            new_uid = u.fetchone()["id"]
            db().commit()
        except IntegrityError:
            db().rollback()
            flash("That username is taken. Pick another one; your code is still unused.")
            return render_template("activate.html")
        clear_fails(key)
        session.clear()
        session["uid"], session["tok"] = new_uid, tok
        return redirect(url_for("home"))
    return render_template("activate.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        key = "login:" + client_ip()
        if too_many(key):
            flash("Too many tries. Wait ten minutes and try again.")
            return render_template("login.html")
        row = db().execute("SELECT * FROM users WHERE username=?",
                           (request.form.get("username", "").strip().lower(),)).fetchone()
        if row and check_password_hash(row["password_hash"], request.form.get("password", "")):
            tok = secrets.token_hex(16)  # a new login signs out any other device
            db().execute("UPDATE users SET session_token=? WHERE id=?", (tok, row["id"]))
            db().commit()
            clear_fails(key)
            session.clear()
            session["uid"], session["tok"] = row["id"], tok
            return redirect(url_for("home"))
        note_fail(key)
        flash("Wrong username or password.")
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/expired")
@login_required
def expired():
    l = db().execute("""SELECT l.* FROM licenses l JOIN users u ON u.license_id=l.id WHERE u.id=?""",
                     (session["uid"],)).fetchone()
    if l and license_state(l) == "active":
        return redirect(url_for("home"))
    return render_template("expired.html", revoked=bool(l and l["revoked"]))


@app.route("/export")
@login_required
def export():
    uid = session["uid"]
    q = lambda sql, *a: [dict(r) for r in db().execute(sql, a)]
    habits = q("SELECT id, name FROM habits WHERE user_id=?", uid)
    for h in habits:
        h["days_done"] = [r["day"] for r in db().execute("SELECT day FROM habit_checks WHERE habit_id=? ORDER BY day", (h["id"],))]
        del h["id"]
    sets = q("SELECT title, track, subject, kind, payload, created FROM study_sets WHERE user_id=?", uid)
    for st in sets:
        st["items"] = json.loads(st.pop("payload"))
    data = dict(
        exported_on=today(),
        journal=q("SELECT day, body, created FROM journal WHERE user_id=? ORDER BY id", uid),
        habits=habits,
        moods=q("SELECT day, mood FROM moods WHERE user_id=? ORDER BY day", uid),
        countdowns=q("SELECT title, target_date FROM countdowns WHERE user_id=?", uid),
        past_papers=q("SELECT subject, title, status, done_on, minutes, marks, out_of, notes FROM papers WHERE user_id=?", uid),
        study_sets=sets,
    )
    return Response(json.dumps(data, ensure_ascii=False, indent=2), mimetype="application/json",
                    headers={"Content-Disposition": "attachment; filename=my-space-export.json"})


# ---------- admin (only you) ----------
def admin_required(view):
    @wraps(view)
    def wrapped(*a, **kw):
        if not session.get("admin"):
            return redirect(url_for("admin_login"))
        return view(*a, **kw)
    return wrapped


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    pw = os.environ.get("ADMIN_PASSWORD", "")
    if len(pw) < 12 or app.config["SECRET_KEY"] == DEFAULT_KEY:
        return render_template("admin_login.html", disabled=True)
    if request.method == "POST":
        key = "admin:" + client_ip()
        if too_many(key):
            flash("Too many tries. Wait ten minutes and try again.")
        elif hmac.compare_digest(request.form.get("password", "").encode(), pw.encode()):
            clear_fails(key)
            session.clear()
            session["admin"] = True
            return redirect(url_for("admin"))
        else:
            note_fail(key)
            flash("Wrong password.")
    return render_template("admin_login.html", disabled=False)


@app.route("/admin/logout", methods=["POST"])
def admin_logout():
    session.clear()
    return redirect(url_for("admin_login"))


@app.route("/admin")
@admin_required
def admin():
    # Only licence data is read here. Journals and study material are never queried.
    rows = db().execute("""SELECT l.*, u.username FROM licenses l
                           LEFT JOIN users u ON u.license_id = l.id ORDER BY l.id DESC""").fetchall()
    return render_template("admin.html", rows=[dict(r, state=license_state(r)) for r in rows])


@app.route("/admin/new", methods=["POST"])
@admin_required
def admin_new():
    name = request.form.get("name", "").strip()[:80]
    if not name:
        flash("Enter the client's name.")
        return redirect(url_for("admin"))
    try:
        months = max(1, min(int(request.form.get("months", 12)), 36))
    except ValueError:
        months = 12
    code = make_code()
    db().execute("INSERT INTO licenses(client_name, note, months, code_hash, created) VALUES(?,?,?,?,?)",
                 (name, request.form.get("note", "").strip()[:200], months, code_hash(code), today()))
    db().commit()
    flash(f"Activation code for {name}: {code}  (shown once, copy it now)")
    return redirect(url_for("admin"))


@app.route("/admin/<int:lid>/newcode", methods=["POST"])
@admin_required
def admin_newcode(lid):
    code = make_code()
    cur = db().execute("UPDATE licenses SET code_hash=? WHERE id=? AND activated_at IS NULL", (code_hash(code), lid))
    db().commit()
    flash(f"New activation code: {code}  (shown once, copy it now)" if cur.rowcount
          else "That client has already activated.")
    return redirect(url_for("admin"))


@app.route("/admin/<int:lid>/renew", methods=["POST"])
@admin_required
def admin_renew(lid):
    l = db().execute("SELECT * FROM licenses WHERE id=?", (lid,)).fetchone()
    if not l or not l["activated_at"]:
        flash("That client hasn't activated yet.")
        return redirect(url_for("admin"))
    base = max(dt.date.today(), dt.date.fromisoformat(l["expires_at"]))
    db().execute("UPDATE licenses SET expires_at=? WHERE id=?", (add_months(base, 12).isoformat(), lid))
    db().commit()
    return redirect(url_for("admin"))


@app.route("/admin/<int:lid>/revoke", methods=["POST"])
@admin_required
def admin_revoke(lid):
    db().execute("UPDATE licenses SET revoked = 1 - revoked WHERE id=?", (lid,))
    db().commit()
    return redirect(url_for("admin"))


# ---------- home ----------
@app.route("/")
@login_required
def home():
    uid, d = session["uid"], today()
    q = QUOTES[dt.date.today().toordinal() % len(QUOTES)]
    habits = db().execute(
        """SELECT h.id, h.name, (c.habit_id IS NOT NULL) AS done FROM habits h
           LEFT JOIN habit_checks c ON c.habit_id=h.id AND c.day=?
           WHERE h.user_id=? ORDER BY h.id""", (d, uid)).fetchall()
    mood = db().execute("SELECT mood FROM moods WHERE user_id=? AND day=?", (uid, d)).fetchone()
    cds = []
    for r in db().execute("SELECT * FROM countdowns WHERE user_id=? ORDER BY target_date", (uid,)):
        left = (dt.date.fromisoformat(r["target_date"]) - dt.date.today()).days
        cds.append(dict(id=r["id"], title=r["title"], left=left))
    hour = dt.datetime.now().hour
    greet = "Good morning" if hour < 12 else "Good afternoon" if hour < 18 else "Good evening"
    return render_template("home.html", quote=q, habits=habits, **features.home_extras(db(), uid),
                           mood=mood["mood"] if mood else None,
                           countdowns=cds, greet=greet)


@app.route("/mood", methods=["POST"])
@login_required
def set_mood():
    m = int(request.form["mood"])
    if m in MOODS:
        db().execute("INSERT INTO moods(user_id, day, mood) VALUES(?,?,?) ON CONFLICT(user_id, day) DO UPDATE SET mood=excluded.mood",
                     (session["uid"], today(), m))
        db().commit()
    return redirect(url_for("home"))


@app.route("/theme", methods=["POST"])
@login_required
def set_theme():
    t = request.form["theme"]
    if t in THEMES:
        db().execute("UPDATE users SET theme=? WHERE id=?", (t, session["uid"]))
        db().commit()
    return redirect(request.referrer or url_for("home"))


# ---------- countdowns ----------
@app.route("/countdown/add", methods=["POST"])
@login_required
def countdown_add():
    title = request.form["title"].strip()
    try:
        dt.date.fromisoformat(request.form["target_date"])
    except ValueError:
        return redirect(url_for("home"))
    if title:
        db().execute("INSERT INTO countdowns(user_id, title, target_date) VALUES(?,?,?)",
                     (session["uid"], title[:80], request.form["target_date"]))
        db().commit()
    return redirect(url_for("home"))


@app.route("/countdown/<int:cid>/delete", methods=["POST"])
@login_required
def countdown_delete(cid):
    db().execute("DELETE FROM countdowns WHERE id=? AND user_id=?", (cid, session["uid"]))
    db().commit()
    return redirect(url_for("home"))


# ---------- habits ----------
@app.route("/habits", methods=["GET", "POST"])
@login_required
def habits():
    uid = session["uid"]
    if request.method == "POST":
        name = request.form["name"].strip()
        if name:
            db().execute("INSERT INTO habits(user_id, name) VALUES(?,?)", (uid, name[:80]))
            db().commit()
        return redirect(url_for("habits"))
    days = [(dt.date.today() - dt.timedelta(days=i)) for i in range(20, -1, -1)]
    since = (dt.date.today() - dt.timedelta(days=90)).isoformat()
    grid = []
    for h in db().execute("SELECT * FROM habits WHERE user_id=? ORDER BY id", (uid,)).fetchall():
        done = {r["day"] for r in db().execute("SELECT day FROM habit_checks WHERE habit_id=? AND day>=?", (h["id"], since))}
        n, i = 0, 0 if today() in done else 1
        while (dt.date.today() - dt.timedelta(days=i)).isoformat() in done:
            n += 1
            i += 1
        grid.append(dict(id=h["id"], name=h["name"], streak=n,
                         cells=[(d.isoformat(), d.isoformat() in done) for d in days]))
    return render_template("habits.html", grid=grid, today=today())


@app.route("/habits/<int:hid>/toggle", methods=["POST"])
@login_required
def habit_toggle(hid):
    day = request.form.get("day", today())
    own = db().execute("SELECT 1 FROM habits WHERE id=? AND user_id=?",
                       (hid, session["uid"])).fetchone()
    if not own:
        abort(404)
    try:
        dt.date.fromisoformat(day)
    except ValueError:
        abort(400)
    cur = db().execute("DELETE FROM habit_checks WHERE habit_id=? AND day=?", (hid, day))
    if cur.rowcount == 0:
        db().execute("INSERT INTO habit_checks(habit_id, day) VALUES(?,?)", (hid, day))
    db().commit()
    return redirect(request.referrer or url_for("habits"))


@app.route("/habits/<int:hid>/delete", methods=["POST"])
@login_required
def habit_delete(hid):
    if db().execute("SELECT 1 FROM habits WHERE id=? AND user_id=?", (hid, session["uid"])).fetchone():
        db().execute("DELETE FROM habit_checks WHERE habit_id=?", (hid,))
        db().execute("DELETE FROM habits WHERE id=?", (hid,))
        db().commit()
    return redirect(url_for("habits"))


# ---------- journal ----------
@app.route("/journal", methods=["GET", "POST"])
@login_required
def journal():
    uid = session["uid"]
    if request.method == "POST":
        body = request.form["body"].strip()
        if body:
            db().execute("INSERT INTO journal(user_id, day, body, created) VALUES(?,?,?,?)",
                         (uid, today(), body[:8000], dt.datetime.now().isoformat(timespec="minutes")))
            db().commit()
        return redirect(url_for("journal"))
    entries = db().execute("SELECT * FROM journal WHERE user_id=? ORDER BY id DESC", (uid,)).fetchall()
    # "On this day": entries from the same month/day in earlier years, or 30+ days ago same day-of-month
    md = dt.date.today().strftime("%m-%d")
    flashback = [e for e in entries if e["day"][5:] == md and e["day"] != today()]
    return render_template("journal.html", entries=entries, flashback=flashback)


@app.route("/journal/<int:eid>/delete", methods=["POST"])
@login_required
def journal_delete(eid):
    db().execute("DELETE FROM journal WHERE id=? AND user_id=?", (eid, session["uid"]))
    db().commit()
    return redirect(url_for("journal"))


# ---------- past papers ----------
PAPER_SUBJECTS = ["Mathematics", "English", "Islamic Studies", "Computer Science", "Physics",
                  "Urdu", "SAT", "NUST NET", "LUMS"]


def _pct(r):
    return round(r["marks"] / r["out_of"] * 100, 1) if r["out_of"] else None


@app.route("/papers", methods=["GET", "POST"])
@login_required
def papers():
    uid = session["uid"]
    if request.method == "POST":
        subject = request.form.get("subject", "").strip()[:60]
        title = request.form.get("title", "").strip()[:100]
        if not subject or not title:
            flash("Add a subject and a paper name.")
        else:
            db().execute("INSERT INTO papers(user_id, subject, title) VALUES(?,?,?)", (uid, subject, title))
            db().commit()
        return redirect(url_for("papers"))
    rows = db().execute("SELECT * FROM papers WHERE user_id=? ORDER BY subject, id", (uid,)).fetchall()
    todo = [r for r in rows if r["status"] == "todo"]
    done = [dict(r, pct=_pct(r)) for r in rows if r["status"] == "done"]
    done.sort(key=lambda r: r["done_on"] or "", reverse=True)
    pcts = [r["pct"] for r in done if r["pct"] is not None]
    by_subject = {}
    for r in rows:
        d = by_subject.setdefault(r["subject"], dict(done=0, left=0, pcts=[]))
        if r["status"] == "done":
            d["done"] += 1
            p = _pct(r)
            if p is not None:
                d["pcts"].append(p)
        else:
            d["left"] += 1
    subj = [dict(name=k, done=v["done"], left=v["left"],
                 avg=round(sum(v["pcts"]) / len(v["pcts"]), 1) if v["pcts"] else None)
            for k, v in sorted(by_subject.items())]
    stats = dict(done=len(done), left=len(todo),
                 avg=round(sum(pcts) / len(pcts), 1) if pcts else None,
                 best=max(pcts) if pcts else None)
    return render_template("papers.html", todo=todo, done=done, subj=subj, stats=stats,
                           subjects=PAPER_SUBJECTS, today=today())


@app.route("/papers/<int:pid>/done", methods=["POST"])
@login_required
def paper_done(pid):
    if not db().execute("SELECT 1 FROM papers WHERE id=? AND user_id=?", (pid, session["uid"])).fetchone():
        abort(404)
    try:
        marks = float(request.form["marks"])
        out_of = float(request.form["out_of"])
        minutes = int(request.form.get("minutes") or 0)
        done_on = request.form["done_on"]
        dt.date.fromisoformat(done_on)
    except (ValueError, KeyError):
        flash("Check the marks, the total and the date.")
        return redirect(url_for("papers"))
    if out_of <= 0 or marks < 0 or marks > out_of or minutes < 0:
        flash("Marks must be between 0 and the total.")
        return redirect(url_for("papers"))
    db().execute(
        "UPDATE papers SET status='done', done_on=?, minutes=?, marks=?, out_of=?, notes=? WHERE id=? AND user_id=?",
        (done_on, minutes, marks, out_of, request.form.get("notes", "").strip()[:500], pid, session["uid"]))
    db().commit()
    return redirect(url_for("papers"))


@app.route("/papers/<int:pid>/delete", methods=["POST"])
@login_required
def paper_delete(pid):
    db().execute("DELETE FROM papers WHERE id=? AND user_id=?", (pid, session["uid"]))
    db().commit()
    return redirect(url_for("papers"))


# ---------- study (Gemini) ----------
MAX_SETS_PER_DAY = 30


@app.route("/study", methods=["GET", "POST"])
@login_required
def study():
    uid = session["uid"]
    if request.method == "POST":
        track = request.form.get("track", "")
        subject = request.form.get("subject", "")
        kind = request.form.get("kind", "")
        if track not in TRACKS or subject not in TRACKS[track]["subjects"] or kind not in KINDS:
            flash("Pick a track, subject and type.")
            return redirect(url_for("study"))
        try:
            count = max(3, min(int(request.form.get("count", 10)), 25))
        except ValueError:
            count = 10
        topic = request.form.get("topic", "").strip()[:200]
        text = request.form.get("text", "").strip()
        f = request.files.get("pdf")
        if f and f.filename:
            if not f.filename.lower().endswith(".pdf"):
                flash("Please upload a PDF file.")
                return redirect(url_for("study"))
            try:
                text += "\n" + extract_pdf_text(f.read())
            except Exception:
                flash("Couldn't read that PDF. If it's a scan, paste the text instead.")
                return redirect(url_for("study"))
        if len(text.strip()) < 200:
            flash("Upload a PDF or paste a few paragraphs of material first.")
            return redirect(url_for("study"))
        used = db().execute("SELECT COUNT(*) AS n FROM study_sets WHERE user_id=? AND created>=?",
                            (uid, today())).fetchone()["n"]
        if used >= MAX_SETS_PER_DAY:
            flash("Daily limit reached. Try again tomorrow.")
            return redirect(url_for("study"))
        try:
            items = normalize(kind, generate_json(build_prompt(track, subject, kind, count, topic, text)))
        except GeminiError as e:
            flash(str(e))
            return redirect(url_for("study"))
        sname = TRACKS[track]["subjects"][subject][0]
        title = f"{sname}: {topic or KINDS[kind]}"
        cur = db().execute(
            "INSERT INTO study_sets(user_id, title, track, subject, kind, payload, created) VALUES(?,?,?,?,?,?,?) RETURNING id",
            (uid, title[:120], track, subject, kind, json.dumps(items),
             dt.datetime.now().isoformat(timespec="minutes")))
        new_id = cur.fetchone()["id"]
        db().commit()
        return redirect(url_for("study_view", sid=new_id))
    sets = db().execute("SELECT id, title, track, kind, created FROM study_sets WHERE user_id=? ORDER BY id DESC",
                        (uid,)).fetchall()
    subjects = {k: {sk: sv[0] for sk, sv in v["subjects"].items()} for k, v in TRACKS.items()}
    return render_template("study.html", tracks=TRACKS, kinds=KINDS, sets=sets, subjects=subjects)


@app.route("/study/<int:sid>")
@login_required
def study_view(sid):
    row = db().execute("SELECT * FROM study_sets WHERE id=? AND user_id=?", (sid, session["uid"])).fetchone()
    if not row:
        abort(404)
    return render_template("study_view.html", s=row, items=json.loads(row["payload"]),
                           kinds=KINDS, tracks=TRACKS)


@app.route("/study/<int:sid>/delete", methods=["POST"])
@login_required
def study_delete(sid):
    db().execute("DELETE FROM card_state WHERE set_id=? AND user_id=?", (sid, session["uid"]))
    db().execute("DELETE FROM q_attempts WHERE set_id=? AND user_id=?", (sid, session["uid"]))
    db().execute("DELETE FROM study_sets WHERE id=? AND user_id=?", (sid, session["uid"]))
    db().commit()
    return redirect(url_for("study"))


@app.after_request
def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if request.endpoint != "static":  # private pages must never be cached by a browser, proxy or CDN
        resp.headers["Cache-Control"] = "private, no-store"
    return resp


@app.route("/healthz")
def healthz():
    return "ok", 200, {"Content-Type": "text/plain"}


@app.errorhandler(404)
@app.errorhandler(400)
def client_error(e):
    return render_template("error.html", code=e.code, msg="That page isn't here." if e.code == 404 else "That request didn't work."), e.code


@app.errorhandler(500)
def server_error(e):
    try:
        db().rollback()
    except Exception:
        pass
    return render_template("error.html", code=500, msg="Something went wrong on our side. Please try again."), 500


features.register(app, db, login_required, today)


if __name__ == "__main__":
    app.run(debug=True)
