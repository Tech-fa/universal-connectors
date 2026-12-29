# Deployment

`docker compose up` starts the whole install: one `app` container and one Postgres 16 `db` container. The Vue app, the management API, and the connector paths are served by that one app process on one port. There is no separate frontend server, queue, or cache. See [`docker-compose.yml`](../../docker-compose.yml), [`Dockerfile`](../../Dockerfile), and [What runs by itself](background.md).

The image is built in two stages. Node builds the Vue app. A slim Python image installs the backend, copies the built files, and runs `connectors serve` as a normal user, not root. See [`Dockerfile`](../../Dockerfile).

Every merge to `main` that changes what is in the image publishes it to Docker Hub as `techfa22/universal-connectors`, once CI passed, for amd64 and arm64. It gets the tag `latest` and a version. The version is counted from git: the one in `backend/pyproject.toml`, plus one for each such merge since that line changed. The release is tagged `v<version>`. See [`.github/workflows/image.yml`](../../.github/workflows/image.yml) and [`scripts/release_version.py`](../../scripts/release_version.py).

The [`buho/`](../../buho/buho.json) folder lets Buho install the published image on a server. Buho writes the settings, runs [`install.sh`](../../buho/install.sh), and can turn on HTTPS with [`https.sh`](../../buho/https.sh): nginx with a Let's Encrypt certificate, and the app reachable only through it. nginx replaces `X-Forwarded-For`, because the app trusts the first address in it.

Postgres is the only datastore. Records, jobs, sync state, and the API call log live there. The `db` service keeps its files in the `postgres-data` volume. Compose does not publish the Postgres port, so the database is not open to the network by default. The app reaches it at host `db` on the compose network. See [`docker-compose.yml`](../../docker-compose.yml) and [Settings](settings.md).

Both services have health checks. The app check calls `GET /api/health`. Compose waits until Postgres accepts connections before it starts the app. See [`docker-compose.yml`](../../docker-compose.yml).

One install serves one organization. Every signed-in person sees every integration. There is no organization or tenant table. See [Who may do what](access.md) and [`README.md`](../../README.md).

Losing every master key makes stored credentials unrecoverable. Back up the database dump and `MASTER_KEYS` together, and restore both. Restore starts Postgres, waits until it is healthy, then loads the dump. The commands are in [`README.md`](../../README.md). See [Secrets](secrets.md).

HTTPS is terminated by a reverse proxy in front of the app. Set `PUBLIC_URL` to the public `https` address and `TRUSTED_PROXIES` to the proxy. See [Settings](settings.md).
