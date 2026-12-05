"""Run: python tests/checks_features.py   (uses TEST_DATABASE_URL, a local throwaway Postgres, if set; otherwise a throwaway SQLite file)."""
import os, re, sys, shutil, json, datetime as dt
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
os.environ.setdefault("SECRET_KEY", "test-key-long-enough-1234567890")
os.environ["ADMIN_PASSWORD"] = "adminpw-test-1234"
os.environ["DATABASE_URL"] = ""   # never let .env point the tests at a real database
url = os.environ.get("TEST_DATABASE_URL", "")
if url:
    if not re.search(r"@(localhost|127\.0\.0\.1)[:/]", url) and os.environ.get("ALLOW_REMOTE_TESTS") != "1":
        sys.exit("Refusing to run: TEST_DATABASE_URL must be a local throwaway database (the tests wipe it).")
    import pg8000.dbapi as pg
    from urllib.parse import urlparse, unquote
    u = urlparse(url)
    c = pg.connect(host=u.hostname, port=u.port or 5432, user=unquote(u.username or ""), password=unquote(u.password or ""), database=u.path.lstrip("/"))
    c.autocommit = True
    cur = c.cursor()
    cur.execute("DROP SCHEMA public CASCADE")
    cur.execute("CREATE SCHEMA public")
    c.close()
    os.environ["DATABASE_URL"] = url
else:
    shutil.rmtree(os.path.join(ROOT, "src", "instance"), ignore_errors=True)
import app as A, gemini

tok = lambda h: re.search(r'name="csrf" value="([^"]+)"', h).group(1)
fails = []
def ok(label, cond):
    print(("PASS " if cond else "FAIL ") + label)
    if not cond: fails.append(label)
def sql(q, *p):
    d = A.DB(); d.execute(q, p); d.commit(); d.close()
def text(r): return r.get_data(as_text=True)

admin = A.app.test_client()
admin.post('/admin/login', data=dict(csrf=tok(text(admin.get('/admin/login'))), password='adminpw-test-1234'))
def new_user(name):
    t = tok(text(admin.get('/admin')))
    page = text(admin.post('/admin/new', data=dict(csrf=t, name=name, months='12'), follow_redirects=True))
    code = re.search(r'Activation code for %s: ([A-Z0-9-]+)' % name, page).group(1)
    c = A.app.test_client()
    c.post('/activate', data=dict(csrf=tok(text(c.get('/activate'))), code=code, name=name, username=name.lower(), password='password123'))
    return c
def T(c, path='/'): return tok(text(c.get(path)))

a = new_user("Ayesha")
print("backend:", "postgres" if A.USE_PG else "sqlite")
pages = ['/', '/habits', '/journal', '/study', '/review', '/papers', '/mock', '/ask', '/focus', '/planner', '/marks', '/media', '/insights', '/personal', '/weak/practice']
ok("every page loads", all(a.get(p).status_code == 200 for p in pages))
ok("sidebar shown, focus mode bare", 'class="side"' in text(a.get('/')) and 'class="side"' not in text(a.get('/focus')))

# ---- Khan-style MCQs and weak topics ----
MCQ = {"items": [{"q": "Sum of first n numbers?", "options": ["n(n+1)/2", "n(n-1)/2", "n^2", "n(n+1)"], "answer": 0,
        "option_notes": ["Right: pair first and last.", "Wrong: it leaves out the last term.", "Wrong: that is the sum of odd numbers.", "Wrong: it is double the sum."],
        "hint": "Pair terms.", "explanation": "Gauss pairing", "topic": "Arithmetic series"}]}
CARDS = {"items": [{"front": "What is a matrix?", "back": "A rectangular array.", "topic": "Matrices"}, {"front": "Rank?", "back": "Max independent rows.", "topic": "Matrices"}]}
def fake_json(prompt, **k):
    if "flashcards" in prompt[:80]: return CARDS
    if "mcqs" in prompt[:80]: return MCQ
    if "long questions" in prompt[:80]: return {"items": [{"q": "Long Q", "marks": 8, "model_answer": "Long A", "topic": "t"}]}
    if "short questions" in prompt[:80]: return {"items": [{"q": "Short Q", "marks": 4, "model_answer": "Short A", "topic": "t"}]}
    return {"question": "What would change if you were wrong about that?"}
