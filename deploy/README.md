# Deploying biobb_mcp at MMB

Everything the hosted server needs: two containers, one systemd timer and two nginx locations. There is no
database and no cron job, and the servers make no outbound connections.

| Piece | File | Runs as | Published at |
|---|---|---|---|
| `production` container | `compose.yml` | `ghcr.io/bioexcel/biobb_mcp:production`, 127.0.0.1:8000 | `https://mmb.irbbarcelona.org/biobb-mcp/` |
| `staging` container | `compose.yml` | `ghcr.io/bioexcel/biobb_mcp:staging`, 127.0.0.1:8001 | `https://mmb.irbbarcelona.org/biobb-mcp-staging/` |
| Updater | `biobb-mcp-update.service` + `.timer` | systemd, every 5 min: `docker compose pull` + `up -d` | |
| Reverse proxy | `nginx.conf` | your nginx: TLS, rate limit, proxy | |

Each container is the whole application:
- the MCP endpoint at `/mcp`;
- the landing page at `/`;
- `/health`;
- the generated projects at `/downloads/<id>/<file>`.

Projects are stored in a named Docker volume, about 100 KB each, and the server deletes them after 30 days
(2 on staging). There is nothing to back up: users can regenerate a project at any time.

## How a release reaches production

```
GitHub Actions: release vX.Y.Z
  ├─ builds ghcr.io/bioexcel/biobb_mcp:vX.Y.Z and moves :staging to it
  │     this host's timer pulls :staging within 5 minutes and recreates the staging container
  ├─ waits until https://mmb.irbbarcelona.org/biobb-mcp-staging/health reports X.Y.Z (up to 20 min)
  ├─ runs scripts/smoke_test.py against staging
  └─ only if it passes: moves :production to vX.Y.Z
        this host's timer pulls :production within 5 minutes and recreates the production container
```

GitHub never connects to this host: it only moves image tags, and the host pulls them. A release that
fails on staging never reaches production. Releases come from the daily catalog update, when BioBB packages
or workflows change, or from a manual run of the Release workflow.

## Requirements

- Linux on amd64 (the image is built for linux/amd64 only).
- Docker Engine with the Compose v2 plugin (`docker compose version`).
- Outbound HTTPS from the host to `ghcr.io` and `pkg-containers.githubusercontent.com`, for the pulls.
- About 300 MB of disk per image version. The containers are capped at 1 GB (production) and 512 MB (staging) of memory.
- The staging location must be reachable from the internet, because the smoke test runs on GitHub's runners.
  It is not advertised and sends `X-Robots-Tag: noindex`.

## Install

```console
# 1. Files
sudo mkdir -p /srv/biobb-mcp
base=https://raw.githubusercontent.com/bioexcel/biobb_mcp/main/deploy
sudo curl -fsSL -o /srv/biobb-mcp/compose.yml $base/compose.yml
sudo curl -fsSL -o /etc/systemd/system/biobb-mcp-update.service $base/biobb-mcp-update.service
sudo curl -fsSL -o /etc/systemd/system/biobb-mcp-update.timer $base/biobb-mcp-update.timer

# 2. Stop the instance you run today if it listens on 127.0.0.1:8000, then start both containers
cd /srv/biobb-mcp && sudo docker compose up -d
sudo docker compose ps          # both "healthy" after ~30 s

# 3. Updates
sudo systemctl daemon-reload
sudo systemctl enable --now biobb-mcp-update.timer
systemctl list-timers biobb-mcp-update.timer
```

4. **Proxy:** add the `limit_req_zone` line from `nginx.conf` to the `http {}` block, and the two `location`
   blocks to the `server {}` block of mmb.irbbarcelona.org, replacing the current `/biobb-mcp/` one. Then run
   `sudo nginx -t && sudo systemctl reload nginx`.
5. **Check:**
   ```console
   curl -fsS https://mmb.irbbarcelona.org/biobb-mcp/health
   curl -fsS https://mmb.irbbarcelona.org/biobb-mcp-staging/health
   ```
   From a checkout of this repository, `python scripts/smoke_test.py <url>` generates and downloads a project.
6. **Tell GitHub where staging is,** so releases are promoted (a maintainer of the repository):
   ```console
   gh variable set STAGING_URL -R bioexcel/biobb_mcp --body https://mmb.irbbarcelona.org/biobb-mcp-staging
   ```

**First install only:** `:production` is created by the first promotion, so it may not exist yet
(`docker buildx imagetools inspect ghcr.io/bioexcel/biobb_mcp:production` says "not found"). Until then,
pin production to the release `:staging` points to (`curl -fsS http://127.0.0.1:8001/health` gives its
version) in `/srv/biobb-mcp/compose.override.yml`. Compose reads that file on its own, timer runs included:
```yaml
services:
  production:
    image: ghcr.io/bioexcel/biobb_mcp:vX.Y.Z
```
Once `:production` exists, delete the file and run `sudo systemctl start biobb-mcp-update.service`.

## Operate

| Task | Command (in `/srv/biobb-mcp`) |
|---|---|
| Which version is live | `curl -fsS https://mmb.irbbarcelona.org/biobb-mcp/health` |
| Logs | `sudo docker compose logs -f production` (access log lines: method, path, status) |
| Restart | `sudo docker compose restart production` |
| Update now | `sudo systemctl start biobb-mcp-update.service` |
| Pause updates | `sudo systemctl stop biobb-mcp-update.timer` (`start` to resume) |
| Last update run | `journalctl -u biobb-mcp-update.service -n 20` |
| Space used by projects | `sudo docker system df -v \| grep bundles` |

**Rollback:**
- **On this host, immediately:** pin the previous version in `compose.override.yml`, as for the first install,
  and run `sudo docker compose up -d`. The timer keeps that pin until you delete the file. Leave `compose.yml`
  as the copy from the repository.
- **For good:** a maintainer moves the tag back:
  `docker buildx imagetools create -t ghcr.io/bioexcel/biobb_mcp:production ghcr.io/bioexcel/biobb_mcp:vX.Y.Z`.

**Security settings of the containers:**
- they run as an unprivileged user (uid 10001) on a read-only root filesystem;
- all capabilities are dropped, with `no-new-privileges` and a process limit;
- the only writable places are the project volume and a `/tmp` tmpfs;
- they listen only on 127.0.0.1;
- the logs rotate at 3 × 10 MB.

**Rate limit** (`nginx.conf`): 10 requests per second per client IP, with bursts of 100. Clients over it get a
`429` response. Keep it generous: claude.ai and ChatGPT connectors call the server from their providers'
shared addresses, so many users can arrive from one IP. If this nginx is behind another proxy or a load
balancer, configure `real_ip_header` and `set_real_ip_from` first, or every user shares the proxy's IP.
