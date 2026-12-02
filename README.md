# Notinha · API

FastAPI backend for Notinha. Login is "Sign in with Google": the frontend sends the Google ID token to
`POST /auth/google`, the API verifies it and keeps its own session in Redis, delivered in an
`HttpOnly` cookie (`session`, 7 days).

## Run

1. Start Redis from the parent folder (`~/dev/notinha/`):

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

3. Start the API (serves on http://localhost:8000):

   ```bash
   uv run fastapi dev src/api/main.py
   ```

## Test

```bash
uv run pytest
```

Tests use `fakeredis` and a patched Google verifier, so they need neither Redis nor network.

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

It needs the tables and the column added to `db/schema.sql`, which only runs on an empty Postgres
volume. To keep the data of an existing database, apply just the new part (from the parent folder):

```bash
docker compose exec -T postgres psql -U notinha -d notinha < notinha_api/db/upgrade_smart_list.sql
```

Databases created before the list v2 (product names grouped into items by the LLM) also need:

```bash
docker compose exec -T postgres psql -U notinha -d notinha < notinha_api/db/upgrade_smart_list_v2.sql
```

### Deploy (AWS Lambda + EventBridge)

The Lambda can't reach a Postgres on your machine: it needs a hosted database (Supabase/Neon) with
`db/schema.sql` applied.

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

Upload looks each valid barcode up in the `gtins` table, and searches the new ones on Tavily. To add the
table to an existing database (from the parent folder):

```bash
docker compose exec -T postgres psql -U notinha -d notinha < notinha_api/db/upgrade_gtin_cache.sql
```

A wrong entry is fixed by deleting it (`DELETE FROM gtins WHERE gtin = '0789…'`): the next receipt searches it again.
