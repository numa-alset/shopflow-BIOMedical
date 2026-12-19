# Deploy on Oracle Cloud (Always Free VM)

Step-by-step for the first production deployment of ShopFlow V2 on one Oracle Cloud VM:
Docker Compose runs PostgreSQL, Redis, the web app, the Celery worker and Beat; Caddy on the
host serves the dashboard and terminates TLS. The general picture is in
[`deployment.md`](deployment.md); this page is the checklist for this specific setup.

Time needed: about one hour, most of it waiting for DNS and the first image build.

## 0. Before you start

- [ ] V2 is merged into `main` (deploy `main`; `staging` only for a staging VM).
- [ ] A hostname you control, e.g. `erp.example.com`. Shopify only delivers webhooks over
      HTTPS, and Caddy needs a hostname to get a certificate. A free subdomain (DuckDNS etc.)
      works.
- [ ] The Shopify app (Dev Dashboard) is **installed on every store** you want to connect, and
      the app and the stores belong to the **same Shopify organization** (client credentials
      grant, ADR 0001). Scopes: `read_products`, `read_inventory`, `read_orders`.
- [ ] Client ID and client secret of that app.

## 1. Create the VM

OCI Console → Compute → Instances → Create instance:

| Setting | Value |
| --- | --- |
| Image | Canonical Ubuntu 24.04 (aarch64 for Ampere) |
| Shape | **VM.Standard.A1.Flex, 2 OCPU, 12 GB** (the Always Free Ampere limit since Aug 2026) |
| Networking | public subnet, **assign a public IPv4 address** |
| SSH keys | upload your public key |
| Boot volume | 50 GB is plenty |

All images used here (python:3.13-slim, postgres:16-alpine, redis:7-alpine, Caddy) run on
Arm. If Ampere has no capacity in your region, the AMD `VM.Standard.E2.1.Micro` (1 GB) works
too, but add 2 GB swap (step 3) and set `WEB_CONCURRENCY=2`, `CELERY_WORKER_CONCURRENCY=1`.

Make the public IP **reserved** (Instance → Attached VNICs → IPv4 addresses → edit →
Reserved public IP), so it survives a stop/start and your DNS record stays valid.

> Oracle may reclaim Always Free instances it considers idle (very low CPU, network and
> memory use over 7 days). ShopFlow's background jobs keep some activity going, but if the
> VM matters, upgrade the tenancy to Pay As You Go: Always Free resources stay free and idle
> reclamation no longer applies.

## 2. Open ports 80 and 443 (two places!)

1. **VCN security list** (Networking → Virtual cloud networks → your VCN → Security Lists →
   Default): add two ingress rules, source `0.0.0.0/0`, TCP, destination ports `80` and `443`.
2. **The VM's own firewall.** Oracle's Ubuntu images ship iptables rules that reject
   everything except SSH, so the security list alone is not enough:

   ```bash
   sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT
   sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT
   sudo netfilter-persistent save
   ```

Do **not** open 8000, 5432, 6379, 9090 or 3000: those stay internal.

## 3. Prepare the VM

```bash
ssh ubuntu@<public-ip>
sudo apt update && sudo apt -y upgrade
sudo apt install -y docker.io docker-compose-v2 caddy git
sudo usermod -aG docker $USER && newgrp docker

# Only on the 1 GB micro VM: 2 GB swap
# sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile \
#   && sudo swapon /swapfile && echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab

sudo mkdir -p /srv/shopflow /srv/shopflow-web /srv/backups && sudo chown $USER /srv/shopflow /srv/backups
git clone https://github.com/numa-alset/shopflow-BIOMedical.git /srv/shopflow
cd /srv/shopflow && git checkout main
```

DNS: create an `A` record `erp.example.com → <public-ip>` now; it has time to propagate while
the image builds.

## 4. Configure

```bash
cp deploy/env.production.example .env && chmod 600 .env
nano .env        # replace every <...>
```

