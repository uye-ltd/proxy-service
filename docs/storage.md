# Storage

The application starts without a database. Setting `APP_POSTGRES_ORM__DSN` enables the PostgreSQL client and requires the `postgres-orm` extra:

```bash
uv sync --extra postgres-orm
docker compose -f compose.yml -f compose.dev.yml --profile postgres up -d postgres
```

The local server uses the credentials shown in `.env.example`; inside the dev `api` container use `postgres` as host. Pool and timeout settings are listed on the configuration page. The DSN is a `SecretStr`, so it is masked in logs and settings reprs.

The client factory lives in `src/app/infra/storage/`; it initializes during lifespan and closes at shutdown. Routes get the client through `acquire(storage, POSTGRES_ORM)` in `src/app/api/dependencies/storage.py` and return a 503 problem response when the database is not configured.

`/ready` probes the database with `APP_READINESS_TIMEOUT` (2 seconds by default) and returns 503 while it is unavailable. The result is reused for `APP_READINESS_CACHE_TTL` seconds (5 by default). `/live` does not depend on storage, and startup does not require a reachable server.

## Migrations

```bash
uv run poe migrate
```

ORM models inherit from `app.infra.storage.models.Base` and are imported in `migrations/env.py`. Generate a revision with `uv run alembic revision --autogenerate -m 'add model'`. CI runs `alembic check` after migrating.

Integration tests use the same `APP_POSTGRES_ORM__DSN`. Start a disposable database, apply the migrations, then run `uv run poe test-live`.
