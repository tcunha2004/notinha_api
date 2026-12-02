# Notinha · API

FastAPI backend for Notinha. Login is "Sign in with Google": the frontend sends the Google ID token to
`POST /auth/google`, the API verifies it and keeps its own session in Redis, delivered in an
`HttpOnly` cookie (`session`, 7 days).

## Run

1. Start Redis and Postgres from the parent folder (`~/dev/notinha/`):

   ```bash
   docker compose up -d
   ```

2. Create `.env` in this folder:

   | Key                | Required | Default                                              |
   | ------------------ | -------- | ---------------------------------------------------- |
   | `GOOGLE_CLIENT_ID` | yes      |                                                      |
   | `AWS_REGION`       | yes      |                                                      |
   | `S3_BUCKET_NAME`   | yes      |                                                      |
   | `DATABASE_URL`     | no       | `postgresql://notinha:notinha@localhost:5432/notinha` |
   | `REDIS_URL`        | no       | `redis://localhost:6379/0`                           |
   | `COOKIE_SECURE`    | no       | `true` (set `false` for local http only)             |
   | `TAVILY_API_KEY`   | no       | unset = skip the store logo search                   |

   Local development runs over http, so put `COOKIE_SECURE=false` in your `.env` (`.env.example` already
   does). Leave it unset in production (HTTPS).

   There is no CORS: the frontend serves the API under its own origin (`/api`, a proxy that strips the
   prefix), so the browser only ever talks to the frontend's origin and the `session` cookie stays
   first-party (`SameSite=Lax`). See the frontend README for the proxy setup.

   `.env.example` has all of them: `cp .env.example .env`. AWS credentials come from boto3's usual
   chain (profile, SSO, role, or `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`).

3. Bring the database up to date (see [Database migrations](#database-migrations); a brand-new
   Postgres volume is already up to date):

   ```bash
   PYTHONPATH=src uv run python -m api.migrate
   ```

4. Start the API (serves on http://localhost:8000):

   ```bash
   uv run fastapi dev src/api/main.py
   ```

## Test

```bash
uv run pytest
```

Redis is `fakeredis` and the Google verifier is patched, so no network is needed. The SQL tests need
Postgres (`docker compose up -d postgres` in the parent folder) and use their **own** database, never the
dev one:

- `TEST_DATABASE_URL` (a shell variable, not read from `.env`; default
  `postgresql://notinha:notinha@localhost:5432/notinha_test`) is created if
  missing and migrated by the migration runner, so the tests also exercise the migrations.
- Each test starts and ends with every table empty (schema_version aside): nothing is left behind.
- The tests ignore `DATABASE_URL` and `.env`, and refuse a `TEST_DATABASE_URL` that points at the
  database called `notinha`.
- With Postgres down the SQL tests **error** with how to start it. They are never skipped.

CI (`.github/workflows/ci.yml`) runs ruff and pytest against a Postgres 17 service on every pull request.

## Auth endpoints

| Route              | Result                                                       |
| ------------------ | ------------------------------------------------------------ |
| `POST /auth/google`| Body `{ "credential": "<Google ID token>" }` → user + cookie |
| `GET /auth/me`     | Current user, or 401                                         |
| `POST /auth/logout`| 204, deletes the session and the cookie                      |

When Redis is unreachable, routes that need it answer 503 `{"detail": "Unavailable service"}`.

## Lista Inteligente (cron diário)

Once a day, `workflow/smart_list` rewrites each user's list of what they probably need to buy.
The list is also rewritten after every receipt (in the background, only for that user).

Run it by hand (uses `DATABASE_URL` from `.env`):

```bash
PYTHONPATH=src uv run python -m workflow.smart_list
```

It needs the migrations applied (see [Database migrations](#database-migrations)).

### Deploy (AWS Lambda + EventBridge)

The Lambda can't reach a Postgres on your machine: it needs a hosted database (Supabase/Neon) migrated
with `PYTHONPATH=src uv run python -m api.migrate`.

Environment variables of the function:

| Key                | Value                                                       |
| ------------------ | ----------------------------------------------------------- |
| `DATABASE_URL`     | the **pooled** Supabase/Neon connection string              |
| `GOOGLE_CLIENT_ID` | same as `.env` (`api/config/config.py` requires it on load) |
| `S3_BUCKET_NAME`   | same as `.env` (idem)                                       |

`AWS_REGION` is set by Lambda itself.

1. Create the image repository and push (`<account>` and `<region>` are yours):

   ```bash
   aws ecr create-repository --repository-name notinha-smart-list
   aws ecr get-login-password | docker login --username AWS --password-stdin <account>.dkr.ecr.<region>.amazonaws.com
   docker build --platform linux/amd64 --provenance=false -f Dockerfile.smart_list \
     -t <account>.dkr.ecr.<region>.amazonaws.com/notinha-smart-list:latest .
   docker push <account>.dkr.ecr.<region>.amazonaws.com/notinha-smart-list:latest
   ```

2. Create the function as **Container image** from that image, with a 5 min timeout and 512 MB.
3. Create an EventBridge rule (or Scheduler) with `cron(0 9 * * ? *)` (06:00 in Brasília) targeting
   the function.

## Cache de códigos de barras

Upload looks each valid barcode up in the `gtins` table, and searches the new ones on Tavily.
A wrong entry is fixed by deleting it (`DELETE FROM gtins WHERE gtin = '0789…'`): the next receipt searches it again.

## Database migrations

The schema lives in numbered SQL files, `db/migrations/NNNN_name.sql`, applied in order and recorded in the
`schema_version` table:

```bash
PYTHONPATH=src uv run python -m api.migrate   # applies what is pending; uses DATABASE_URL (env or .env)
```

- Every file runs in its own transaction, recorded in the same one: a failing file changes nothing and
  stops the run. An advisory lock makes two runs at once safe.
- **New database** (empty Postgres volume): the compose Postgres runs `db/schema.sql`, the complete current
  schema, which already lists every migration as applied. Nothing else to run.
- **Existing database** (built before migrations existed, no `schema_version`): the runner treats it as
  being at `0001_baseline`, keeps its data and applies the rest. Recreating the volume is never needed.
- **Production**: run the command against the production `DATABASE_URL` as a release step over the **direct** connection (not a transaction-mode pooler: the advisory lock needs
  one session), **before** the new
  API version or Lambda image starts (the API and the Lambda share one database). The running version keeps
  working while it runs, so a migration must be backward compatible with the code still deployed (add, then
  switch the code, then remove in a later release).

### Adding a migration

1. Create `db/migrations/NNNN_what_it_does.sql` with the next number (`0005_...`). Plain SQL, no
   `BEGIN`/`COMMIT` (the runner adds the transaction). Data migrations go in the same file.
2. Apply the same change to `db/schema.sql` and add the file name (without `.sql`) to its
   `INSERT INTO schema_version`.
3. Run `uv run pytest tests/test_migrate.py`: it fails if `schema.sql` and baseline + migrations disagree.
4. Never edit a migration that was already merged: add a new one.

The transaction has two limits: `CREATE INDEX CONCURRENTLY` can't run inside it (run it by hand), and a value
added with `ALTER TYPE ... ADD VALUE` can't be used in the same file.
