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

- Runs as UID 10001 with a read-only root filesystem and a `/tmp` tmpfs, logs to stdout, and uses `/live` as its healthcheck. One Uvicorn worker serves HTTP and runs the background checks; do not start several replicas, because each would check every proxy.
- When `APP_POSTGRES_ORM__MIGRATION_DSN` is set, the entrypoint applies migrations as the schema owner, removes the variable, and starts the application with the DML-only `APP_POSTGRES_ORM__DSN`. Keep migrations compatible with the previous image, because a rollback does not undo them.
- `APP_POSTGRES_ORM__POOL_SIZE` plus `APP_POSTGRES_ORM__MAX_OVERFLOW` must stay below the connection limit of the database.

## Network access

The service has no authentication. Access is limited by the network:

- Containers on the server join `proxy-net` and call `http://proxy-service:8000`.
- infra-edge serves `https://proxy.uye.rocks` to the LAN and VPN only, terminates TLS, and blocks `/metrics`.

`APP_ALLOWED_HOSTS` must list both names; it also protects against DNS rebinding. The admin interface rejects changes that come from other sites.

## Encryption key

Ansible generates `APP_ENCRYPTION_KEY` on the server once. Database backups do not include it. Keep a copy in a password manager: without it the stored proxy passwords cannot be recovered.
