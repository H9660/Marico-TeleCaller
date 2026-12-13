# Deploying the demo to one server (DigitalOcean)

The image is built on your laptop, pushed to Docker Hub and pulled by the server, so the server
never builds anything. The stack is `docker-compose.prod.yml` (ADR-021): the app, PostgreSQL, a
TURN relay for browser voice and a Caddy proxy that adds HTTPS and a password.

This is a demo deployment: one server, no backups, a mock distributor order system.

## 1. Server

- Create a Droplet in **Bangalore** from the Marketplace **Docker** image, 2 vCPU. 2 GB is
  expected to be enough (about 190 MB idle, measured locally); resize if calls show otherwise.
- In a **DigitalOcean Cloud Firewall** allow inbound: TCP 22 (your IP only), TCP 80 and 443,
  TCP and UDP 3478. Nothing else. (Docker bypasses `ufw`, so use the cloud firewall.)
- Point a domain's A record at the server's public IP. Without a domain,
  `<your-ip-with-dashes>.sslip.io` resolves to your IP and can be used as `DOMAIN`.

## 2. Image (on your laptop)

```bash
docker login -u hussain9660
docker compose build app
docker tag marico-app:latest hussain9660/marico-app:latest
docker push hussain9660/marico-app:latest
```

Keep the repository **private**.

## 3. Files on the server

From the project folder on your laptop:

```bash
ssh root@SERVER_IP "mkdir -p marico/deploy marico/scripts marico/docs"
scp docker-compose.prod.yml root@SERVER_IP:marico/
scp deploy/Caddyfile root@SERVER_IP:marico/deploy/
scp scripts/load_workbook.py root@SERVER_IP:marico/scripts/
scp docs/Marico_Synthetic_Data.xlsx root@SERVER_IP:marico/docs/
scp .env root@SERVER_IP:marico/.env
```

Then on the server, edit `marico/.env` and add (see the end of `.env.example`):

| Setting | Value |
|---|---|
| `DOMAIN` | your domain, without `https://` |
| `SERVER_PUBLIC_IP` | the server's public IP |
| `BASIC_AUTH_USER` | the user name visitors type |
| `BASIC_AUTH_HASH` | the output of `docker run -it --rm caddy:2-alpine caddy hash-password`, in **single quotes** |
| `POSTGRES_PASSWORD` | `openssl rand -hex 24` |
| `VOICE_TURN_PASSWORD` | `openssl rand -hex 24` |

`chmod 600 marico/.env`: it holds your API keys.

## 4. Start and load the data

```bash
cd marico
docker login -u hussain9660          # use a read-only access token, not your password
docker compose -f docker-compose.prod.yml up -d
docker compose -f docker-compose.prod.yml run --rm --no-deps \
  -v "$PWD/scripts:/srv/scripts:ro" -v "$PWD/docs:/srv/docs:ro" \
  app python /srv/scripts/load_workbook.py
curl https://YOUR_DOMAIN/healthz     # {"status":"ok","database":"ok"}
```

Open `https://YOUR_DOMAIN/call` (also `/orders`, `/reports`) and sign in with the user name and
password.

## Updating

On the laptop repeat step 2. On the server:

```bash
cd marico
docker compose -f docker-compose.prod.yml pull app
docker compose -f docker-compose.prod.yml up -d
```

## Phone calls (Twilio)

`PUBLIC_BASE_URL` is set from `DOMAIN` automatically. The provider's webhooks under
`/telephony/` skip the password and are checked by the app. A Twilio trial account limits what
calls can do (see the plan, M13).

## Tested and not tested

Rehearsed locally with the production compose file: HTTPS, the password on every page and API,
health and webhooks reachable without it, the workbook load, and that the relay's network cannot
reach the database. **Not yet tested:** a browser voice call across the public internet.
