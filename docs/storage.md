# Storage

The application starts without a database. Setting `APP_POSTGRES_ORM__DSN` enables the PostgreSQL client and requires the `postgres-orm` extra:

```bash
uv sync --extra postgres-orm
docker compose -f compose.yml -f compose.dev.yml --profile postgres up -d postgres
```

The local server uses the credentials shown in `.env.example`; inside the dev `api` container use `postgres` as host. Pool and timeout settings are listed on the configuration page. The DSN is a `SecretStr`, so it is masked in logs and settings reprs.

The client factory lives in `src/app/infra/storage/`; it initializes during lifespan and closes at shutdown. Routes get the client through the unit of work in `src/app/api/dependencies/registry.py` and return a 503 problem response when the database is not configured or not reachable.

`/ready` probes the database with `APP_READINESS_TIMEOUT` (2 seconds by default) and returns 503 while it is unavailable. The result is reused for `APP_READINESS_CACHE_TTL` seconds (5 by default). `/live` does not depend on storage, and startup does not require a reachable server.

## Data

| Table | Contents |
| --- | --- |
| `proxies` | Endpoint, encrypted password, details, on/off switch, latest check |
| `proxy_groups` | Slug, name, unique gateway port, and proxy selection mode; a group without a port serves only the consumers assigned to it |
| `proxy_group_members` | Many-to-many membership; rows disappear with their proxy or group |
| `consumers` | Name, assigned group, separate proxies per instance, containers seen recently, and time of the last connection; deleting the group leaves the consumer unassigned |

A proxy is unique by scheme, host, port, and user name. `password_encrypted` holds a Fernet token made with `APP_ENCRYPTION_KEY`; startup fails when the database is configured without the key. Replacing the key makes stored passwords unreadable, so re-enter them after a change.

`connection_version` grows with every endpoint change. A check result is saved only for the version that was checked, so a slow check cannot describe an edited proxy.

## Migrations

```bash
uv run poe migrate
```

ORM models inherit from `app.infra.storage.models.Base` and are imported in `migrations/env.py`. Generate a revision with `uv run alembic revision --autogenerate -m 'add model'`. CI runs `alembic check` after migrating.

Integration tests use the same `APP_POSTGRES_ORM__DSN`. Start a disposable database, apply the migrations, then run `uv run poe test-live`.
