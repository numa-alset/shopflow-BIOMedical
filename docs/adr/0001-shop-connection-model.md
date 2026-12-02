# ADR 0001: Shop connection model

- **Status:** Accepted
- **Date:** 2026-12-01
- **Task:** V2-34

## Context

ShopFlow supports more than one shop (`Shop`, `ShopMembership`, shop-scoped data
since V2-04). Before building webhook subscription management (V2-16) and the
privacy webhooks (V2-29), we need to decide **who connects shops and how ShopFlow
gets an access token for each one**.

What the code does today:

- `ShopifyClient.get_access_token` uses the OAuth **client credentials grant**,
  with one app `SHOPIFY_CLIENT_ID` / `SHOPIFY_CLIENT_SECRET` for every shop.
- Tokens are short-lived. The client caches them encrypted on the `Shop` row and
  refreshes them before `expires_in` runs out.
- Webhook HMACs are verified with the same single app secret.

## Options

### A. Client credentials, own stores only (current)

ShopFlow is an internal tool. Every connected store belongs to our own Shopify
organization, and the app is installed on those stores by us.

- ✅ Already implemented and tested. No install or redirect flow, and no
  per-merchant consent screens.
- ✅ One app secret covers both token requests and webhook HMACs.
- ✅ Matches the assignment: an ERP for *our* warehouse ("Nordlicht Supply").
- ❌ Merchants outside our organization can't connect.
- ❌ All shops share one app's scopes and API version.

### B. OAuth authorization code, any merchant

ShopFlow becomes an app that other merchants install.

- ✅ Any store can connect, each with its own offline token and granted scopes.
- ❌ Needs an install flow: state/nonce, HMAC check on the callback, code→token
  exchange, scope checks, handling re-installs.
- ❌ Shopify's mandatory compliance webhooks (`customers/data_request`,
  `customers/redact`, `shop/redact`) become a hard requirement for distribution.
- ❌ More moving parts to secure and test, for no current business need.

## Decision

**Option A: client credentials, own stores only.**

ShopFlow is an internal ERP for stores in our own Shopify organization. We keep
the current client credentials flow and the single app secret.

## Consequences

- **V2-16 (webhook subscriptions):** subscriptions are managed per shop through the
  Admin API using the same app credentials. The required topic list includes
  `app/uninstalled`, which marks the shop inactive and disconnected.
- **V2-29 (privacy):** Shopify's compliance webhooks are not a distribution
  requirement for us, but **GDPR still applies** to the customer data we store.
  V2-29 keeps data minimisation and retention as required work, and handles
  the compliance topics as recommended practice so the switch to Option B is
  cheaper later.
- **Security:** `SHOPIFY_CLIENT_SECRET` is the one key to every shop's API access and
  every webhook signature. It must stay in the secret store, and rotating it
  means updating the app and the environment together (covered in the V2-35 runbooks).
- **No install flow** is built, so `/api/shopify/` keeps only test-connection and
  disconnect endpoints.

## When to revisit

Switch to Option B if ShopFlow needs to connect stores **outside our Shopify
organization**, e.g. selling it to other merchants or onboarding partner shops.
That change would add: the install and callback flow, per-shop tokens and scopes,
the compliance webhooks as mandatory, and possibly per-app HMAC secrets.