Generate the three secrets on the VM:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(50))"   # DJANGO_SECRET_KEY
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # SHOPIFY_TOKEN_ENCRYPTION_KEY
python3 -c "import secrets; print(secrets.token_urlsafe(24))"   # POSTGRES_PASSWORD
```

Store `SHOPIFY_TOKEN_ENCRYPTION_KEY` and `POSTGRES_PASSWORD` in your password manager too.

## 5. Build and start

```bash
export GIT_SHA=$(git rev-parse HEAD)
docker compose build                 # first build ~5 min on Ampere
docker compose up -d                 # db, redis → migrate (once) → web, worker, beat
docker compose ps                    # migrate "exited (0)", web/worker healthy, beat running
curl -s http://127.0.0.1:8000/readyz # {"status": "ok", ...}
docker compose exec web python manage.py check_shop_scoping
docker compose exec web python manage.py createsuperuser
```

The superuser is a **staff** account: only staff accounts can add stores.

## 6. Dashboard and TLS

Build the dashboard on your laptop (Node 22) and copy it up. Building on the VM works on the
Ampere shape, but not on the 1 GB micro VM:

```bash
# laptop, in the repository
cd frontend && npm ci && npm run build
scp -r dist/* ubuntu@<public-ip>:/tmp/shopflow-web/
# VM
sudo cp -r /tmp/shopflow-web/* /srv/shopflow-web/
```

Caddy:

```bash
sudo cp deploy/Caddyfile.example /etc/caddy/Caddyfile
sudo sed -i 's/erp.example.com/<your hostname>/' /etc/caddy/Caddyfile
sudo systemctl reload caddy          # gets the Let's Encrypt certificate (DNS must resolve)
curl -s https://<your hostname>/readyz
```

If the certificate fails: `journalctl -u caddy -n 50`. Usually DNS doesn't point at the VM
yet, or port 80 is blocked in one of the two firewalls (step 2).

## 7. Connect the stores

1. Open `https://<your hostname>/`, sign in with the superuser.
2. "Add your first store": name + `store.myshopify.com`. ShopFlow tests the connection,
   creates the webhook subscriptions and queues the first catalog sync (products, stock and
   alerts for variants that are already low or oversold).
3. More stores: **Shop connection** → **Add another store**. Switch with the shop
   selector. Every store of the organization uses the same app credentials.
4. Give other people access in `/admin/` → Shop memberships (owner, admin or staff per store).
   Accounts are created by a staff user (`/admin/` or `POST /api/auth/register/`).
5. GDPR compliance webhooks are set once in the app's configuration (Dev Dashboard), all
   pointing at `https://<your hostname>/api/shopify/webhooks/`.

If a store shows **Connection error**, the app is usually not installed on it yet. Install
it, then **Test connection**: the subscriptions and the catalog sync follow automatically.

## 8. Backups

```bash
sudo install -m 750 deploy/backup.sh /usr/local/bin/shopflow-backup
sudo /usr/local/bin/shopflow-backup          # try it once
sudo crontab -e
# 30 1 * * * /usr/local/bin/shopflow-backup >> /var/log/shopflow-backup.log 2>&1
```

Copy the dumps off the VM (OCI Object Storage has 20 GB free, upload with the `oci` CLI or
rclone). Test a restore once:

```bash
docker compose stop web celery_worker celery_beat
docker compose exec -T db pg_restore -U shopflow -d shopflow --clean --if-exists < /srv/backups/<file>.dump
docker compose start web celery_worker celery_beat
```

## 9. Check that it works

- [ ] `https://<host>/readyz` → `{"status": "ok"}`
- [ ] `docker compose exec celery_worker celery -A config inspect ping` → 1 node online
- [ ] Dashboard → Shop connection: store **Connected**, webhook subscriptions **healthy**
- [ ] Inventory shows the products after the first sync (a minute or two)
- [ ] Change stock in Shopify → Webhook events shows a new succeeded `inventory_levels/update`,
      and the quantity changes in Inventory
- [ ] `docker compose logs --since 10m celery_beat` lists the scheduled jobs

## 10. Updating to a new version

```bash
cd /srv/shopflow && git pull
export GIT_SHA=$(git rev-parse HEAD)
docker compose build
docker compose run --rm migrate
docker compose up -d
docker compose exec web python manage.py check_shop_scoping
```

Rebuild and copy the dashboard when `frontend/` changed. Rollback: `deployment.md` §5.