A.generate_json = gemini.generate_json = fake_json
def gen(c, kind):
    r = c.post('/study', data=dict(csrf=T(c, '/study'), track='fbise', subject='math', kind=kind, count='5', topic='x', text='notes ' * 80), content_type='multipart/form-data')
    return int(r.headers['Location'].rsplit('/', 1)[1])
mid = gen(a, 'mcqs')
page = text(a.get(f'/study/{mid}'))
ok("mcq page has hint and per-option card", 'hint-btn' in page and 'data-q="0"' in page)
t = T(a)
r = a.post('/api/attempt', data=dict(csrf=t, set_id=mid, q=0, choice=1)).get_json()
ok("wrong answer returns why wrong and why right", r['correct'] is False and r['right'] == 0 and 'leaves out' in r['notes'][1] and 'pair' in r['notes'][0])
ok("weak topic appears", 'Arithmetic series' in text(a.get('/insights')))
ok("practice page lists missed question", 'Sum of first n numbers' in text(a.get('/weak/practice')))
r = a.post('/api/attempt', data=dict(csrf=t, set_id=mid, q=0, choice=0)).get_json()
ok("correct answer recognised", r['correct'] is True)
ok("answered-correctly question leaves practice", 'Sum of first n numbers' not in text(a.get('/weak/practice')))
ok("bad attempt input rejected", a.post('/api/attempt', data=dict(csrf=t, set_id=mid, q=9, choice=0)).status_code == 400)

# ---- flashcards + spaced review ----
cid = gen(a, 'flashcards')
ok("not yet -> due today", a.post('/api/card', data=dict(csrf=t, set_id=cid, idx=0, known=0)).get_json()['due'] == dt.date.today().isoformat())
ok("review shows the card", 'What is a matrix?' in text(a.get('/review')))
r = a.post('/api/card', data=dict(csrf=t, set_id=cid, idx=1, known=1)).get_json()
ok("got it -> back in 1 day", r['due'] == (dt.date.today() + dt.timedelta(days=1)).isoformat())
ok("known card not in review today", 'Rank?' not in text(a.get('/review')))
r = a.post('/api/card', data=dict(csrf=t, set_id=cid, idx=1, known=1)).get_json()
ok("second got it -> 3 days", r['due'] == (dt.date.today() + dt.timedelta(days=3)).isoformat())

b = new_user("Bilal")
ok("other user cannot attempt my set", b.post('/api/attempt', data=dict(csrf=T(b), set_id=mid, q=0, choice=0)).status_code == 404)
ok("other user cannot open my set", b.get(f'/study/{mid}').status_code == 404)

# ---- insights: report + philosophy ----
gemini.generate_text = lambda p, **k: "Progress: steady.\nPreparation: good.\nMood and journal: calm."
a.post('/insights/report', data=dict(csrf=t))
ok("weekly report written", 'Progress: steady.' in text(a.get('/insights')))
ok("philosophy needs journal first", 'Write a few journal entries' in text(a.post('/philosophy/new', data=dict(csrf=t), follow_redirects=True)))
a.post('/journal', data=dict(csrf=t, body='I keep wondering whether hard work or talent matters more for exams.'))
a.post('/philosophy/new', data=dict(csrf=t))
page = text(a.get('/insights'))
ok("philosophy question shown", 'What would change if you were wrong' in page)
pid = int(re.search(r'/philosophy/(\d+)/answer', page).group(1))
gemini.generate_text = lambda p, **k: "Good point. One assumption to test. What if effort shapes talent?"
a.post(f'/philosophy/{pid}/answer', data=dict(csrf=t, answer='Hard work, because talent needs practice.'))
ok("philosophy reply shown", 'What if effort shapes talent?' in text(a.get('/insights')))

