#!/bin/sh
# LHTech Sales container entrypoint: the dashboard in the foreground, the
# heartbeat loop kept running beside it.
#
# - The home folder (SELLBIRD_HOME, the client's volume) is seeded on the
#   first command; an empty .env is created so the dashboard can save
#   settings into it. Secrets stay in Coolify's environment, not in .env.
# - Until the instance is trained, `sellbird run` exits at once ("isn't set
#   up yet"), so the loop below simply retries every minute.
# - To keep the heartbeat off (e.g. while onboarding), create
#   $SELLBIRD_HOME/data/heartbeat.off. Sending itself is paused and resumed
#   from the dashboard as usual.
set -eu

HOME_DIR="${SELLBIRD_HOME:-/srv/sellbird}"
mkdir -p "$HOME_DIR/data"
[ -f "$HOME_DIR/.env" ] || : > "$HOME_DIR/.env"

if [ -z "${SELLBIRD_PUBLIC_HOST:-}" ]; then
  echo "SELLBIRD_PUBLIC_HOST is not set; refusing to start." >&2
  exit 1
fi

heartbeat() {
  while true; do
    if [ ! -f "$HOME_DIR/data/heartbeat.off" ]; then
      sellbird run >> "$HOME_DIR/data/sellbird.log" 2>&1 < /dev/null || true
    fi
    sleep 60
  done
}
heartbeat &

exec sellbird dashboard --host 0.0.0.0 --port 5555
