# Deployment

## Local development

```bash
cp .env.example .env
docker compose -f compose.yml -f compose.dev.yml --profile postgres up --build
```

The development stage installs all extras and the dev group, mounts `src/`, and reloads on code changes. It binds to host localhost. Run migrations with `docker compose -f compose.yml -f compose.dev.yml run --rm migrate`.

## Release

Every push to `main` runs `.github/workflows/deploy.yml`: CI, then a production image signed with cosign and tagged with the commit SHA, then promotion of the signed digest to `latest`. The `uye-deploy` executor on the server verifies the signature, the branch history, and both tags, starts the image, checks its health, and returns to the previous digest when the check fails. Merging into `main` is therefore a production deployment.

The server configuration is in infra-ansible: the Compose manifest, networks, settings, and the encryption key. Never change it on the server by hand.

## Container

- Runs as UID 10001 with a read-only root filesystem and a `/tmp` tmpfs, logs to stdout, and uses `/live` as its healthcheck. One Uvicorn worker serves HTTP, the gateway, and the background checks; do not start several replicas, because each would check every proxy.
- The image sets `APP_GATEWAY__HOST=0.0.0.0`; outside a container the gateway listens on localhost only. A deployment closes open tunnels.
- When `APP_POSTGRES_ORM__MIGRATION_DSN` is set, the entrypoint applies migrations as the schema owner, removes the variable, and starts the application with the DML-only `APP_POSTGRES_ORM__DSN`. Keep migrations compatible with the previous image, because a rollback does not undo them.
- `APP_POSTGRES_ORM__POOL_SIZE` plus `APP_POSTGRES_ORM__MAX_OVERFLOW` must stay below the connection limit of the database.

## Network access

The service has no authentication. Access is limited by the network:

- Containers on the server join `proxy-net` and use `http://proxy-service:3128` as their proxy. The gateway asks the DNS server of Docker for the container name behind the client address and uses the group assigned to that name; it needs no access to the Docker socket.
- Recognition by name is a convenience, not access control: any container on this network can use every group through its port.
- Never publish the gateway ports (3128 and 8080 to 8199) on the host: they would be an open proxy paid by you.
- `proxy-net` is internal. A container that is only on this network cannot reach the internet except through the gateway; another network with internet access removes that guarantee. proxy-service itself also joins a network with internet access.
- infra-edge serves `https://proxy.uye.rocks` to the LAN and VPN only, terminates TLS, and blocks `/metrics`.

For the admin interface and API, `APP_ALLOWED_HOSTS` must list both names; it also protects against DNS rebinding. The admin interface rejects changes that come from other sites.

## Encryption key

Ansible generates `APP_ENCRYPTION_KEY` on the server once. Database backups do not include it. Keep a copy in a password manager: without it the stored proxy passwords cannot be recovered.
