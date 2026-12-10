# Monitoring: metrics, tracing, dashboards, alerts

V2-21. Errors go to Sentry (V2-28); this page is about **how the system behaves**: Prometheus
metrics, OpenTelemetry traces, a Grafana dashboard and alert rules.

## Try it locally (5 minutes)

```bash
cp .env.docker.development .env
docker compose --profile monitoring up --build
```

- Prometheus: http://localhost:9090 (targets `shopflow-web`, `shopflow-worker` should be UP)
- Grafana: http://localhost:3000 (admin / admin) → folder **ShopFlow** → **ShopFlow overview**
- Raw metrics: `curl http://localhost:8000/metrics` (allowed from your own machine)

Send a few test webhooks ([local guide](local-development.md#send-a-test-webhook)) and watch the
panels move.

Without Docker: `curl http://127.0.0.1:8000/metrics` works with `runserver` too (single
process, no extra setup).

## Metrics

| Metric | Type | Labels | Where it's counted |
| --- | --- | --- | --- |
| `shopflow_webhooks_received_total` | counter | `topic`, `result` = stored / duplicate / rejected_signature / rejected_shop / invalid | receiver (web) |
| `shopflow_webhooks_processed_total` | counter | `topic`, `outcome` = succeeded / retry / dead | worker |
| `shopflow_webhook_processing_seconds` | histogram | `topic` | worker |
| `shopflow_shopify_requests_total` | counter | `operation` = graphql / token, `status` = 2xx / 4xx / 429 / 5xx / error | Shopify client (web + worker) |
| `shopflow_shopify_request_seconds` | histogram | `operation` | Shopify client |
| `shopflow_shopify_throttled_total` | counter | `operation`, `kind` = http_429 / graphql | Shopify client |
| `shopflow_notifications_total` | counter | `channel`, `outcome` = sent / retry / failed / skipped | worker |
| `shopflow_webhook_events` | gauge | `status` | **read from PostgreSQL at scrape time** (web) |
| `shopflow_notifications` | gauge | `status` | read from PostgreSQL at scrape time (web) |
| `shopflow_celery_queue_depth` | gauge | `queue` | Redis list length at scrape time (web) |

Plus the standard `process_*` / `python_*` metrics. Labels never contain IDs, domains or
customer data; the topic of a request with a bad signature is recorded as `unknown`.

"Retries" = `outcome="retry"`, "dead count" = `shopflow_webhook_events{status="dead"}`
(current) or `increase(shopflow_webhooks_processed_total{outcome="dead"}[1h])` (new ones).

### Where to scrape

| Target | Endpoint | Contains |
| --- | --- | --- |
| web container | `http://web:8000/metrics` | receiver counters, Shopify calls made by the web (test connection, sync now), all state gauges |
| worker container | `http://celery_worker:9808/metrics` (`CELERY_METRICS_PORT`) | processing, Shopify calls, notifications |

Both use `PROMETHEUS_MULTIPROC_DIR` (set in `docker-compose.yml`) so all gunicorn workers /
Celery children are merged. Each container needs its own directory (its own `/tmp`).

### Who may read `/metrics`

- `METRICS_TOKEN` set → only `Authorization: Bearer <token>` (Prometheus:
  `authorization: { credentials: <token> }`).
- No token → only private / loopback client addresses, and never a request that came
  through a proxy (`X-Forwarded-For` present). The Caddy/nginx examples don't forward
  `/metrics`, so it is not reachable from the internet.
- `METRICS_ENABLED=false` turns it off (404).

## Tracing (OpenTelemetry)

Off by default. Turn it on per container:

```dotenv
OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4318   # or Jaeger/Tempo with OTLP/HTTP
OTEL_SERVICE_NAME=shopflow-web                           # shopflow-worker in the worker
```

(`docker-compose.yml` already sets the service names.) For a quick look without a collector:
`SHOPFLOW_TRACING_CONSOLE=1` prints spans to the log.

What one webhook looks like:

```mermaid
flowchart LR
    a["POST /api/shopify/webhooks/<br/>(Django span)<br/>shopflow.correlation_id"] --> b["Celery publish<br/>(context in message headers)"]
    b --> c["run/shopify.process_webhook_event<br/>(Celery span)"]
    c --> d["webhook.process<br/>event_id, topic, attempt,<br/>correlation_id, outcome"]
    d --> e["shopify.graphql"] --> f["HTTP POST graphql.json<br/>(requests span)"]
    d --> g["… notification queued"]
    g -.-> h["run/notifications.send_notification"] --> i["notification.send<br/>channel, outcome"]
```

A retry started by the sweeper is a new trace; search by `shopflow.correlation_id` to see
every attempt of one event. Spans never contain payloads, tokens or customer data.
`/healthz`, `/readyz` and `/metrics` are not traced.

## Dashboard

`deploy/monitoring/grafana/dashboards/shopflow-overview.json` (provisioned automatically in
the compose profile; import it in your own Grafana otherwise, datasource UID `prometheus`):

- Stats: dead events, waiting events, failed notifications, Celery backlog
- Webhooks received / processed per minute, processing time p50/p95 per topic
- Celery queue depth per queue
- Shopify requests by status, latency p95, throttling
- Notifications by channel and outcome

## Alert rules

`deploy/monitoring/alerts.yml` (checked with `promtool` in CI):

| Alert | Fires when | Severity |
| --- | --- | --- |
| `ShopFlowDeadWebhookEvents` | any dead event for 5 min | ticket |
| `ShopFlowDeadWebhookEventsRising` | > 5 new dead events in 15 min | page |
| `ShopFlowQueueBacklogGrowing` | a queue > 100 and still growing for 10 min | page |
| `ShopFlowPendingWebhooksStuck` | > 200 pending/retry events for 15 min | ticket |
| `ShopFlowShopifyThrottling` | > 10 % of Shopify requests throttled for 10 min | ticket |
| `ShopFlowShopifyErrors` | > 20 % of Shopify requests 5xx / network for 10 min | page |
| `ShopFlowNotificationsFailing` | a notification failed permanently in 30 min | ticket |
| `ShopFlowMetricsDown` | a scrape target is down for 5 min | page |

Route them with your Alertmanager (not part of this repository). ShopFlow's own
notifications (V2-18) already tell shop admins about dead events and stock alerts; these
rules are for the people running the system.

## Configuration

| Variable | Default | |
| --- | --- | --- |
| `METRICS_ENABLED` | `true` | |
| `METRICS_TOKEN` | empty | bearer token for `/metrics` |
| `METRICS_INCLUDE_STATE` | `true` | DB/Redis gauges at scrape time |
| `CELERY_METRICS_PORT` | `0` (off) | worker metrics port; compose sets `9808` |
| `PROMETHEUS_MULTIPROC_DIR` | empty | shared metrics directory for multi-process servers |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | empty | turns tracing on |
| `OTEL_SERVICE_NAME` | `shopflow` | |
| `SHOPFLOW_TRACING_CONSOLE` | — | `1` prints spans to the log |
