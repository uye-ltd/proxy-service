# Architecture and layer boundaries

## Layers

| Layer | Location | Responsibility | Allowed inward imports |
| --- | --- | --- | --- |
| Services | `app/services/` | Use cases, their transport-independent types, errors, and ports (`Protocol` interfaces) | Services and Python standard library |
| Admin interface | `app/web/` | Server-rendered pages, forms, same-origin check | API dependencies and services |
| HTTP interface | `app/api/v1/`, `app/api/errors.py` and other routers | Pydantic wire schemas, status codes, error mapping and thin HTTP handlers | Services and result types |
| Infrastructure | `app/infra/` (`storage/` for the current clients, `gateway/` for the forward proxy) | External clients, connection lifecycle, readiness, and concrete adapters for service ports | Service ports, types, and configuration |
| Composition | `app/main.py`, `app/container.py`, and `app/api/dependencies/` | Build the FastAPI app and connect HTTP dependencies to concrete adapters | All layers as needed |
| Configuration | `app/config/` | Typed Pydantic Settings, environment loading, and code defaults | No business-layer dependency |
| Shared operational support | `app/core/` | Logging, ASGI middleware, problem details, metrics, and tracing | No business-layer, HTTP-router, or infrastructure dependency |

Business dependencies follow **HTTP → services ← infrastructure**. Services define ports without importing FastAPI, settings, or database drivers. Infrastructure implements those ports without importing HTTP code. `app/main.py` and `app/api/dependencies/` connect the layers; routers call use cases through that wiring.

### Rules

- A module or package whose name starts with `_` is imported only by modules in the same package and its subpackages.
- Services import no FastAPI, Starlette, Pydantic Settings, storage drivers, or other application layers. Infrastructure imports no HTTP code. Configuration and `app/core/` import no business, HTTP, or infrastructure code (`core` and `config` are the lowest layers).
- A new third-party dependency belongs to the lowest layer that needs it; a storage driver belongs to its backend's extra and is imported lazily so the base install works without it.
- Every package with more than one module has an exhaustive `layers` contract: a new module must be added to it.
- Packages installed only as transitive dependencies are not imported directly.
- Code outside the package imports only the public modules: scripts in `docs/` use `app.config.settings`.

Import-linter checks these boundaries with `uv run poe lint-imports`; contracts are in `pyproject.toml`. Each package with several modules has an exhaustive `layers` contract, so a new module must be added to it; packages installed only transitively cannot be imported directly.

`app.config.Settings` holds defaults in code and reads `APP_*` values from `.env` and the process environment. `create_app()` loads a fresh settings instance unless one is supplied explicitly. During lifespan, it opens the storage manager and yields an `AppContainer` with settings and storage as lifespan state, which Starlette copies into each `request.state`. HTTP providers resolve that container from the current `Request`, so two application instances have separate resources. Lifespan closes resources on shutdown, including after a failed startup. FastAPI `dependency_overrides` remain available to tests and are never changed by startup code.

## A request through the layers

1. An `app/api/` router validates HTTP input and calls a use case in `app/services/`. It maps the returned value to a Pydantic response model. Expected failures are raised as service errors (`NotFoundError`, `ConflictError`) and rendered by `app/api/errors.py` as RFC 9457 `application/problem+json` responses with the request ID.
2. The use case applies business rules. If it needs persistence, it accepts a port defined in `app/services/`, not a driver client.
3. An adapter in `app/infra/storage/` implements the port. A dependency in `app/api/dependencies/` constructs or retrieves that adapter from lifespan-managed clients through the storage provider.
4. `app/main.py` owns process-level setup and shutdown. The operational `/live`, `/ready`, and `/metrics` routes may access infrastructure state directly because they are not business use cases.

## Proxy checks

`app/worker.py` runs `check_enabled_proxies()` at startup and then every `APP_CHECK__INTERVAL` seconds when a database is configured. `HttpProxyChecker` requests `APP_CHECK__URL`, a service that returns the caller's IP address, through each proxy. The check button uses the same checker for one proxy, enabled or not. No transaction is open during a network request. A failed run, for example while the database is down, is logged and repeated after the interval.

Checks connect to the configured proxy addresses and send their credentials there. Failures are stored as categories (`timeout`, `proxy`, `connection`, `response`); exception texts are neither stored nor logged because they can contain addresses or credentials.

## Gateway

`run_gateway()` in `app/worker.py` loads the groups, their enabled proxies, and their consumers every `APP_GATEWAY__REFRESH_INTERVAL` seconds and opens or closes ports to match. While the database is unavailable, the last loaded routes stay in use. Open connections survive a port change but not a restart of the service.

| Module of `app/infra/gateway/` | Responsibility |
| --- | --- |
| `server.py` | Listeners, choice of the group, failover, metrics, and logs |
| `clients.py` | Container and consumer name of a client address |
| `upstream.py` | Connections through HTTP, HTTPS, and SOCKS5 proxies |
| `protocol.py` | Requests from clients and error replies |
| `relay.py` | Copying bytes, the idle timeout, and closing connections |

