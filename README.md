# proxy-service

Internal forward proxy: services connect to one stable address, and proxy-service picks an external proxy from its pool.

- One address for all services: a service is recognised by its container name and uses the proxy group assigned to it in the admin interface
- A separate gateway port per proxy group, for clients outside Docker; every port accepts HTTP and SOCKS5
- Rotation between the proxies of a group, or one proxy while it works, and failover when a proxy does not work
- Admin interface at `/admin`: proxies, groups, services, entry of a proxy as one URL or as separate fields, import of pasted lists, a check button
- Background checks record status, latency, and exit address of every enabled proxy
- Proxy passwords are encrypted in PostgreSQL

There is no authentication: anyone who reaches the service can use and change proxies. Stored passwords are never shown. Expose it only to trusted networks.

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

- **[Jinja2](https://jinja.palletsprojects.com/)** + **[HTMX](https://htmx.org/)** — admin interface
- **[HTTPX2](https://pypi.org/project/httpx2/)** — availability checks through HTTP, HTTPS, and SOCKS5 proxies

## Requirements

- Python 3.14+ (uv installs the version from `.python-version`)
- [uv](https://docs.astral.sh/uv/)
- Docker with Compose, optional, for containers and local databases

## Getting Started


```bash
cp .env.example .env    # set APP_ENCRYPTION_KEY and uncomment APP_POSTGRES_ORM__DSN
uv sync --all-extras --all-groups
docker compose -f compose.yml -f compose.dev.yml --profile postgres up -d postgres
uv run poe migrate
uv run poe serve
```

Open <http://127.0.0.1:8000>. Without a database the service still starts; its pages and API return 503 and no gateway port is opened.

## Using the gateway

Point every service at the same address:

```yaml
services:
  app:
    environment:
      HTTP_PROXY: http://proxy-service:3128
      HTTPS_PROXY: http://proxy-service:3128
      # Every internal service the app calls directly must be listed.
      NO_PROXY: localhost,127.0.0.1,proxy-service,postgres
    networks: [proxy-net]
networks:
  proxy-net:
    external: true
```

Some programs read only the lower-case `http_proxy`, `https_proxy`, and `no_proxy`; set both when in doubt. The same port accepts SOCKS5 without a login. Use `socks5h://proxy-service:3128`, not `socks5://`, so that the host name is resolved by the external proxy.

Then choose a proxy group for the service under "Services" in the admin interface. A service appears there after its first connection; until it has a group, its connections are refused with status 503. To avoid that, add it by name before its first start. Changes take effect for new connections within a few seconds, without a restart of the service.

The service name is the container name without the instance number: `parser-api-1` and `parser-api-2` are both `parser-api`. All instances share the group. In a group that uses one proxy while it works they also share the proxy, unless "Separate proxy for each instance" is on for the service. A fixed `container_name` such as `worker-2` also loses its number and counts as an instance of `worker`.

Names are recognised only for Docker Compose containers on `proxy-net`, not for Swarm or Kubernetes. Other clients can use the port of a group (8080 to 8199, set in the group) instead: `http://proxy-service:8081`.

By default, every connection uses the next proxy of the group, so the external IP address changes between connections. For sites that bind a login to an IP address, select "Use one proxy while it works" in the group: the address then changes only when the proxy fails or is removed, and possibly once after a restart of the service. See [architecture](docs/architecture.md#gateway) for rotation and failover.

```bash
curl http://127.0.0.1:8000/api/v1/groups
```

```json
[{"slug": "de", "name": "Germany", "proxies": 3, "gateway": "http://proxy-service:8081"}]
```

The OpenAPI schema is served at `/docs` outside production.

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

Source is in `docs/`. ProperDocs generates the API reference from public docstrings and the configuration page from `Settings`.

## Versioning & Changelog

This project uses [Conventional Commits](https://www.conventionalcommits.org/) enforced by a `commit-msg` pre-commit hook.

```bash
uv run cz bump

uv run cz changelog --dry-run
```

Bump type is inferred automatically: `fix:` → patch, `feat:` → minor, `feat!:` / `BREAKING CHANGE` → major (minor while the version is `0.x`). Tags do not start a release.

## Configuration

`app.config.Settings` defines defaults in code and reads `APP_*` environment variables and `.env`. Storage settings are nested with `__`, for example `APP_POSTGRES_ORM__DSN`; the database is enabled when its DSN is set and then requires `APP_ENCRYPTION_KEY`. Secrets are `SecretStr` values; see [Credentials](#credentials). CORS defaults to no browser origins and trusted hosts default to localhost; add your external hostname to `APP_ALLOWED_HOSTS`. OpenAPI docs are disabled when `APP_ENVIRONMENT=production` unless `APP_DOCS_ENABLED=true`. See [.env.example](.env.example) and the generated configuration page in the documentation site.

## Credentials

Secret settings are `SecretStr` values, masked in logs and reprs. Set them in the untracked `.env` or in your deployment secret store, never in the repository.

| Variable | How to obtain it |
| --- | --- |
| `APP_ENCRYPTION_KEY` | Generate it once with `openssl rand -hex 32`. It encrypts proxy passwords in the database. Keep a copy outside the server: database backups do not contain it, and passwords cannot be recovered without it |
| `APP_POSTGRES_ORM__MIGRATION_DSN` | Optional. URL of the role that owns the schema, in the same format as `APP_POSTGRES_ORM__DSN`. When it is set, the container applies migrations before it starts and removes the variable from the application's environment |
| `APP_POSTGRES_ORM__DSN` | SQLAlchemy URL of a PostgreSQL database, `postgresql+psycopg://USER:PASSWORD@HOST:5432/DB`. Create the role and database (`CREATE ROLE ... LOGIN PASSWORD '...'`; `CREATE DATABASE ... OWNER ...`), or use the managed provider's connection string with the `+psycopg` driver. Also used by Alembic migrations |

For a local database, the `postgres` profile in `compose.dev.yml` starts PostgreSQL with the development credentials shown in `.env.example`. Do not reuse them in production. URL-encode special characters in passwords.

## Project Structure

```text
src/app/services/       use cases, service types, errors, and ports for external services
src/app/web/            admin interface: pages, templates, static files
src/app/api/            HTTP routes, schemas, error handlers and dependency wiring
src/app/infra/storage/  database client and repository adapters
src/app/infra/          password encryption and the proxy checker
src/app/infra/gateway/  forward proxy: client protocols, upstream connections, listeners
src/app/worker.py       background checks and the gateway
src/app/config/         Pydantic Settings with environment overrides and code defaults
src/app/core/           logs, middleware, problem details, metrics, tracing
migrations/             Alembic environment
compose.yml             production VPS service and migration job
compose.dev.yml         development override with hot reload and a PostgreSQL profile
```

## CI/CD

`.github/workflows/ci.yml` runs on pull requests and before every release. The `test` job runs on Ubuntu only because the service targets Linux. Jobs cover formatting, lint, import-linter contracts, strict MyPy, tests with a 95% coverage gate, tests against the lowest allowed direct dependencies, a migrated PostgreSQL integration test with `alembic check`, package, docs, and container builds with a container smoke test, a dependency audit, and an image vulnerability scan (CRITICAL/HIGH with an available fix).

`.github/workflows/deploy.yml` runs on every push to `main`: it runs CI, builds and signs `ghcr.io/uye-ltd/proxy-service`, and promotes it to `latest`. The `uye-deploy` executor on the server then installs it, so merging into `main` is a production deployment. See the [deployment guide](docs/deployment.md).

## Docker and Deployment

For hot reload, optionally with a local database:

```bash
cp .env.example .env
docker compose -f compose.yml -f compose.dev.yml up --build
docker compose -f compose.yml -f compose.dev.yml --profile postgres up --build
```

Production is deployed through infra-ansible; see the [deployment guide](docs/deployment.md).

## Author

Igor Lashkov — rwrotson@yandex.ru