# ---- Ask Gemini ----
gemini.generate_text = lambda p, **k: "Matrices are arrays (Notes, page 1)."
ok("ask needs a file ticked", 'Tick at least one file' in text(a.post('/ask', data=dict(csrf=t, question='What is a matrix?'), follow_redirects=True)))
a.post('/ask/material', data=dict(csrf=t, name='Notes', text='A matrix is a rectangular array of numbers. ' * 10))
mat = int(re.search(r'name="mat" value="(\d+)"', text(a.get('/ask'))).group(1))
a.post('/ask', data=dict(csrf=t, question='What is a matrix?', mat=mat))
ok("answer stored in conversation", 'Matrices are arrays (Notes, page 1).' in text(a.get('/ask')))
ok("other user cannot use my material", 'Matrices are arrays' not in text(b.get('/ask')))

# ---- mock exam ----
r = a.post('/mock', data=dict(csrf=t, subject='math', mat=mat, m1='25', m2='155'), content_type='multipart/form-data')
mk = int(r.headers['Location'].rsplit('/', 1)[1])
ok("mock created", 'Start part 1' in text(a.get(f'/mock/{mk}')))
a.post(f'/mock/{mk}/start', data=dict(csrf=t, part=1))
ok("timer and questions shown", 'data-secs' in text(a.get(f'/mock/{mk}')) and 'Sum of first n numbers' in text(a.get(f'/mock/{mk}')))
a.post(f'/mock/{mk}/submit', data=dict(csrf=t, a0=0))
page = text(a.get(f'/mock/{mk}'))
ok("part 1 scored with review", '1 / 1' in page and 'Right answer' in page)
a.post(f'/mock/{mk}/start', data=dict(csrf=t, part=2))
ok("written part shown", 'Short Q' in text(a.get(f'/mock/{mk}')) and 'Long A' in text(a.get(f'/mock/{mk}')))
a.post(f'/mock/{mk}/written', data=dict(csrf=t, marks=9, out_of=12))
ok("mock total shown", '%' in text(a.get(f'/mock/{mk}')) and 'Total' in text(a.get(f'/mock/{mk}')))
ok("other user cannot open my mock", b.get(f'/mock/{mk}').status_code == 404)

# ---- focus ----
a.post('/api/focus', data=dict(csrf=t, minutes=25, task='Maths'))
ok("focus minutes on home", '25 focus minutes' in text(a.get('/')))
ok("streak counts", re.search(r'[1-9]\d* day streak', text(a.get('/'))) is not None)

# ---- media ----
a.post('/media', data=dict(csrf=t, url='https://www.youtube.com/watch?v=dQw4w9WgXcQ', title='Lofi', kind='music'))
ok("bad link rejected", 'Paste a YouTube or Spotify link' in text(a.post('/media', data=dict(csrf=t, url='https://evil.com/watch?v=dQw4w9WgXcQ'), follow_redirects=True)))
ok("script link rejected", 'Paste a YouTube or Spotify link' in text(a.post('/media', data=dict(csrf=t, url='javascript:alert(1)'), follow_redirects=True)))
a.post('/media', data=dict(csrf=t, url='https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC', title='Song'))
page = text(a.get('/media'))
mid1 = int(re.search(r'play=(\d+)', page).group(1))
ok("player embeds only validated urls", re.search(r'src="https://(www.youtube-nocookie.com/embed/|open.spotify.com/embed/)', text(a.get(f'/media?play={mid1}'))) is not None)

# ---- planner ----
a.post('/planner/task', data=dict(csrf=t, title='Matrices set', subject='Mathematics'))
tid = int(re.search(r'/planner/task/(\d+)/next', text(a.get('/planner'))).group(1))
a.post(f'/planner/task/{tid}/next', data=dict(csrf=t)); a.post(f'/planner/task/{tid}/next', data=dict(csrf=t))
ok("task cycles to done", 'Done' in text(a.get('/planner')))
ok("bad slot rejected", 'Check the day' in text(a.post('/planner/slot', data=dict(csrf=t, weekday=1, starts='10:00', ends='09:00', title='x'), follow_redirects=True)))
a.post('/planner/slot', data=dict(csrf=t, weekday=0, starts='16:00', ends='17:00', title='Physics'))
ok("timetable slot shown", '16:00–17:00' in text(a.get('/planner')))
a.post('/planner/app', data=dict(csrf=t, university='LUMS', deadline='2027-01-15'))
aid = int(re.search(r'/planner/app/(\d+)/update', text(a.get('/planner'))).group(1))
a.post(f'/planner/app/{aid}/update', data=dict(csrf=t, status='writing', essay='on', notes='draft 2', deadline='2027-01-15'))
ok("application updated", 'draft 2' in text(a.get('/planner')))
gemini.generate_text = lambda p, **k: "9:00 Math 60 min. 10:00 break."
a.post('/planner/plan', data=dict(csrf=t))
ok("plan suggested", '9:00 Math 60 min.' in text(a.get('/planner')))
ok("other user does not see my tasks", 'Matrices set' not in text(b.get('/planner')))

