# migrations

The Alembic environment for the PostgreSQL ORM models.

- `migrations/` is the Alembic environment for the `postgres-orm` extra; it covers only PostgreSQL ORM models. `alembic.ini` points to it, and mypy checks it.
- ORM models inherit from `app.infra.storage.models.Base` and are imported in `migrations/env.py`.
- Alembic connects with `APP_POSTGRES_ORM__MIGRATION_DSN` when it is set, otherwise with `APP_POSTGRES_ORM__DSN`. In production the container entrypoint applies migrations, so keep each revision compatible with the previous image.
- Add an Alembic revision for every ORM schema change: `uv run alembic revision --autogenerate -m '<message>'`, then review it.
- Verify a revision against a migrated PostgreSQL database: `uv run poe migrate`, `uv run alembic check`, then `uv run poe test-live` with `APP_POSTGRES_ORM__DSN` set. CI runs the same sequence in the `integration` job.
