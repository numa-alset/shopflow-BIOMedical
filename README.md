# ShopFlow BIOMedical — V1

ShopFlow BIOMedical is a full-stack inventory and order dashboard built with Django REST Framework and React. It synchronizes Shopify products, inventory variants, and orders into a local SQLite database, keeps them up to date through Shopify webhooks, and shows them in a Vite-powered dashboard.

This README describes how to run **V1 exactly as it is run during development**: Django + ngrok + a webhook processor + the React frontend, against a real Shopify store.

## Contents

- [Features](#features)
- [Tech stack](#tech-stack)
- [Project structure](#project-structure)
- [How V1 works](#how-v1-works)
- [Prerequisites](#prerequisites)
- [1. Shopify app and secrets](#1-shopify-app-and-secrets)
- [2. Install](#2-install)
- [3. Configure the `.env` file](#3-configure-the-env-file)
- [4. Run V1 (four terminals)](#4-run-v1-four-terminals)
- [5. Verify everything works](#5-verify-everything-works)
- [Daily restart checklist](#daily-restart-checklist)
- [Environment variables reference](#environment-variables-reference)
- [Management commands](#management-commands)
- [API overview](#api-overview)
- [Testing](#testing)
- [Troubleshooting](#troubleshooting)
- [Limitations and future tasks](#limitations-and-future-tasks)
- [Production notes](#production-notes)

## Features

- JWT-based account registration and login (API)
- Shopify product and variant synchronization
- Shopify order synchronization (initial import + new orders via webhook)
- Inventory levels and configurable minimum stock values
- Low-stock and out-of-stock views
- Shopify webhook receiving, HMAC verification, registration, and queued processing
- React dashboard for products, inventory, orders, overview metrics, and Shopify connection status
- Django admin interface

## Tech stack

**Backend:** Python, Django 5.2, Django REST Framework, Simple JWT, SQLite, Shopify Admin GraphQL API

**Frontend:** React 19, TypeScript, Vite, React Router, TanStack Query, Axios

**Tunnel (development):** ngrok, which exposes the local Django server to Shopify webhooks over HTTPS

## Project structure

```text
shopflow-BIOMedical/
├── apps/
│   ├── accounts/       # User registration and JWT authentication
│   ├── orders/         # Orders and order items
│   ├── products/       # Products, variants, and stock thresholds
│   └── shopify/        # Shopify API client, sync services, webhooks, management commands
├── config/             # Django project settings and root URLs
├── frontend/           # React and Vite dashboard
├── manage.py
└── requirements.txt
```

`db.sqlite3` and `.env` are created locally and are **not** committed.

## How V1 works

```text
                 HTTPS webhooks                         stores event
 Shopify store ───────────────► ngrok ──► Django :8000 ───────────────► ShopifyWebhookEvent (DB)
      ▲                                       ▲                                   │
      │ GraphQL (client credentials)          │ /api (Vite proxy)                 │ polled every 5 s
      │                                       │                                   ▼
 sync_shopify_products / sync_shopify_orders  React dashboard :5173     process_shopify_webhooks --watch
 (one-time initial import)                                              (applies events to products/orders)
```

- **Initial data** comes from two one-time commands: `sync_shopify_products` and `sync_shopify_orders`.
- **Later changes** arrive as webhooks. Django only **stores** them; the separate `process_shopify_webhooks --watch` process **applies** them. If the processor is not running, webhooks pile up as unprocessed events and the dashboard does not change.
- Shopify can only reach a public HTTPS URL, which is why ngrok is required in development.

## Prerequisites

- Python 3.10 or newer (developed on 3.13)
- Node.js 18 or newer and npm (developed on Node 22)
- [ngrok](https://ngrok.com/download) with a free account and auth token configured (`ngrok config add-authtoken <token>`)
- A Shopify store you can install apps on (a development store is recommended)
- A Shopify app with Admin API access (see the next section)

The commands below use **PowerShell on Windows**. Bash equivalents are given where they differ.

## 1. Shopify app and secrets

The backend authenticates with the **client credentials grant**: it exchanges the app's client ID and secret for an Admin API access token and caches it. You do not need to copy an access token by hand.

1. In the Shopify Dev Dashboard, create an app (or open your existing one) and install it on your store.
2. Give the app these **Admin API scopes**:
   - `read_products`, required for product sync and `products/*` webhooks
   - `read_inventory`, required for `inventory_levels/update` webhooks
   - `read_orders`, required for order sync and `orders/create` webhooks
3. Orders contain customer data. If order sync or order webhooks fail with an access error, enable **Protected customer data access** for the app, including the email field.
4. Copy the secrets from the app's **Settings / Credentials** page:

| Secret | Where to find it | Goes into |
| --- | --- | --- |
| Client ID | App → Settings → Credentials | `SHOPIFY_CLIENT_ID` |
| Client secret | App → Settings → Credentials | `SHOPIFY_CLIENT_SECRET` (also used to verify webhook HMAC signatures) |
| Store domain | Shopify admin URL, e.g. `your-store.myshopify.com` | `SHOPIFY_SHOP` |
| Public HTTPS URL | Printed by ngrok when it starts (step 4) | `SHOPIFY_WEBHOOK_BASE_URL` |
| Django secret key | Generate it yourself (command below) | `DJANGO_SECRET_KEY` |

Never commit these values. `.env` is already listed in `.gitignore`.

## 2. Install

Backend, from the repository root:

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Frontend:

```powershell
cd frontend
npm install
cd ..
```

Generate a Django secret key and keep it for the `.env` file:

```powershell
python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
```

## 3. Configure the `.env` file

Create a file named `.env` in the repository root:

```dotenv
# --- Django ---
DJANGO_SECRET_KEY=paste-the-generated-key-here
DJANGO_DEBUG=true
# Must include the ngrok host, otherwise Django rejects Shopify webhooks with 400 (DisallowedHost)
DJANGO_ALLOWED_HOSTS=127.0.0.1,localhost,your-subdomain.ngrok-free.app

# --- Shopify ---
SHOPIFY_SHOP=your-store.myshopify.com
SHOPIFY_CLIENT_ID=your-client-id
SHOPIFY_CLIENT_SECRET=your-client-secret
SHOPIFY_API_VERSION=2026-10
# The ngrok HTTPS URL, without a trailing path
SHOPIFY_WEBHOOK_BASE_URL=https://your-subdomain.ngrok-free.app
```

> **Important: Django does not read `.env` by itself.** `config/settings.py` only reads environment variables. You must load the file into **every terminal** that runs `manage.py` (Django, the sync commands, and the webhook processor).

**Option A — VS Code (how V1 is developed).** The repository's `.vscode/settings.json` is not committed, so add it yourself:

```json
{
    "python.terminal.useEnvFile": true
}
```

With the Python extension installed, every **new** VS Code terminal then has the `.env` variables. If you edit `.env`, open new terminals.

**Option B — load manually in PowerShell** (run it in each terminal, from the repository root):

```powershell
Get-Content .env | Where-Object { $_ -match '^\s*[^#\s][^=]*=' } | ForEach-Object {
    $name, $value = $_ -split '=', 2
    Set-Item -Path "env:$($name.Trim())" -Value $value.Trim()
}
```

**Option B — Bash / macOS / Linux:**

```bash
set -a; source .env; set +a
```

## 4. Run V1 (four terminals)

Run the steps **in this order**. Activate the virtual environment (`.venv\Scripts\Activate.ps1`) and load `.env` in every Python terminal.

### Terminal 1 — ngrok

```powershell
ngrok http 8000
```

Copy the `https://….ngrok-free.app` forwarding URL. Put it in `SHOPIFY_WEBHOOK_BASE_URL`, and put its host (without `https://`) in `DJANGO_ALLOWED_HOSTS`. **Leave ngrok running.**

> On the free plan the URL changes every time ngrok restarts, unless you use your free static domain: `ngrok http 8000 --url=your-static-domain.ngrok-free.app`. A static domain means you only set up `.env` and webhooks once.

### Terminal 2 — Django

```powershell
python manage.py migrate
python manage.py createsuperuser   # first time only, for /admin/
python manage.py runserver
```

The backend runs at `http://127.0.0.1:8000/`. **Leave it running.**

### Terminal 3 — the three one-time setup commands, then the webhook processor

With Django running, run these three commands **once, in this order**:

```powershell
# 1. Subscribe the store's webhooks to <SHOPIFY_WEBHOOK_BASE_URL>/api/shopify/webhooks/
python manage.py register_shopify_webhooks

# 2. Import all products and variants (must come before orders so order items link to variants)
python manage.py sync_shopify_products

# 3. Import existing orders
python manage.py sync_shopify_orders
```

Then start the webhook processor in the same terminal and **leave it running**:

```powershell
python manage.py process_shopify_webhooks --watch --interval 5 --limit 10
```

The processor checks the database every 5 seconds and applies up to 10 pending webhook events per cycle.

The setup commands are safe to run again. `register_shopify_webhooks` skips topics already registered for the same URL. The product sync updates existing rows, and the order sync skips orders it already has.

### Terminal 4 — frontend

```powershell
cd frontend
npm run dev
```

Open `http://localhost:5173/`. Vite proxies `/api` requests to `http://127.0.0.1:8000`.

## 5. Verify everything works

1. **Connection:** open the dashboard's **Settings** page and test the Shopify connection, or run:
   ```powershell
   Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/shopify/test-connection/" -Method Post
   ```
   The response should be `connected: True` with your shop name.
2. **Initial data:** the Products, Inventory, and Orders pages show the imported data.
3. **Webhooks end to end:** in the Shopify admin, change a product's inventory quantity. Within a few seconds:
   - ngrok (or its inspector at `http://127.0.0.1:4040`) shows `POST /api/shopify/webhooks/ 200`
   - Terminal 2 prints `Received Shopify webhook: topic=inventory_levels/update …`
   - Terminal 3 prints `Successfully processed event #N`
   - After a page refresh, the dashboard shows the new quantity
4. **New order:** create a test order in Shopify. It appears on the Orders page after processing.

## Daily restart checklist

| Situation | What to do |
| --- | --- |
| Same ngrok URL (static domain) | Start ngrok → `runserver` → `process_shopify_webhooks --watch` → `npm run dev`. No need to re-register or re-sync. |
| New ngrok URL | Update `SHOPIFY_WEBHOOK_BASE_URL` and `DJANGO_ALLOWED_HOSTS` in `.env`, open **new** terminals (or reload `.env`), restart Django, then run `register_shopify_webhooks` again. Run `sync_shopify_products` and `sync_shopify_orders` again to catch changes missed while offline. |
| Changes were made in Shopify while the app was off | Webhooks sent to a dead URL are lost. Run `sync_shopify_products` and `sync_shopify_orders` again. |
| Fresh database | `migrate`, then all three setup commands. |

## Environment variables reference

**Backend** (read from the process environment by `config/settings.py`):

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `DJANGO_SECRET_KEY` | **Yes** | empty, so Django refuses to start | Django secret key |
| `DJANGO_DEBUG` | No | `true` | Set to `false` in production |
| `DJANGO_ALLOWED_HOSTS` | Yes, with ngrok | `127.0.0.1,localhost` | Comma-separated hosts; must include the ngrok host |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | No | `https://<host>` for every non-local allowed host | Origins allowed to send unsafe requests |
| `SHOPIFY_SHOP` | **Yes** | empty | `your-store.myshopify.com` (or just `your-store`) |
| `SHOPIFY_CLIENT_ID` | **Yes** | empty | Shopify app client ID |
| `SHOPIFY_CLIENT_SECRET` | **Yes** | empty | Shopify app client secret; also verifies webhook HMAC |
| `SHOPIFY_API_VERSION` | No | `2026-10` | Admin API version, `YYYY-MM` |
| `SHOPIFY_WEBHOOK_BASE_URL` | **Yes**, to register webhooks | empty | Public HTTPS base URL (the ngrok URL) |
| `RUN_SHOPIFY_INTEGRATION_TESTS` | No | unset | Set to `1` to run live Shopify integration tests |

**Frontend:**

| Variable | Default | Description |
| --- | --- | --- |
| `BACKEND_URL` | `http://127.0.0.1:8000` | Django target used by the Vite development proxy |
| `VITE_API_BASE_URL` | `/api` | API base URL used by the built frontend |

## Management commands

| Command | When | What it does |
| --- | --- | --- |
| `register_shopify_webhooks` | Once per webhook URL | Subscribes `products/create`, `products/update`, `products/delete`, `inventory_levels/update`, and `orders/create` to `<SHOPIFY_WEBHOOK_BASE_URL>/api/shopify/webhooks/` |
| `sync_shopify_products` | First run, and after downtime | Fetches all products and variants (paginated) and creates or updates them locally |
| `sync_shopify_orders` | First run, and after downtime | Fetches orders and creates the ones not stored yet; invalid orders are skipped and counted |
| `process_shopify_webhooks [--watch] [--interval 5] [--limit 10]` | Always running | Applies stored webhook events; without `--watch` it processes one batch and exits |

## API overview

| Method | Endpoint | Authentication |
| --- | --- | --- |
| `POST` | `/api/auth/register/` | Public |
| `POST` | `/api/auth/login/` | Public |
| `POST` | `/api/auth/token/refresh/` | Public |
| `GET` | `/api/products/` | Public |
| `GET` | `/api/products/variants/` | Public |
| `GET` | `/api/products/variants/low-stock/` | Public |
| `GET` | `/api/products/variants/out-of-stock/` | Public |
| `PATCH` | `/api/products/variants/{id}/minimum-stock/` | Admin (JWT, staff user) |
| `GET` | `/api/orders/` | Public |
| `POST` | `/api/shopify/test-connection/` | Public |
| `POST` | `/api/shopify/webhooks/` | Shopify HMAC signature |

Obtain a JWT access and refresh token:
no need for development because all APIs are open for easier testing

```powershell
$body = @{ username = "your-username"; password = "your-password" } | ConvertTo-Json
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/auth/login/" -Method Post -Body $body -ContentType "application/json"
```

Send the access token to admin endpoints with `Authorization: Bearer <access-token>`. Minimum stock can also be set in the Django admin at `/admin/`.

## Testing

```powershell
python manage.py test
```

`DJANGO_SECRET_KEY` must be set, even for tests. The suite has 49 tests covering product and order sync, webhook receiving, and HMAC verification. Three live Shopify integration tests are skipped unless enabled:

```powershell
$env:RUN_SHOPIFY_INTEGRATION_TESTS="1"
python manage.py test apps.shopify.tests.test_shopify_integration
```

## Troubleshooting

| Symptom | Cause / fix |
| --- | --- |
| `ImproperlyConfigured: The SECRET_KEY setting must not be empty` | `.env` is not loaded in this terminal; see [step 3](#3-configure-the-env-file) |
| `Shopify credentials are missing.` | `SHOPIFY_CLIENT_ID` / `SHOPIFY_CLIENT_SECRET` are not loaded in this terminal |
| `SHOPIFY_WEBHOOK_BASE_URL must be a public HTTPS URL.` | Set it to the `https://` ngrok URL and reload `.env` |
| ngrok shows `400 Bad Request` for webhooks | The ngrok host is missing from `DJANGO_ALLOWED_HOSTS` |
| ngrok shows `401` for webhooks | `SHOPIFY_CLIENT_SECRET` does not belong to the app that registered the webhooks |
| Webhooks are received but the dashboard doesn't change | `process_shopify_webhooks --watch` is not running |
| Processor repeats `Failed to process event #N` every cycle | Failed events are retried forever (see limitations). Check `processing_error` on `ShopifyWebhookEvent`, and mark the event `processed=True` in the Django shell to stop the retries |
| Order items have no linked product | Orders were synced before products; run `sync_shopify_products`. Items keep their SKU and title snapshots |
| Shopify `access denied` on orders | Missing `read_orders` scope or protected customer data access |

## Limitations and future tasks

V1 is a working baseline. Known limitations, grouped by area:

**Synchronization**

- **Product deletion is not handled.** `products/delete` webhooks fail with `NotImplementedError` and are retried forever. A deliberate policy is needed for related order items and historical references.
- **Inventory updates trigger a full product sync.** Every `inventory_levels/update` webhook re-downloads the whole catalogue. This should be replaced with a targeted update of the affected inventory item or variant.
- **Negative inventory breaks product sync.** A variant with negative stock (e.g. oversold) raises a validation error that aborts the whole sync run. Products processed before it stay saved; the rest are not updated. Because inventory webhooks run a full sync, one oversold variant also blocks every inventory update.
- **Orders are insert-only.** Only `orders/create` is subscribed, and existing orders are never updated, so cancellations, refunds, fulfilment, and edits made in Shopify are not reflected. The local order `status` is always `pending`, and `created_at` is the local import time, not the Shopify order date.
- **Order sync is not incremental.** Every run fetches all orders. Without the `read_all_orders` scope, Shopify only returns roughly the last 60 days.
- **Removed variants and products are not cleaned up locally.** Sync only creates and updates rows.
- **Single location, single store.** Stock is Shopify's total `inventoryQuantity` across all locations, and only one shop (`SHOPIFY_SHOP`) is supported. The incoming webhook shop domain is not checked against it.

**Reliability and operations**

- **Webhook processing needs a separate process** (`process_shopify_webhooks --watch`). Consider a dedicated background worker such as Celery with a circuit breaker for Shopify API calls.
- **No retry policy for failed webhook events.** There is no maximum number of attempts and no backoff. `processed_at` is never set, and `ShopifyWebhookEvent` is not registered in the Django admin, so failed events are only visible from the shell or the database.
- **No Shopify rate-limit handling.** Throttled GraphQL responses fail the command instead of being retried.
- **Add monitoring** for webhook delivery failures, Shopify API errors, and synchronization duration.
- **Replace ad-hoc logging (including `print` calls) with centralized logging** shipped to an external service. This is one step toward ISO compliance.
- **Development-only infrastructure:** SQLite, the free-tier ngrok URL that changes on restart (webhooks must be re-registered, and old subscriptions are not removed), and an access token cached in per-process memory.
- **`.env` is not loaded by Django.** It depends on VS Code or a manual export. Consider `python-dotenv` or `django-environ`, and commit a `.env.example` (currently it is excluded in `.gitignore`).

**Dashboard and API**

- **Subscriptions cannot be managed** from the dashboard.
- **Minimum stock can only be edited in the Django admin** (or through the API with an admin JWT), not in the dashboard.
- **The dashboard has no login, and all read endpoints are public** (products, variants, orders, test-connection). Registration is also open to anyone. Customer emails in `/api/orders/` are therefore exposed to anyone who can reach the server.
- **No pagination, filtering, or search.** List endpoints return every row. `filterset_fields`, `search_fields`, and `ordering_fields` are declared but no filter backends are configured, so query parameters such as `?status=` or `?search=` are ignored.
- **Product write endpoints are overwritten by sync.** Admins can create or edit products through the API, but the next sync overwrites the changes, because Shopify is the source of truth.
- **Constants are scattered.** Extract them into one central module, as the base for a future constant-management system.
- **No frontend tests** yet; only the backend has a test suite.

## Production notes

- Set a persistent, strong `DJANGO_SECRET_KEY` and `DJANGO_DEBUG=false`.
- Restrict `DJANGO_ALLOWED_HOSTS` to production domains and use a real HTTPS domain instead of ngrok.
- Replace SQLite with a managed database if you need concurrent writes or high availability.
- Run the webhook processor as a supervised service.
- Lock down the public endpoints before exposing the server (see limitations).
- Build the frontend with `npm run build` (set `VITE_API_BASE_URL` if the API is on a separate domain) and host Django and the static frontend separately.
- Keep Shopify credentials in environment variables or a secret manager; never commit them.
