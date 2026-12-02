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
   | `LOG_LEVEL`        | no       | `INFO` (`DEBUG`, `WARNING`, `ERROR`; anything else fails on start) |
   | `DB_POOL_MAX_SIZE` | no       | `10` (see [Database connections](#database-connections)) |
   | `SMART_LIST_WORKERS` | no     | `5` (daily run only, see below)                    |

   `AWS_REGION` is also where the Bedrock models are called (they must be available there).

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

## Sending a receipt (async job)

Reading a receipt takes tens of seconds (two AI calls, searches, S3), and proxies cut long requests, so the
upload is a **job** the frontend polls. Job state lives in Redis (`invoice_job:<id>`, scoped to the user,
expires 1 h after its last change).

| Route                               | Result                                                                                         |
| ----------------------------------- | ---------------------------------------------------------------------------------------------- |
| `POST /invoice/upload_invoice`      | multipart `image` (JPG/PNG, max 10 MB) -> **202** `{ "job_id" }`; the pipeline runs after it     |
| `GET /invoice/jobs/{id}`            | `{ status, step, purchase_id?, reason? }`; 404 for an unknown, expired or someone else's job     |
| `POST /invoice/jobs/{id}/cancel`    | marks it cancelled and answers its state; 404 like above                                       |

- `status`: `processing`, `done` (with `purchase_id`), `failed` or `cancelled`. `step` is the pipeline node
  running now (`extract`, `lookup`, `interpret`, `store_logo`, `save`, `smart_list_check`).
- `failed` carries a `reason`: `unreadable`, `invalid`, `duplicate` (plus the existing `purchase_id`),
  `unavailable` (AI, search or storage throttled, timing out or down: worth trying again) or `unexpected`
  (logged with its traceback).
- **Re-read ("Ler a nota de novo"):** `upload_invoice` also takes an optional form field `replace_purchase_id`
  (the user's own purchase, else 404 and no job). If the read succeeds, `save` deletes that purchase and
  inserts the new one in the same transaction (so the unique receipt index doesn't refuse the same receipt),
  and removes the old photo from S3 only after the commit (best effort, logged). If the read fails, is
  cancelled, or turns out to be another receipt the user already has (`duplicate`), the old purchase stays
  untouched. The new purchase keeps the old one's `created_at`. Corrections made to the old purchase's lines
  are lost. Lista Inteligente: the old lines' hits carry over to the lines of the same product, and the
  `smart_list_check` node doesn't run its settling again for a re-read (the first read already did it).
- **Cancel:** the job stops before the next node starts, and `save` checks it right before committing, so a
  cancelled upload saves nothing. The job turns `done` the moment `save` returns, so a cancel after the commit
  answers `done`: the purchase stands (only a cancel landing in the microseconds between the last check and the
  commit can still save, and it too ends `done`).
- Bedrock calls time out (5 s connect, 60 s read) and retry once.
- After a saved purchase the job runs `refresh_smart_list` and `fill_brand_logos` (the list is flagged
  `refreshing` in `GET /smart_list` meanwhile).
- **Hosting requirement:** the pipeline runs in the API process **after** the response (a FastAPI background
  task). That works on a normal long-lived process (uvicorn). Hosts that freeze or stop the CPU once the
  response is sent (some serverless platforms) would stall it: don't use them for the API. A restart loses the
  jobs that were running; they expire and the app reports a failure.

## Database connections

The API and the Lambda keep one pool of Postgres connections per process (`psycopg_pool`, opened on first
use, closed when the API shuts down), instead of a new connection per operation. `DB_POOL_MAX_SIZE` caps it
(default 10): size it under the connection limit of your database plan, across every API process and
Lambda that runs at once. A request waits at most 10 s for a connection: with the pool exhausted, or Postgres down, it answers 503
(and logs why). Long background jobs never hold a connection while they wait on the network.
A connection whose network silently drops (a failover, a NAT that forgot it) fails in about 15 s instead of
waiting for TCP to give up (minutes): TCP keepalives plus `tcp_user_timeout` (Linux).

`DATABASE_URL` can be a **pooled** (transaction-mode) Supabase/Neon string: the pool turns off server-side
prepared statements (`prepare_threshold=None`), which don't work behind such poolers. Only the migration
runner needs the **direct** connection (see [Database migrations](#database-migrations)): it holds a
session-level advisory lock.

## Logs

Both processes log to stderr at `LOG_LEVEL` (default `INFO`); unhandled errors and the 503s (database or
Redis down) are logged with their traceback. There is no error-tracking service; Sentry would be the next
step if the logs stop being enough.

## Lista Inteligente (cron diário)

Once a day, `workflow/smart_list` rewrites each user's list of what they probably need to buy.
The list is also rewritten after every receipt (in the background, only for that user).

Users are processed `SMART_LIST_WORKERS` at a time (a user failing is logged and doesn't stop the others;
the exit code and the Lambda result count the failures). Run it by hand (uses `DATABASE_URL` from `.env`):

```bash
PYTHONPATH=src uv run python -m workflow.smart_list
```

It needs the migrations applied (see [Database migrations](#database-migrations)).

### Deploy (AWS Lambda + EventBridge)

The Lambda can't reach a Postgres on your machine: it needs a hosted database (Supabase/Neon) migrated
with `PYTHONPATH=src uv run python -m api.migrate`.

Environment variables of the function:

| Key                    | Value                                                                  |
| ---------------------- | ---------------------------------------------------------------------- |
| `DATABASE_URL`         | the **pooled** Supabase/Neon connection string                         |
| `SMART_LIST_WORKERS`   | optional, users processed at once (default `5`, capped by the pool)    |
| `DB_POOL_MAX_SIZE`     | optional, see [Database connections](#database-connections) (default `10`) |
| `LOG_LEVEL`            | optional (default `INFO`)                                              |

`AWS_REGION` is set by Lambda itself and is the region of the Bedrock calls. The function doesn't need
`GOOGLE_CLIENT_ID` or `S3_BUCKET_NAME`.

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

The cache is the only catalog shared by every user, and it holds the validated values (name, brand, size,
category), never a row of a user's product. **Stores and products are per user** (`user_id`): each user's save
creates or reuses their own product from the cache values, and one user's receipt can't rename another's store
or add products to another's picker. Brands stay global: a brand's identity is its normalized name, so a user
only chooses the spelling of a brand that is just a name plus a logo the system searches.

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

`0006_per_user_catalog` is the exception to "backward compatible": it gives each user their own copy of the shared
stores and products, and the old code's `ON CONFLICT (cnpj)` no longer exists. Run it and deploy the new API
and Lambda image together. Apply it with the runner (one transaction), never by feeding the file to `psql -f`
without `-1`: its temp tables live until commit.

### Adding a migration

1. Create `db/migrations/NNNN_what_it_does.sql` with the next number (`0005_...`). Plain SQL, no
   `BEGIN`/`COMMIT` (the runner adds the transaction). Data migrations go in the same file.
2. Apply the same change to `db/schema.sql` and add the file name (without `.sql`) to its
   `INSERT INTO schema_version`.
3. Run `uv run pytest tests/test_migrate.py`: it fails if `schema.sql` and baseline + migrations disagree.
4. Never edit a migration that was already merged: add a new one.

The transaction has two limits: `CREATE INDEX CONCURRENTLY` can't run inside it (run it by hand), and a value
added with `ALTER TYPE ... ADD VALUE` can't be used in the same file.
