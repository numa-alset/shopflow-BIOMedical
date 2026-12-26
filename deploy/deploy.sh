#!/usr/bin/env bash
# Release one commit on the server (V2-38). CI runs it over SSH after it has loaded the image:
#
#   ssh ubuntu@host "APP_DIR=/srv/shopflow bash -s -- <commit>" < deploy/deploy.sh
#
# Order: check → database dump → migrate → restart → health check. A failed migration leaves
# the old version running; a new version that doesn't get healthy is replaced by the old one.
set -euo pipefail

APP_DIR="${APP_DIR:-/srv/shopflow}"
BRANCH="${BRANCH:-staging}"
DUMP_DIR="${DUMP_DIR:-$HOME/shopflow-predeploy}"
DUMPS_TO_KEEP=5
HEALTH_ATTEMPTS="${HEALTH_ATTEMPTS:-30}"
HEALTH_WAIT_SECONDS="${HEALTH_WAIT_SECONDS:-5}"

log() { echo "==> $*"; }
fail() { echo "ERROR: $*" >&2; exit 1; }

# Compose reads GIT_SHA from .env, so a later manual `docker compose up -d` keeps this version.
use_version() {
  git checkout --quiet -B "$BRANCH" "$1"
  if grep -q '^GIT_SHA=' .env; then
    sed -i "s/^GIT_SHA=.*/GIT_SHA=$1/" .env
  else
    printf '\nGIT_SHA=%s\n' "$1" >> .env
  fi
  export GIT_SHA="$1"
}

start() { docker compose up -d --no-build; }

healthy() {
  for _ in $(seq "$HEALTH_ATTEMPTS"); do
    if docker compose exec -T web python -c \
      "import urllib.request as r; r.urlopen('http://127.0.0.1:8000/readyz', timeout=4)" 2> /dev/null; then
      return 0
    fi
    sleep "$HEALTH_WAIT_SECONDS"
  done
  return 1
}

dump_database() {
  if [ -z "$(docker compose ps -q db)" ]; then
    log "No running database yet, no dump"
    return
  fi
  mkdir -p "$DUMP_DIR" && chmod 700 "$DUMP_DIR"
  local file
  file="$DUMP_DIR/$(date -u +%Y%m%dT%H%M%SZ)-before-${1:0:7}.dump"
  # shellcheck disable=SC2016 # expanded inside the container
  docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB"' > "$file"
  log "Database dump: $file"
  find "$DUMP_DIR" -name '*.dump' | sort | head -n "-$DUMPS_TO_KEEP" | xargs -r rm --
}

remove_old_images() {
  docker image ls shopflow-backend --format '{{.Tag}}' | while read -r tag; do
    if [ "$tag" != "$1" ] && [ "$tag" != "$2" ]; then
      docker image rm "shopflow-backend:$tag" > /dev/null 2>&1 || true
    fi
  done
}

main() {
  local new="${1:-}" old
  [[ "$new" =~ ^[0-9a-f]{40}$ ]] || fail "Usage: deploy.sh <full commit sha>"
  cd "$APP_DIR" || fail "APP_DIR $APP_DIR does not exist"
  [ -f .env ] || fail "$APP_DIR/.env is missing"
  docker image inspect "shopflow-backend:$new" > /dev/null 2>&1 \
    || fail "Image shopflow-backend:$new was not loaded"

  old="$(git rev-parse HEAD)"
  log "Deploying ${new:0:7} (now ${old:0:7})"
  git fetch --quiet origin "$BRANCH"
  dump_database "$new"

  use_version "$new"
  if ! docker compose run --rm -T migrate; then
    use_version "$old"
    fail "Migration failed. ${old:0:7} is still running."
  fi

  if start && healthy; then
    remove_old_images "$new" "$old"
    log "Deployed ${new:0:7}"
    return
  fi

  docker compose logs --tail 50 web || true
  if ! docker image inspect "shopflow-backend:$old" > /dev/null 2>&1; then
    fail "${new:0:7} is not healthy, and there is no image of ${old:0:7} to go back to."
  fi
  use_version "$old"
  if start && healthy; then
    fail "${new:0:7} was not healthy. Rolled back to ${old:0:7}."
  fi
  fail "${new:0:7} was not healthy, and ${old:0:7} did not start either. Check the server."
}

# The script itself arrives on stdin: without /dev/null, docker would read the rest of it.
main "$@" < /dev/null
