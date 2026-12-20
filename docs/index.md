# proxy-service

Internal forward proxy that hides a pool of external proxies behind stable addresses.

Consumers set `HTTP_PROXY=http://proxy-service:3128` and are recognised by their container name; the admin interface assigns a proxy group to each. A group can also have its own port. Administrators use the interface at `/admin`, which shares the same network access and has no login.

[Getting Started](getting_started.md) covers local use. See [Architecture](architecture.md), [Storage](storage.md), and [Deployment](deployment.md) for their respective components.
