# .github

CI/CD workflows, releases, Dependabot, and pre-commit hooks.

- `.github/workflows/ci.yml` triggers on pull requests to `main` and `dev`, on push to `dev`, and is reusable via `workflow_call`. Workflow permissions are `contents: read`; actions are pinned to commit SHAs. Parallel jobs:
    - **`quality`** — `poe fmt-check`, `poe lint`, `poe lint-imports`, `poe typecheck`.
    - **`test`** — `poe test` (95% branch coverage) on Ubuntu.
    - **`lowest`** — installs the lowest allowed direct dependencies with the storage extra (`--resolution lowest-direct`) and runs pytest; it checks the declared lower bounds, which the lock does not.
    - **`integration`** — starts PostgreSQL, applies migrations, runs `alembic check`, then `poe test-live`.
    - **`build`** — `uv build`, `properdocs build --strict`, `poe audit`.
    - **`container`** — builds the `production` image and scans it with Trivy (CRITICAL/HIGH vulnerabilities with an available fix fail the job), then smoke-tests it: runs the image detached on port 8000 and polls `/live` (with `Host: localhost`, an allowed host) for up to 30 seconds; it also requests an admin static file; container logs are printed on failure and the container is always removed.
- `.github/workflows/deploy.yml` triggers on push to `main` only. It runs CI first, then:
    - **`publish`** — builds the `production` image, pushes it to GHCR with the commit SHA as its tag and revision label, and signs the digest with cosign (keyless).
    - **`promote`** — verifies the signature and tags the signed digest `latest`.
- The `uye-deploy` executor on the server checks this workflow's identity, the SHA and `latest` tags, and the revision label. Do not rename the workflow file or the image, and do not move `latest` elsewhere.
- Dependabot opens weekly PRs for uv dependencies (`uv.lock`), Docker, Docker Compose, GitHub Actions, and pre-commit hooks (`.github/dependabot.yml`).
- `uv run pre-commit install` installs the pre-commit, commit-msg, and pre-push hooks; `uv run pre-commit run --all-files` runs them on all files.
