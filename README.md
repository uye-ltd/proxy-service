# proxy-service

Internal service that stores proxies and proxy groups and serves them to other services.

## Stack

- **[FastAPI](https://fastapi.tiangolo.com/)** + **[Uvicorn](https://www.uvicorn.org/)** — async web framework and server
- **[Pydantic Settings](https://docs.pydantic.dev/latest/concepts/pydantic_settings/)** — environment-based configuration
- **[structlog](https://www.structlog.org/)** — structured JSON logs; console output in development
- **[SQLAlchemy](https://www.sqlalchemy.org/)** + **[Alembic](https://alembic.sqlalchemy.org/)** — PostgreSQL storage and migrations
- **[Prometheus client](https://prometheus.github.io/client_python/)** + **[OpenTelemetry](https://opentelemetry.io/)** — metrics and optional traces
- **[uv](https://docs.astral.sh/uv/)** — package management and build backend
- **[Ruff](https://docs.astral.sh/ruff/)** — linting and formatting
- **[MyPy](https://mypy.readthedocs.io/)** — strict type checking
- **[pytest](https://docs.pytest.org/)** + **[pytest-xdist](https://github.com/pytest-dev/pytest-xdist)** + **[pytest-randomly](https://github.com/pytest-dev/pytest-randomly)** — parallel tests in random order with coverage enforcement
- **[import-linter](https://import-linter.readthedocs.io/)** — layer boundary contracts
- **[poethepoet](https://poethepoet.natn.io/)** — task runner
- **[commitizen](https://commitizen-tools.github.io/commitizen/)** — Conventional Commits + automated versioning and CHANGELOG
- **[ProperDocs](https://properdocs.org/)** + **[Material for MkDocs](https://squidfunk.github.io/mkdocs-material/)** — documentation site

## Requirements

- Python 3.14+ (uv installs the version from `.python-version`)
- [uv](https://docs.astral.sh/uv/)
- Docker with Compose, optional, for containers and local databases

## Getting Started


```bash
cp .env.example .env
uv sync --all-extras --all-groups
uv run poe serve
curl http://127.0.0.1:8000/live
curl http://127.0.0.1:8000/ready
```

The service starts without a database. Set `APP_POSTGRES_ORM__DSN` to enable storage; it needs the `postgres-orm` extra. See [storage](docs/storage.md).

The OpenAPI schema is served at `/docs` outside production. See [architecture](docs/architecture.md) for the request flow.

## Architecture

HTTP routes call use cases in `app.services`; infrastructure implements service ports and is wired through HTTP dependencies. Import contracts enforce these boundaries. See [architecture](docs/architecture.md).

## Development

Run development tasks with [poethepoet](https://poethepoet.natn.io/):

```bash
uv run poe check        # format check, lint, import contracts, type check, tests
uv run poe quick        # lint, import contracts, type check
uv run poe test-live    # tests/integration against PostgreSQL (needs APP_POSTGRES_ORM__DSN)
uv run poe fmt          # rewrite formatting
uv run poe docs         # serve the docs locally (ProperDocs)
uv run pre-commit install
```

[AGENTS.md](AGENTS.md) holds the rules for coding agents; area rules live in `docs/agents/`, which mirrors the repository tree. Claude Code hooks in `.claude/` format and autofix the Python file just edited and run `poe quick` at the end of a turn when Python files changed. Personal overrides go in `.claude/settings.local.json`, which is git-ignored.

## Docs

```bash
uv run --all-extras --group docs properdocs serve
uv run --all-extras --group docs properdocs build --strict
```

Source is in `docs/`. ProperDocs generates the API reference from public docstrings and the configuration page from `Settings`. The release workflow deploys the site to GitHub Pages.

## Versioning & Changelog

This project uses [Conventional Commits](https://www.conventionalcommits.org/) enforced by a `commit-msg` pre-commit hook.

```bash
uv run cz bump
git push origin main --tags

uv run cz changelog --dry-run
```

Bump type is inferred automatically: `fix:` → patch, `feat:` → minor, `feat!:` / `BREAKING CHANGE` → major (minor while the version is `0.x`). `cz bump` creates the tag locally; pushing it starts the release workflow.

## Configuration

`app.config.Settings` defines defaults in code and reads `APP_*` environment variables and `.env`. Storage settings are nested with `__`, for example `APP_POSTGRES_ORM__DSN`; the database is enabled when its DSN is set. Secrets are `SecretStr` values; see [Credentials](#credentials). CORS defaults to no browser origins and trusted hosts default to localhost; add your external hostname to `APP_ALLOWED_HOSTS`. OpenAPI docs are disabled when `APP_ENVIRONMENT=production` unless `APP_DOCS_ENABLED=true`. See [.env.example](.env.example) and the generated configuration page in the documentation site.

## Credentials

Secret settings are `SecretStr` values, masked in logs and reprs. Set them in the untracked `.env` or in your deployment secret store, never in the repository.

| Variable | How to obtain it |
| --- | --- |
| `APP_POSTGRES_ORM__DSN` | SQLAlchemy URL of a PostgreSQL database, `postgresql+psycopg://USER:PASSWORD@HOST:5432/DB`. Create the role and database (`CREATE ROLE ... LOGIN PASSWORD '...'`; `CREATE DATABASE ... OWNER ...`), or use the managed provider's connection string with the `+psycopg` driver. Also used by Alembic migrations |

For a local database, the `postgres` profile in `compose.dev.yml` starts PostgreSQL with the development credentials shown in `.env.example`. Do not reuse them in production. URL-encode special characters in passwords.

## Project Structure

```text
src/app/services/       use cases, service types, errors, and ports for external services
src/app/api/            HTTP routes, schemas, error handlers and dependency wiring
src/app/infra/storage/  database client and repository adapters
src/app/config/         Pydantic Settings with environment overrides and code defaults
src/app/core/           logs, middleware, problem details, metrics, tracing
migrations/             Alembic environment
compose.yml             production VPS service and migration job
compose.dev.yml         development override with hot reload and a PostgreSQL profile
```

## CI/CD

`.github/workflows/ci.yml` runs on every push and pull request. The `test` job runs on Ubuntu only because the service targets Linux. Jobs cover formatting, lint, import-linter contracts, strict MyPy, tests with a 95% coverage gate, tests against the lowest allowed direct dependencies, a migrated PostgreSQL integration test with `alembic check`, package, docs, and container builds with a container smoke test, a dependency audit, and an image vulnerability scan (CRITICAL/HIGH with an available fix).

`.github/workflows/release.yml` runs on version tags (`v*`) or via `workflow_dispatch`. It runs CI first and checks that the tag matches the project version. Tags then publish an amd64/arm64 image to GHCR and the ProperDocs site to GitHub Pages; manual runs only build and scan the image. Set Pages Source to **GitHub Actions** and allow `v*` tags in the `github-pages` environment.

## Docker and Deployment

For hot reload, optionally with a local database:

```bash
cp .env.example .env
docker compose -f compose.yml -f compose.dev.yml up --build
docker compose -f compose.yml -f compose.dev.yml --profile postgres up --build
```

For a VPS, set `IMAGE_REF=ghcr.io/uye-ltd/proxy-service:0.1.0` and the production settings in `.env`, then run `docker compose pull && docker compose up -d`. The service binds to `127.0.0.1:8000` on the host. Put your reverse proxy in front of that address and **block `/metrics`** from public access. See the [deployment guide](docs/deployment.md).

## Author

Igor Lashkov — rwrotson@yandex.ru
