# proxy-service

Internal service that stores proxies and proxy groups and serves them to other services.

Consumers call `GET /api/v1/groups/{slug}/proxies`. Administrators use the interface at `/admin`, which shares the same network access and has no login.

[Getting Started](getting_started.md) covers local use. See [Architecture](architecture.md), [Storage](storage.md), and [Deployment](deployment.md) for their respective components.
