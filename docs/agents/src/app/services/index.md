# services layer

Use cases, transport-independent types, errors, and ports.

- `src/app/services/` holds use cases, transport-independent types, errors, and ports (`Protocol` interfaces). It never imports FastAPI, settings, or database drivers; import-linter enforces it.
- Express a port in service terms, beside the use case that needs it, without driver types.
- `models.py` holds validated value objects whose error messages never contain the rejected value; `ports.py` holds the shared repository, unit-of-work, and checker ports.
- `routing.py` builds gateway routes and orders proxies (`Rotation`); it keeps turns, cooldowns, and the primary proxies of sticky groups and of their instances in memory.
- `consumers.py` derives consumer names from container names; `Sightings` collects connecting containers until the worker stores them. A consumer is called a "service" only in the interface.
- Expected failures raise a `ServiceError` subclass (`NotFoundError`, `ConflictError`, `InvalidInputError`, `UnavailableError` in `services/errors.py`); define feature-specific subclasses next to the feature. Add a new error kind to the [error handlers](../api/index.md) and to the architecture docs.
- A use case decides which operations form one transaction; the unit of work commits or rolls back. Do not commit inside individual repository methods.
- Test use cases with fakes from `tests/fakes.py`, without FastAPI or a database.
