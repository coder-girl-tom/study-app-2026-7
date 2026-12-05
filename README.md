# My Space

A private study and journaling space with Gemini. One account per client, sold with a year of access.
It runs on **Cloudflare Workers** (Python + Flask) with a **Neon** Postgres database, and also on your laptop.

## Run it on your laptop (uses a local SQLite file)
1. `python -m venv venv`, then `venv\Scripts\activate` on Windows, then `pip install -r requirements-local.txt`
2. Copy `.env.example` to `.env` and fill it in (SECRET_KEY 24+ random characters, ADMIN_PASSWORD 12+).
3. `python src/app.py`, then open http://127.0.0.1:5000/admin/login

Run the checks any time. They never touch your real database. To also test against a local throwaway
Postgres, set TEST_DATABASE_URL (it must be on localhost, because the tests wipe it):
`python tests/checks.py` and `python tests/checks_features.py`

## Put it on Cloudflare with Neon
You need: a Cloudflare account, a Neon account, Node.js, and [uv](https://docs.astral.sh/uv/) (version 0.13.4 or newer).

1. **GitHub.** Create an empty **private** repository and push this folder. Never commit passwords or keys:
   `.env` and `.dev.vars` are already in `.gitignore`.
2. **Neon.** Create a project. Open the SQL Editor, paste all of `schema.sql` and run it (safe to run twice).
   Then copy the **direct** connection string (the host without `-pooler`; Hyperdrive does the pooling).
3. **Hyperdrive** (Cloudflare's connection to Neon). In this folder run:
   `npx wrangler login`
   `npx wrangler hyperdrive create my-space-db --connection-string="PASTE-YOUR-NEON-STRING"`
   It prints an id. Put it in `wrangler.jsonc` in place of `PASTE-YOUR-HYPERDRIVE-ID-HERE`, then commit.
   The Neon password now lives inside Cloudflare, not in the repo.
4. **Deploy.** `uv run pywrangler deploy`
5. **Secrets** (each command asks you to type the value, nothing is written to a file):
   `npx wrangler secret put SECRET_KEY` (24+ random characters, never change it later)
   `npx wrangler secret put ADMIN_PASSWORD` (12+ characters)
   `npx wrangler secret put GEMINI_API_KEY`
6. **Your domain.** Cloudflare dashboard, Workers & Pages, my-space, Settings, Domains & Routes, Add, Custom domain.
7. Open `https://yourdomain/admin/login`, create the first client and hand over the code.

After editing anything in `templates/`, run `python scripts/build_templates.py` and commit the result
(Workers cannot read template files, so they travel inside `src/templates_bundle.py`; the tests check this).
After changing tables, run `python scripts/make_schema.py > schema.sql` and paste it into Neon again.

Test the Worker on your laptop with `uv run pywrangler dev`. Put your secrets in a `.dev.vars` file
(see `.dev.vars.example`) and point it at a local Postgres with the environment variable
`CLOUDFLARE_HYPERDRIVE_LOCAL_CONNECTION_STRING_HYPERDRIVE`.

## Selling it
1. Take the payment.
2. In /admin, create a client. Copy the code shown (shown once, stored only as a hash).
3. Give the code to the client directly. It works once; their year starts when they activate.
4. Renew or switch off a client from the same page.

## Good to know
- Every client has a daily cap of 80 Gemini calls and 30 study sets, so one person can't use up your quota.
- Journal text is sent to Gemini only for the weekly report, the philosophy corner and journal-based
  features. Tell clients this plainly. The admin page never reads journals.
- The FBISE paper patterns are in `src/patterns.py`. SAT, NUST and LUMS are style guides only.
- Cloudflare limits how much CPU a Worker may use per request. If reading a large PDF fails with a CPU
  error, check your Workers plan limits.
- Plan B: the same code also runs on any Python host: `pip install -r requirements-local.txt gunicorn`,
  then `gunicorn --chdir src app:app`, with DATABASE_URL, SECRET_KEY, ADMIN_PASSWORD and GEMINI_API_KEY set.
