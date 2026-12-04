# Flip 7 Counter — Deployment & MateBook D14 Ops Guide

Deployment layout for **Huawei MateBook D14 (Ryzen 5 3500U, ~8 GB RAM)** running Ubuntu Server alongside an existing **Jellyfin + \*arr** Docker stack.

---

## 1. One-Time MateBook Host Setup (Ubuntu Server)

### Keep laptop awake with lid closed
Edit `/etc/systemd/logind.conf`:
```ini
HandleLidSwitch=ignore
HandleLidSwitchExternalPower=ignore
```
Apply: `sudo systemctl restart systemd-logind`

### Cap battery charge (60–70%)
Prevents battery swelling during 24/7 plugged-in operation. Check if `huawei-wmi` exposes charge thresholds:
```bash
ls /sys/class/power_supply/BAT0/charge_control_*
```
If present, configure `tlp` (`/etc/tlp.conf`) with `START_CHARGE_THRESH_BAT0=60` and `STOP_CHARGE_THRESH_BAT0=70`. Otherwise set the charge limit in Huawei UEFI/BIOS.

### Add a 4 GB swap file
Safety net for 8 GB RAM so Jellyfin scans or \*arr unpacks never OOM-kill PostgreSQL:
```bash
sudo fallocate -l 4G /swapfile
sudo chmod 600 /swapfile
sudo mkswap /swapfile
sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

### Co-hosting rules with Jellyfin + \*arr
- **Separate Compose stack & network:** Put Flip 7 in `/opt/stacks/flip7/` with its own bridge network—never attach it to Gluetun or any \*arr VPN container.
- **Avoid \*arr ports:** Do not bind `8080`, `8096`, `7878`, `8989`, or `9696`. Bind Flip 7 locally (`127.0.0.1:8700:8000`) or route directly over Docker network to `cloudflared`.
- **Cloudflare Tunnel ToS:** Route **only** lightweight web apps like `flip7.yourdomain.com` through Cloudflare Tunnel. **Never proxy Jellyfin video streaming through Cloudflare's free tunnel.**
- **Jellyfin hardware transcoding:** Pass `/dev/dri` to Jellyfin for Vega 8 VA-API transcoding so CPU stays free for Flip 7 (and `v1.0` ONNX scans).
- **Separate media disk:** Keep \*arr downloads/media on an external USB drive or separate partition from `/var/lib/docker`, and set a min-free-space pause (e.g. 10 GB) in your download client so a full disk cannot crash PostgreSQL.

---

## 2. Server Directory & `.env`

```text
/opt/stacks/flip7/
├── docker-compose.yml
├── .env                  # chmod 600, never committed to git
└── backups/              # daily pg_dump files (14-day retention)
```

Example `.env`:
```env
POSTGRES_DB=flip7
POSTGRES_USER=flip7
POSTGRES_PASSWORD=change-me-long-random-password

APP_PUBLIC_URL=https://flip7.yourdomain.com
SESSION_SECRET=change-me-64-hex-chars
COOKIE_SECURE=true

CLOUDFLARE_TUNNEL_TOKEN=eyJ...
```

---

## 3. `docker-compose.yml` Blueprint

```yaml
# flip 7 counter production stack (isolated from jellyfin/arr stack)
services:
  db:
    image: postgres:16-alpine
    restart: unless-stopped
    mem_limit: 512m
    environment:
      POSTGRES_DB: ${POSTGRES_DB}
      POSTGRES_USER: ${POSTGRES_USER}
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}
    # modest postgres tuning for 8 GB shared host
    command: ["postgres", "-c", "shared_buffers=128MB", "-c", "work_mem=4MB"]
    volumes:
      - flip7_pgdata:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U ${POSTGRES_USER} -d ${POSTGRES_DB}"]
      interval: 10s
      timeout: 5s
      retries: 5
    networks:
      - flip7_net

  app:
    build: .
    restart: unless-stopped
    mem_limit: 768m
    depends_on:
      db:
        condition: service_healthy
    environment:
      DATABASE_URL: postgresql+asyncpg://${POSTGRES_USER}:${POSTGRES_PASSWORD}@db:5432/${POSTGRES_DB}
      APP_PUBLIC_URL: ${APP_PUBLIC_URL}
      SESSION_SECRET: ${SESSION_SECRET}
      COOKIE_SECURE: ${COOKIE_SECURE}
      # cap ONNX runtime threads in v1.0 so jellyfin never stutters
      ONNX_INTRA_THREADS: "2"
    ports:
      # localhost only for debugging; public traffic comes via cloudflared
      - "127.0.0.1:8700:8000"
    volumes:
      - flip7_data:/data
    healthcheck:
      test: ["CMD-SHELL", "python -c \"import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz')\""]
      interval: 30s
      timeout: 5s
      retries: 3
    networks:
      - flip7_net

  cloudflared:
    image: cloudflare/cloudflared:latest
    restart: unless-stopped
    mem_limit: 128m
    command: tunnel --no-autoupdate run
    environment:
      TUNNEL_TOKEN: ${CLOUDFLARE_TUNNEL_TOKEN}
    depends_on:
      - app
    networks:
      - flip7_net

volumes:
  flip7_pgdata:
  flip7_data:

networks:
  flip7_net:
    driver: bridge
```

In the Cloudflare Zero Trust dashboard, point public hostname `flip7.yourdomain.com` → service `http://app:8000` (Cloudflare handles HTTPS and WebSockets automatically).

---

## 4. First Deploy & Admin Bootstrap

```bash
# build and start stack
docker compose up -d --build

# run database migrations
docker compose exec app alembic upgrade head

# create your initial admin account
docker compose exec app python -m app.cli create-admin --username finn --nickname Finn
```

Verify health locally before testing over your domain:
```bash
curl http://127.0.0.1:8700/healthz
```

---

## 5. Daily Backups & Restore

`scripts/backup_db.sh`:
```bash
#!/usr/bin/env bash
# daily compressed pg_dump backup with 14-day retention
set -euo pipefail

STACK_DIR="/opt/stacks/flip7"
BACKUP_DIR="${STACK_DIR}/backups"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"

mkdir -p "${BACKUP_DIR}"

# stream compressed dump directly from postgres container
docker compose -f "${STACK_DIR}/docker-compose.yml" exec -T db \
  sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' \
  | gzip > "${BACKUP_DIR}/flip7_${TIMESTAMP}.sql.gz"

# prune backups older than 14 days
find "${BACKUP_DIR}" -name "flip7_*.sql.gz" -mtime +14 -delete
```

Add daily 03:30 UTC cron (`crontab -e`):
```cron
30 3 * * * /opt/stacks/flip7/scripts/backup_db.sh >> /opt/stacks/flip7/backups/backup.log 2>&1
```

Restore from a backup (stops `app` first so no active writes interfere):
```bash
docker compose stop app
gunzip -c backups/flip7_YYYYMMDDTHHMMSSZ.sql.gz \
  | docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
docker compose start app
```

---

## 6. Routine Updates

```bash
git pull
docker compose up -d --build
docker compose exec app alembic upgrade head
```
