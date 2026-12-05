"""Run: python tests/checks.py   (uses TEST_DATABASE_URL, a local throwaway Postgres, if set; otherwise a throwaway SQLite file)."""
import os, re, sys, shutil, io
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
import app as A

tok = lambda h: re.search(r'name="csrf" value="([^"]+)"', h).group(1)
fails = []
def ok(label, cond):
    print(("PASS " if cond else "FAIL ") + label)
    if not cond: fails.append(label)
def sql(q, *p):
    d = A.DB(); d.execute(q, p); d.commit(); d.close()

print("backend:", "postgres" if A.USE_PG else "sqlite")
admin = A.app.test_client()
ok("admin page needs login", admin.get('/admin').status_code == 302)
t = tok(admin.get('/admin/login').get_data(as_text=True))
admin.post('/admin/login', data=dict(csrf=t, password='adminpw-test-1234'))
t = tok(admin.get('/admin').get_data(as_text=True))
page = admin.post('/admin/new', data=dict(csrf=t, name='Client A', note='0300', months='12'), follow_redirects=True).get_data(as_text=True)
code = re.search(r'Activation code for Client A: ([A-Z0-9-]+)', page).group(1)
ok("code shown once", code not in admin.get('/admin').get_data(as_text=True))

a = A.app.test_client()
t = tok(a.get('/activate').get_data(as_text=True))
r = a.post('/activate', data=dict(csrf=t, code=code.lower(), name='Ayesha', username='ayesha', password='password123'))
ok("client activates", r.status_code == 302 and a.get('/').status_code == 200)
b = A.app.test_client(); t = tok(b.get('/activate').get_data(as_text=True))
ok("forwarded code rejected", 'already been used' in b.post('/activate', data=dict(csrf=t, code=code, name='F', username='friend', password='password123')).get_data(as_text=True))
a2 = A.app.test_client(); t = tok(a2.get('/login').get_data(as_text=True))
a2.post('/login', data=dict(csrf=t, username='ayesha', password='password123'))
ok("second device in, first signed out", a2.get('/').status_code == 200 and a.get('/').status_code == 302)

# features
t = tok(a2.get('/journal').get_data(as_text=True))
a2.post('/journal', data=dict(csrf=t, body='private thought'))
ok("journal saved, hidden from admin", 'private thought' in a2.get('/journal').get_data(as_text=True) and 'private thought' not in admin.get('/admin').get_data(as_text=True))
a2.post('/mood', data=dict(csrf=t, mood='4')); a2.post('/mood', data=dict(csrf=t, mood='5'))
ok("mood upsert", a2.get('/').status_code == 200)
a2.post('/habits', data=dict(csrf=t, name='Read')); a2.post('/habits/1/toggle', data=dict(csrf=t)); a2.post('/habits/1/toggle', data=dict(csrf=t)); a2.post('/habits/1/toggle', data=dict(csrf=t))
ok("habits toggle", 'Read' in a2.get('/habits').get_data(as_text=True))
a2.post('/countdown/add', data=dict(csrf=t, title='SAT', target_date='2027-03-14'))
ok("countdown", 'SAT' in a2.get('/').get_data(as_text=True))
a2.post('/papers', data=dict(csrf=t, subject='Mathematics', title='FBISE Math 2023'))
a2.post('/papers/1/done', data=dict(csrf=t, marks='72', out_of='100', minutes='150', done_on='2026-11-28'))
ok("past paper recorded", '72.0%' in a2.get('/papers').get_data(as_text=True))
ok("over-total rejected", 'between 0 and the total' in a2.post('/papers/1/done', data=dict(csrf=t, marks='120', out_of='100', done_on='2026-11-28'), follow_redirects=True).get_data(as_text=True))
A.generate_json = lambda p: {"items": [{"q": "What is a matrix?", "options": ["a", "b", "c", "d"], "answer": 2, "explanation": "x", "topic": "m"}]}
r = a2.post('/study', data=dict(csrf=t, track='fbise', subject='math', kind='mcqs', count='5', topic='Matrices', text='matrix ' * 60), content_type='multipart/form-data')
ok("study set created", r.status_code == 302 and 'What is a matrix' in a2.get(r.headers['Location']).get_data(as_text=True))

# expiry / revoke / renew / export
sql("UPDATE licenses SET expires_at='2020-01-01'")
ok("expired is blocked", a2.get('/journal').headers['Location'].endswith('/expired'))
ex = a2.get('/export')
ok("export works when expired", ex.status_code == 200 and 'private thought' in ex.get_data(as_text=True))
t = tok(admin.get('/admin').get_data(as_text=True)); admin.post('/admin/1/renew', data=dict(csrf=t))
ok("renew restores", a2.get('/journal').status_code == 200)
admin.post('/admin/1/revoke', data=dict(csrf=t))
ok("revoked blocked", a2.get('/journal').headers['Location'].endswith('/expired'))
admin.post('/admin/1/revoke', data=dict(csrf=t))

# rate limit lives in the database
c = A.app.test_client(); t = tok(c.get('/activate').get_data(as_text=True))
for _ in range(5): c.post('/activate', data=dict(csrf=t, code='WRONG-CODE-0000', name='x', username='xxx', password='password123'))
ok("rate limited", 'Too many tries' in c.post('/activate', data=dict(csrf=t, code='WRONG', name='x', username='xxx', password='password123')).get_data(as_text=True))
ok("client cannot open admin", a2.get('/admin').status_code == 302)
ok("csrf enforced", a2.post('/journal', data=dict(body='x')).status_code == 400)
print("\nALL PASSED" if not fails else "\nFAILED: %s" % fails)
sys.exit(1 if fails else 0)
