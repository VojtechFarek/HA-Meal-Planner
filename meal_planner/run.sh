#!/bin/sh
cd /opt/meal_planner || exit 1
# Proxy headers are disabled on purpose: the source-IP check in app.main must
# see the real TCP peer (the ingress proxy, 172.30.32.2), not X-Forwarded-For.
exec python -m uvicorn app.main:app --host 0.0.0.0 --port 8099 --no-proxy-headers
