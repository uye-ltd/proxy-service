# Getting Started

## Run locally

Install uv (it provides the Python version in `.python-version`), then:

```bash
cp .env.example .env
uv sync --all-extras --all-groups
uv run poe serve
```

Open <http://127.0.0.1:8000/docs> or try:

```bash
curl http://127.0.0.1:8000/live
curl http://127.0.0.1:8000/ready
```

To use a local database, start it with `docker compose -f compose.yml -f compose.dev.yml --profile postgres up -d postgres`, set `APP_POSTGRES_ORM__DSN=postgresql+psycopg://app:app@localhost:5432/app` and `APP_ENCRYPTION_KEY` (`openssl rand -hex 32`), and run `uv run poe migrate`. The admin interface is at <http://127.0.0.1:8000/admin>.

## Quality checks

```bash
uv run poe check         # fmt-check, lint, lint-imports, typecheck, test
uv run poe quick         # lint, lint-imports, typecheck
uv run poe test-fast     # tests without coverage
uv run --all-extras --group docs properdocs build --strict
uv run pre-commit install
uv run poe agent-docs <path>   # agent docs (docs/agents/) that apply to a path
```

Tests run in parallel (pytest-xdist) and in random order (pytest-randomly prints the seed; reproduce a failure with `uv run poe test-fast -p randomly --randomly-seed=<seed>`). Sockets are blocked (pytest-socket). Integration tests need a migrated database and are collected only with `--live`: run `APP_POSTGRES_ORM__DSN=... uv run poe test-live`. Without the variable, `test-live` fails with a usage error; `poe test` does not collect them.

## Add a route

Put transport-independent business rules, types, and use cases in `src/app/services/`. Create a thin router under `src/app/api/v1/` with Pydantic request and response models, then include it in the versioned router in `src/app/api/v1/__init__.py`. If the use case needs storage, define its port beside the use case and wire an infrastructure adapter through `src/app/api/dependencies/`. Raise a service error such as `NotFoundError` for expected failures; the error handlers turn it into a problem response. See the [architecture guide](architecture.md) for the import rules and request flow.
