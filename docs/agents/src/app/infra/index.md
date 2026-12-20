# infra layer

Storage clients, readiness checks, and adapters for service ports.

- `src/app/infra/storage/` contains the async database client, readiness checks, and adapters for service ports. It never imports FastAPI, Starlette, or `app.api`.
- Each backend is a `BackendSpec` entry in `BACKENDS` (`base.py`). Its module provides `async def create_handle(settings) -> StorageHandle`, and the spec name matches the `Settings` field and the readiness metric label. `StorageManager` creates configured clients, registers cleanup as each one is created, probes readiness concurrently, and closes everything at shutdown.
- `registry.py` implements the proxy and group repositories and `PostgresUnitOfWork`, which owns one session per use and reports lost connections as `UnavailableError`. `AppContainer.unit_of_work_factory()` builds it.
- `crypto.py` encrypts proxy passwords. Only `registry.py` sees ciphertext; services work with plain values. `Endpoint.password` is excluded from `repr`.
- `proxy_checker.py` never raises: every failure becomes a `CheckResult` category. `ConnectionTracker` closes connections that httpcore2 leaves open after a failed SOCKS handshake; `tests/integration/test_proxy_checker.py` covers it with real loopback proxies.
- `gateway/` is the forward proxy on `asyncio` streams. `Gateway.apply()` matches listeners to routes; `Gateway.handle()` serves one connection. Every proxy failure becomes an `UpstreamError` with a bounded reason; `blames_proxy` decides whether `Rotation` postpones the proxy, and `final` forbids a retry. Never connect to a target directly, and never log targets or exception text.
- `gateway/clients.py` recognises clients of the shared port. Pass a fake `lookup` to `Gateway` in tests.
- Text from clients reaches requests to proxies only through `make_target()` and `parse_head()`, which reject line breaks.
- `tests/infra/gateway/` runs the gateway over socket pairs without the network; `tests/integration/test_gateway.py` covers TCP, TLS, and listeners.
- To add a backend: a nested settings model and optional `Settings` field, a storage module, a `BackendSpec` in `BACKENDS`, and a project extra. Import driver modules lazily so the base install works without extras. Update `.env.example`, README, and `docs/storage.md`.
- Adapters implement ports defined in `app/services/`. PostgreSQL adapters use `models.py` and `postgres_orm.py`; see the [migrations guide](../../../migrations/index.md).
- Client creation must not require a reachable server at startup; an outage affects `/ready` only.
- Adapter behavior shared by every implementation belongs in `tests/contracts/`; stub clients with `fake_backends`.

## Decisions

- Container names are looked up for every connection without a cache: Docker answers in about a millisecond, and a reused address must not inherit a group.
- The gateway is implemented here instead of running a separate proxy server: routes come from the database, and the expected load is low.
- A plain HTTP connection carries one request, so each request gets its own proxy and no connection state is shared.