A connection to the port of a group uses that group. On the shared port (`APP_GATEWAY__SHARED_PORT`) the gateway looks up the host name of the client address for every connection, so an address that moves to another container never keeps the old group. Docker answers with `<container>.<network>`; `consumer_name()` in `app/services/consumers.py` removes the instance number. A client without a usable name or without an assigned group receives 503. `Sightings` collects the names in memory, and `run_gateway()` stores new containers at the next refresh and the time of the last connection once a minute. Containers that have not connected for an hour are no longer listed.

The first byte of a connection selects SOCKS5 or HTTP. `CONNECT` and SOCKS5 open a tunnel. A plain `http://` request carries one exchange per connection, and its connection headers are removed. UDP, and therefore HTTP/3, is not supported.

`Rotation` in `app/services/routing.py` takes turns between the proxies of a group. Proxies that failed their latest check or a recent connection come last, so they are used only when nothing else works.

A sticky group (`Group.sticky`) keeps one primary proxy first instead. When the primary fails its check, is postponed, or leaves the group, the first reliable proxy replaces it and stays primary after the old one recovers. A connection that the primary cannot carry to its target uses another proxy without replacing the primary. The primary is kept in memory: after a restart it is the first reliable proxy by address, so the external IP address can change once.

A consumer with `per_instance` gives each of its containers its own primary in a sticky group: a new container takes the reliable proxy that the fewest other containers keep. The primary belongs to the container name, so it survives a recreated container, and is released after a day without connections.

One connection tries up to `APP_GATEWAY__ATTEMPTS` proxies:

| Failure | Next proxy is tried | Proxy is postponed for `APP_GATEWAY__COOLDOWN` |
| --- | --- | --- |
| The proxy is unreachable, rejects the login, or breaks the protocol | Yes | Yes |
| The proxy cannot reach the target, closes the connection, or does so too slowly | Yes | No, because the target may be at fault |
| A plain HTTP request was sent, but no response arrived | Only for `GET`, `HEAD`, and `OPTIONS` without a body, and not after a timeout | No |
| Data has started to flow | No | No |

The client receives 502 when every attempt failed and 503 when the group has no enabled proxies or the consumer has no group; SOCKS5 clients receive reply codes 4 and 1. The gateway never connects to a target directly and never resolves its name. It therefore neither reveals the server's address nor gives access to internal services.

## Errors

Use cases raise service errors; `app/api/errors.py` renders them as RFC 9457 `application/problem+json` responses.

| Error | Base class | HTTP status |
| --- | --- | --- |
| `ServiceError` | `Exception` | Base for expected use-case failures; has no handler of its own |
| `NotFoundError` | `ServiceError` | 404 |
| `ConflictError` | `ServiceError` | 409 |
| `InvalidInputError` | `ServiceError` | 422 |
| `UnavailableError` | `ServiceError` | 503 |

Request validation failures return 422, other HTTP exceptions keep their status, and unhandled exceptions return 500; a missing or unavailable backend returns 503. Add a `ServiceError` subclass and one `ERROR_STATUS` entry in `app/api/errors.py` for each new kind of expected failure; subclasses inherit the status of the nearest mapped base class.

## Adding a feature

- Put use cases and their transport-independent rules and types in `app/services/`.
- Define a `Protocol` beside the use case when it needs persistence or an external service. Express it in service terms, without driver types.
- Implement that port in `app/infra/storage/` or another `app/infra/` package. Register its client lifecycle in the app lifespan and expose the adapter through `app/api/dependencies/`.
- Add request/response schemas and a thin router in `app/api/v1/`, and include it in `app/api/v1/__init__.py`. Document extra error statuses with `problem_responses(404)`. Test use-case behavior without FastAPI or a database; test the HTTP mapping separately.

## Background tasks

Tasks created during a request inherit its context, including the structlog `request_id`. Start lifespan-scoped tasks with `context=contextvars.Context()` so request IDs do not leak into their logs:

```python
task = asyncio.create_task(worker(), context=contextvars.Context())
```

## Resource and transaction ownership

- `app/infra/storage/` creates configured clients and registers cleanup as each client is created. The app lifespan owns the manager and closes it on shutdown or failed startup. A failed close is logged while cleanup continues for the other clients.
- Each backend is a typed `BackendSpec` in `app/infra/storage/base.py`; `StorageManager.get(SPEC)` returns its client and owns the lifecycle. HTTP providers use it through `AppContainer.unit_of_work_factory()`, translate missing or unavailable resources into 503 responses, and acquire request-scoped sessions. A use case decides which operations form one transaction; the concrete adapter or unit of work performs the commit or rollback. Do not commit inside each CRUD method.
- A use case commits before the route returns its response. A unit of work rolls back any still-active transaction on exit, including after an exception.

The base app must not require a database or credentials at startup.
