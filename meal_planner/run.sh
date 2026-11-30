#!/bin/sh
cd /opt/meal_planner || exit 1
# Proxy headers are disabled on purpose: the source-IP check in app.main must
# see the real TCP peer (the ingress proxy, 172.30.32.2), not X-Forwarded-For.
set -- python -m uvicorn app.main:app --host 0.0.0.0 --port 8099 --no-proxy-headers

# Under s6-overlay (HA base images) the container environment, including
# SUPERVISOR_TOKEN, is restored by with-contenv. Fall back to a plain start.
for wrapper in /command/with-contenv /usr/bin/with-contenv; do
  if [ -x "$wrapper" ]; then
    exec "$wrapper" "$@"
  fi
done
exec "$@"
