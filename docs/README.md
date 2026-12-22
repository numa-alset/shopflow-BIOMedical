# ShopFlow BIOMedical — documentation

Start here. Everything is Markdown with Mermaid diagrams, so GitHub renders it in place.

## I want to…

| …do this | Read |
| --- | --- |
| run it on my laptop in 5 minutes | [guides/local-development.md](guides/local-development.md) (mode A) |
| run tests like CI, or check a flow by hand | [guides/testing.md](guides/testing.md) |
| deploy staging or production | [guides/deployment.md](guides/deployment.md), then the checklist [runbooks/deploy.md](runbooks/deploy.md) |
| deploy on the free Oracle Cloud VM | [guides/deploy-oracle-cloud.md](guides/deploy-oracle-cloud.md) |
| deploy to AWS EC2 automatically after a merge | [guides/deploy-ec2.md](guides/deploy-ec2.md) |
| know what an env variable does | [guides/configuration.md](guides/configuration.md) |
| use the management API (events, notifications, alerts…) | [guides/management-api.md](guides/management-api.md), live at `/api/docs/` |
| see metrics, traces, the Grafana dashboard and alert rules | [guides/monitoring.md](guides/monitoring.md) |
| understand the system | [architecture/overview.md](architecture/overview.md) |
| see the database / classes | [architecture/data-model.md](architecture/data-model.md) |
| follow a webhook, a sync or a login step by step | [architecture/sequences.md](architecture/sequences.md) |
| see lifecycles (webhook event, alert, shop…) | [architecture/state-machines.md](architecture/state-machines.md) |
| know why a V2 task exists and how to verify it | [tasks/README.md](tasks/README.md) |
| read the detailed design rules | [ARCHITECTURE.md](ARCHITECTURE.md) |
| know which customer data we keep | [PRIVACY.md](PRIVACY.md) |
| know why client credentials and not OAuth | [adr/0001-shop-connection-model.md](adr/0001-shop-connection-model.md) |
| see V2 progress and known limitations | [V2_ROADMAP.md](V2_ROADMAP.md) |

## Map

```text
docs/
├── README.md                     ← you are here
├── architecture/
│   ├── overview.md               C4 context, containers, components, pipeline, deployment
│   ├── data-model.md             ER diagram, UML class diagram, constraints, deletion rules
│   ├── sequences.md              14 UML sequence diagrams
│   └── state-machines.md         9 UML state diagrams
├── guides/
│   ├── local-development.md      modes A (quick) / B (full) / C (docker), Shopify, commands
│   ├── testing.md                suite, PostgreSQL, CI checks, manual scenarios
│   ├── deployment.md             environments, first deploy, routine deploy, rollback, ops
│   ├── deploy-oracle-cloud.md    step by step on the Always Free Oracle VM
│   ├── deploy-ec2.md             automatic deployment from GitHub Actions to EC2
│   ├── configuration.md          every environment variable
│   ├── management-api.md         /api/manage/ endpoints, roles, examples
│   └── monitoring.md             Prometheus metrics, OpenTelemetry, Grafana, alert rules
├── tasks/                        one page per finished V2 task + index
├── runbooks/deploy.md            short deploy checklist
├── adr/0001-shop-connection-model.md
├── ARCHITECTURE.md               detailed design rules
├── PRIVACY.md                    GDPR
└── V2_ROADMAP.md                 status, review findings, plan

.env.development                  local dev template  (cp .env.development .env)
.env.docker.development           local docker compose template
.env.example                      staging / production starting point
```

## One-paragraph summary

Shopify owns products and stock; ShopFlow mirrors them per shop (multi-tenant, roles
owner/admin/staff) and adds minimum stock, low-stock alerts, an append-only stock history,
nightly reconciliation, a duplicate-free order inbox and an audit trail. Shopify webhooks are
HMAC-verified, stored first (the row is the outbox), processed by Celery workers with claiming
(`SKIP LOCKED`), backoff, dead letters and replay; a sweeper recovers lost messages. One Docker
image runs web (gunicorn), worker and Beat against PostgreSQL and Redis, with JSON logs, request
and correlation IDs, Sentry and health checks. A React dashboard shows it.
