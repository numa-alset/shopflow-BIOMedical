# ShopFlow frontend

React dashboard for the ShopFlow Django API: the synced catalog plus the V2 operations
pages built on the management API (`/api/manage/`, V2-19).

## Run locally

1. Start the backend from the repository root (see `docs/guides/local-development.md`):

   ```bash
   python manage.py migrate
   python manage.py seed_demo_data --username demo --password 'Demo-pass-123'
   python manage.py runserver
   ```

2. Start Vite:

   ```bash
   cd frontend
   npm install
   npm run dev            # http://localhost:5173 — sign in as demo / Demo-pass-123
   ```

Vite proxies `/api` to `http://127.0.0.1:8000`. Use `BACKEND_URL=http://host:port npm run dev`
for another backend. For a deployed frontend set `VITE_API_BASE_URL` (for example
`https://api.example.com/api`).

## Screens

| Area | Page | What you can do |
| --- | --- | --- |
| Workspace | Overview | Catalog, stock and order numbers; operations health (webhooks, connection, reconciliation, notifications); active stock alerts; recent orders |
| | Products, Orders | Search the synced catalog and orders (read-only: Shopify is the source) |
| | Inventory | Stock per variant, filters; **owners/admins edit the minimum stock inline** |
| Operations | Webhook events | Stats, status tabs, topic/date filters, detail drawer with payload, **replay one / selected / all dead** |
| | Stock alerts | Active and resolved alerts, change the minimum to resolve or re-open |
| | Notifications | Sent Slack/e-mail messages, **resend** failed/skipped, **routing rules** per event type |
| | Reconciliation | Schedule, last run, history and breakdown, **run now** |
| | Shop connection | Status, **test connection**, **disconnect**, webhook subscription health, **sync now** |
| | Audit log | Every write action with a before/after diff (owners and admins only) |

Bold actions need the `owner` or `admin` role. Staff members see every page read-only.
Filters on the operations pages live in the URL, so a filtered view can be shared.

## Project layout

```
src/
  api/          client.ts (axios, JWT refresh, shop_id), endpoints.ts, types.ts, schema.d.ts (generated)
  components/   ui.tsx (shared UI: drawer, dialog, pills, pagination…), toast.tsx, catalog.tsx
  layout/       AppShell.tsx (sidebar, badges, top bar)
  lib/          format.ts, errors.ts, queries.ts (query keys + shared queries), useUrlFilters.ts
  pages/        one file per page
  auth.tsx      login, shop selection, role (canManage)
```

Data fetching uses TanStack Query. Query keys for the management API start with `"manage"`;
switching shops invalidates everything except the shop list.

## API types

`openapi.yaml` is exported from the backend (drf-spectacular) and `src/api/schema.d.ts` is
generated from it with openapi-typescript. Both are committed.

```bash
npm run api:update     # = api:schema (needs the backend's Python env) + api:generate
```

Run it after any serializer change and commit both files. CI (`frontend` job) regenerates them
and fails if they differ, then runs the typecheck and the production build.

## Scripts

| Script | Does |
| --- | --- |
| `npm run dev` | Dev server with the `/api` proxy |
| `npm run build` | Typecheck + production build into `dist/` |
| `npm run typecheck` | TypeScript only |
| `npm run api:update` | Export the OpenAPI schema and regenerate the types |

## Known limitations

- JWTs are kept in `sessionStorage` (cleared when the tab closes). Moving the refresh token
  into an httpOnly cookie depends on V2-33.
- Pages poll (15–60 s) instead of receiving pushes.
