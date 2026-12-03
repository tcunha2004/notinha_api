<div align="center">

# Notinha · API

**Photograph a Brazilian grocery receipt. Get your purchases, price history and a smart shopping list.**

[![CI](https://github.com/tcunha2004/notinha_api/actions/workflows/ci.yml/badge.svg)](https://github.com/tcunha2004/notinha_api/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.14-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-17-4169E1?logo=postgresql&logoColor=white)

[Live app](https://notinhapp.com.br) · [Frontend repository](https://github.com/tcunha2004/notinha_fe) · [Quick start](#quick-start)

</div>

---

Notinha turns a photo of a supermarket or pharmacy receipt (NFC-e) into structured data. This repository is the
backend: a FastAPI service that runs the reading pipeline with LangGraph and Claude on Amazon Bedrock, and a daily
job that predicts what each user is about to run out of.

## Features

- **Receipt reading** — extracts the store, payment, total and every line item from a JPG/PNG photo.
- **Product standardization** — turns `CAFE TORRADO PILAO 500G` into product, brand and package size, using a
  barcode (GTIN) lookup backed by a shared cache.
- **Store and brand identity** — trade name from the CNPJ registry (BrasilAPI) and logos found on the web.
- **Lista Inteligente** — a shopping list built from each user's buying rhythm, with the cheapest store for it.
  The LLM only groups product names; cycles and prices are deterministic math.
- **Corrections** — edit totals and line items, or send a better photo to re-read a receipt.
- **Safe by default** — Sign in with Google, server-side sessions in an `HttpOnly` cookie, per-user data isolation.

## Architecture

```mermaid
flowchart LR
    FE["React app<br/>(notinha_fe)"] -- "/api + session cookie" --> API["FastAPI"]
    API --> PG[("PostgreSQL")]
    API --> RD[("Redis<br/>sessions + jobs")]
    API --> S3[("Amazon S3<br/>receipt photos")]
    API --> BR["Amazon Bedrock<br/>Claude"]
    API --> WEB["Tavily · BrasilAPI"]
    CRON["Daily job<br/>AWS Lambda"] --> PG
    CRON --> BR
```

Reading a receipt is a background job that runs this LangGraph pipeline:

```mermaid
flowchart LR
    A[extract] --> B[lookup] --> C[interpret] --> D[store_logo] --> E[save] --> F[smart_list_check]
    A -. "missing data: retry once" .-> A
```

## Tech stack

| Area           | Tools                                                                     |
| -------------- | ------------------------------------------------------------------------- |
| API            | Python 3.14, FastAPI, [uv](https://docs.astral.sh/uv/)                     |
| AI             | LangGraph, LangChain, Amazon Bedrock (Claude Sonnet 4.6 and Haiku 4.5)     |
| Data           | PostgreSQL 17 (psycopg 3, plain SQL migrations), Redis 7, Amazon S3        |
| External       | Google Identity, Tavily (web search), BrasilAPI (CNPJ)                     |
| Quality        | pytest, fakeredis, Ruff, GitHub Actions                                    |
| Infrastructure | Docker Compose + Caddy on AWS Lightsail, AWS Lambda for the daily job      |

## Quick start

**Prerequisites:** [uv](https://docs.astral.sh/uv/), Docker, a Google OAuth client ID, and AWS credentials with an
S3 bucket and Bedrock access to the Claude models above.

1. Clone and configure:

   ```bash
   git clone https://github.com/tcunha2004/notinha_api.git
   cd notinha_api
   cp .env.example .env   # fill GOOGLE_CLIENT_ID, AWS_REGION and S3_BUCKET_NAME
   ```

2. Start Postgres and Redis (a new database gets `db/schema.sql` on its first start):

   ```bash
   docker run -d --name notinha-redis -p 6379:6379 redis:7.4-alpine
   docker run -d --name notinha-postgres -p 5432:5432 \
     -e POSTGRES_USER=notinha -e POSTGRES_PASSWORD=notinha -e POSTGRES_DB=notinha \
     -v "$PWD/db/schema.sql:/docker-entrypoint-initdb.d/schema.sql:ro" \
     postgres:17-alpine
   ```

3. Run the API on http://localhost:8000 (interactive docs at `/docs`):

   ```bash
   uv run fastapi dev src/api/main.py
   ```

4. For the UI, run [notinha_fe](https://github.com/tcunha2004/notinha_fe).

## Configuration

`.env.example` has every variable. AWS credentials come from boto3's usual chain (profile, SSO, role, or
`AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`).

| Key                  | Required | Default                                                            |
| -------------------- | -------- | ------------------------------------------------------------------ |
| `GOOGLE_CLIENT_ID`   | yes      |                                                                    |
| `AWS_REGION`         | yes      | also where the Bedrock models are called                           |
| `S3_BUCKET_NAME`     | yes      |                                                                    |
| `DATABASE_URL`       | no       | `postgresql://notinha:notinha@localhost:5432/notinha`              |
| `REDIS_URL`          | no       | `redis://localhost:6379/0`                                         |
| `COOKIE_SECURE`      | no       | `true` (set `false` for local http only, as `.env.example` does)   |
| `TAVILY_API_KEY`     | no       | unset = skip the web searches (barcodes and logos)                 |
| `LOG_LEVEL`          | no       | `INFO` (`DEBUG`, `WARNING`, `ERROR`; anything else fails on start) |
| `DB_POOL_MAX_SIZE`   | no       | `10` (see [Database connections](#database-connections))           |
| `SMART_LIST_WORKERS` | no       | `5` (daily run only)                                               |

There is no CORS: the frontend serves the API under its own origin (`/api`, a proxy that strips the prefix), so the
`session` cookie stays first-party (`SameSite=Lax`).

## API overview

Full schemas are in the interactive docs (`/docs`).

| Route                                           | Purpose                                               |
| ----------------------------------------------- | ----------------------------------------------------- |
| `POST /auth/google`                             | Body `{ "credential": "<Google ID token>" }` → user + cookie |
| `GET /auth/me` · `POST /auth/logout`            | Current user (or 401) · end the session (204)         |
| `POST /invoice/upload_invoice`                  | Send a receipt photo → 202 `{ "job_id" }`             |
| `GET /invoice/jobs/{id}` · `POST …/cancel`      | Follow or cancel the reading                          |
| `GET /purchases` · `GET /purchases/{id}`        | Purchase history and detail                           |
| `GET /purchases/{id}/photo`                     | Redirect to a short-lived S3 link                     |
| `PATCH` · `DELETE /purchases/{id}`              | Correct the total · delete the purchase and its photo |
| `POST /purchases/{id}/items`                    | Add a line                                            |
| `PATCH` · `DELETE /purchases/{id}/items/{item}` | Edit or remove a line                                 |
| `GET /products`                                 | The user's own products                               |
| `GET /smart_list`                               | Shopping list, store totals and warnings              |
| `POST` · `DELETE /smart_list/items/{id}/check`  | Tick or untick an item                                |
| `POST /smart_list/warning/dismiss`              | Dismiss the missing-receipt warning                   |

When Redis or Postgres is unreachable, routes that need it answer 503 `{"detail": "Unavailable service"}`.

## Tests

```bash
uv run ruff check . && uv run ruff format --check .
uv run pytest
```

Redis is `fakeredis` and the Google verifier is patched, so no network is needed. The SQL tests need the Postgres
above and use their **own** database, never the dev one:

- `TEST_DATABASE_URL` (a shell variable, not read from `.env`; default
  `postgresql://notinha:notinha@localhost:5432/notinha_test`) is created if missing and migrated by the migration
  runner, so the tests also exercise the migrations.
- Each test starts and ends with every table empty (`schema_version` aside).
- The tests ignore `DATABASE_URL` and `.env`, and refuse a `TEST_DATABASE_URL` that points at the database called
  `notinha`.
- With Postgres down the SQL tests **error**. They are never skipped.

CI runs Ruff and pytest against Postgres 17 on every pull request and push to `master`.

## Deployment

Production is one AWS Lightsail server running Docker Compose (Caddy with automatic HTTPS, the API and Redis), with
a hosted Postgres (Neon). Caddy also serves the built frontend. To host your own, replace the domain in
`deploy/Caddyfile`, then on the server:

```bash
cp .env.example .env     # production values: AWS keys, DATABASE_URL, REDIS_URL=redis://redis:6379/0, COOKIE_SECURE=true
cd deploy                # put the frontend's dist/ in ./site
docker compose build api
docker compose run --rm -e DATABASE_URL="<direct connection string>" api python -m api.migrate
docker compose up -d
```

## Project structure

```
src/
  api/        FastAPI app: auth, invoice, purchases, products, smart_list, background tasks, migrate
  workflow/   LangGraph pipelines: extraction (receipt reading) and smart_list (daily list)
  common/     database pool, settings, logging
db/           schema.sql and numbered migrations
deploy/       Docker Compose and Caddyfile for production
tests/        pytest suite
```

## Operations and internals

### Sending a receipt (async job)

<details>
<summary>Show details</summary>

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

</details>

### Database migrations

<details>
<summary>Show details</summary>

The schema lives in numbered SQL files, `db/migrations/NNNN_name.sql`, applied in order and recorded in the
`schema_version` table:

```bash
PYTHONPATH=src uv run python -m api.migrate   # applies what is pending; uses DATABASE_URL (env or .env)
```

- Every file runs in its own transaction, recorded in the same one: a failing file changes nothing and
  stops the run. An advisory lock makes two runs at once safe.
- **New database** (empty Postgres volume): the Postgres from the [Quick start](#quick-start) runs `db/schema.sql`, the complete current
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

#### Adding a migration

1. Create `db/migrations/NNNN_what_it_does.sql` with the next number (`0005_...`). Plain SQL, no
   `BEGIN`/`COMMIT` (the runner adds the transaction). Data migrations go in the same file.
2. Apply the same change to `db/schema.sql` and add the file name (without `.sql`) to its
   `INSERT INTO schema_version`.
3. Run `uv run pytest tests/test_migrate.py`: it fails if `schema.sql` and baseline + migrations disagree.
4. Never edit a migration that was already merged: add a new one.

The transaction has two limits: `CREATE INDEX CONCURRENTLY` can't run inside it (run it by hand), and a value
added with `ALTER TYPE ... ADD VALUE` can't be used in the same file.

</details>

### Database connections

<details>
<summary>Show details</summary>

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

</details>

### Lista Inteligente (daily run)

<details>
<summary>Show details</summary>

Once a day, `workflow/smart_list` rewrites each user's list of what they probably need to buy.
The list is also rewritten after every receipt (in the background, only for that user).

Users are processed `SMART_LIST_WORKERS` at a time (a user failing is logged and doesn't stop the others;
the exit code and the Lambda result count the failures). Run it by hand (uses `DATABASE_URL` from `.env`):

```bash
PYTHONPATH=src uv run python -m workflow.smart_list
```

It needs the migrations applied (see [Database migrations](#database-migrations)).

#### Deploy (AWS Lambda + EventBridge)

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

</details>

### Barcode cache

<details>
<summary>Show details</summary>

Upload looks each valid barcode up in the `gtins` table, and searches the new ones on Tavily.
A wrong entry is fixed by deleting it (`DELETE FROM gtins WHERE gtin = '0789…'`): the next receipt searches it again.

The cache is the only catalog shared by every user, and it holds the validated values (name, brand, size,
category), never a row of a user's product. **Stores and products are per user** (`user_id`): each user's save
creates or reuses their own product from the cache values, and one user's receipt can't rename another's store
or add products to another's picker. Brands stay global: a brand's identity is its normalized name, so a user
only chooses the spelling of a brand that is just a name plus a logo the system searches.

</details>

### Logs

<details>
<summary>Show details</summary>

Both processes log to stderr at `LOG_LEVEL` (default `INFO`); unhandled errors and the 503s (database or
Redis down) are logged with their traceback. There is no error-tracking service; Sentry would be the next
step if the logs stop being enough.

</details>