# ---- personal ----
soon = (dt.date.today() + dt.timedelta(days=5)).isoformat()
a.post('/personal/capsule', data=dict(csrf=t, title='To me', body='SECRET LETTER BODY', unlock_on=soon))
page = text(a.get('/personal'))
ok("locked capsule hides its letter", 'To me' in page and 'SECRET LETTER BODY' not in page)
ok("past unlock date rejected", 'between tomorrow' in text(a.post('/personal/capsule', data=dict(csrf=t, title='x', body='y', unlock_on='2020-01-01'), follow_redirects=True)))
a.post('/personal/future', data=dict(csrf=t, body='Study abroad'))
a.post('/personal/shelf', data=dict(csrf=t, kind='book', title='Meditations', note='Marcus Aurelius'))
page = text(a.get('/personal'))
ok("future list and shelf", 'Study abroad' in page and 'Meditations' in page)

# ---- marks ----
a.post('/marks/add', data=dict(csrf=t, subject='Physics', label='Unit test', marks=40, out_of=50, on_date=dt.date.today().isoformat()))
a.post('/marks/target', data=dict(csrf=t, subject='Physics', pct=90))
page = text(a.get('/marks'))
ok("marks table has logged result and target", 'Physics' in page and '80.0%' in page and '90.0%' in page)
ok("past paper + mock appear on marks", 'Mathematics' in page)

# ---- daily Gemini cap ----
sql("UPDATE gemini_use SET n = 80 WHERE user_id = (SELECT id FROM users WHERE username='ayesha')")
ok("daily Gemini cap enforced", "Gemini limit" in text(a.post('/insights/report', data=dict(csrf=t), follow_redirects=True)))

# ---- Cloudflare path: templates bundle, secrets from the Worker env, client IP ----
import importlib.util
from jinja2 import DictLoader
import subprocess
subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "build_templates.py")], check=True, capture_output=True)
import templates_bundle
folder = os.path.join(ROOT, "templates")
ok("templates bundle matches the template files", templates_bundle.TEMPLATES == {n: open(os.path.join(folder, n), encoding="utf-8").read() for n in os.listdir(folder) if n.endswith(".html")})
orig_loader = A.app.jinja_env.loader
A.app.jinja_env.loader = DictLoader(templates_bundle.TEMPLATES)
ok("every page renders from the bundle (no template files)", all(a.get(p).status_code == 200 for p in pages) and 'class="side"' in text(a.get('/')))
A.app.jinja_env.loader = orig_loader
class FakeEnv:  # what Cloudflare passes in request.environ["workers.env"]
    def __init__(self, **kw): self.__dict__.update(kw)
from werkzeug.test import Client
wrapped = A.WorkersEnv(A.app.wsgi_app)
c1 = Client(wrapped)
r = c1.get('/login', environ_overrides={"workers.env": FakeEnv(SECRET_KEY="short")})
ok("worker refuses to run with a missing or short SECRET_KEY", r.status_code == 500 and b"SECRET_KEY" in r.data)
r = c1.get('/login', environ_overrides={"workers.env": FakeEnv(SECRET_KEY="a-long-worker-secret-1234567890", GEMINI_API_KEY="k")})
ok("worker env secrets are applied", r.status_code == 200 and os.environ.get("GEMINI_API_KEY") == "k")
A.WORKERS_ENV = None
print("\nALL PASSED" if not fails else "\nFAILED: %s" % fails)
sys.exit(1 if fails else 0)
