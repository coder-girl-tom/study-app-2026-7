# My Space

A private study and journaling space with Gemini. One account per client, sold with a year of access.

## Run it on your laptop
1. `pip install -r requirements.txt`
2. Copy `.env.example` to `.env` and fill it in. Use a long random SECRET_KEY and never change it:
   activation codes are checked with it, so changing it breaks unused codes.
3. Leave DATABASE_URL empty: it uses a local SQLite file in `instance/`.
4. `python app.py`, then open http://127.0.0.1:5000/admin/login

Run the checks any time. They never touch your real database. To also test against a local throwaway
Postgres, set TEST_DATABASE_URL (it must be on localhost, because the tests wipe it):
`python tests/checks.py` and `python tests/checks_features.py`
Regenerate the SQL file after changing tables: `python scripts/make_schema.py > schema.sql`

## Put it online (about 30 minutes)
1. **GitHub.** Create an empty **private** repository (this is software you sell, keep it private).
   In this folder run:
   `git remote add origin https://github.com/YOU/my-space.git` then `git push -u origin main`.
   The included GitHub Action runs the tests on every push. Never commit passwords or API keys:
   `.env` is already in `.gitignore`.
2. **Neon.** Create a project. Copy the **pooled** connection string (the host contains `-pooler`).
   That is your DATABASE_URL. The app creates its tables on first start. If you prefer to do it by
   hand, paste `schema.sql` into Neon's SQL editor and run it (safe to run twice).
3. **Host.** On a host that runs Python (for example Render: New, Blueprint, pick the repo, it reads
   `render.yaml`). Start command: `gunicorn app:app --workers 2 --timeout 120`. Mock exams make three
   Gemini calls, so keep the timeout at 120 seconds or more. Enter these as environment variables
   in the host's dashboard: SECRET_KEY, ADMIN_PASSWORD, DATABASE_URL, GEMINI_API_KEY, GEMINI_MODEL.
   COOKIE_SECURE=1 and PROXY_HOPS=2 are already set in `render.yaml`.
4. **Cloudflare.** Add your domain, create a CNAME to the host's address, turn the orange-cloud proxy
   on and set SSL/TLS to Full (strict). Open https://yourdomain/admin/login to check it works.
5. **First client.** In /admin create a client, copy the code, hand it over after payment.

Check the site is alive at `/healthz`.

## Selling it
1. Take the payment.
2. In /admin, create a client. Copy the code shown (shown once, stored only as a hash).
3. Give the code to the client directly. It works once; their year starts when they activate.
4. Renew or switch off a client from the same page.

## Good to know
- Every client has a daily cap of 80 Gemini calls and 30 study sets, so one person can't use up your quota.
- Journal text is sent to Gemini only for the weekly report, the philosophy corner and journal-based
  features. Tell clients this plainly. The admin page never reads journals.
- The FBISE paper patterns are in `patterns.py`. SAT, NUST and LUMS are style guides only.
- Back up the Neon database from time to time.
