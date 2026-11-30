ARG BUILD_FROM=ghcr.io/home-assistant/amd64-base-python:3.12-alpine3.24-2026.10.3
FROM ${BUILD_FROM}

WORKDIR /opt/meal_planner

# Time zone database for zoneinfo (HA's time zone drives 'today').
RUN apk add --no-cache tzdata

# Only packages with musllinux wheels, so nothing compiles on the Pi.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY run.sh /run.sh
RUN sed -i 's/\r$//' /run.sh && chmod a+x /run.sh

CMD ["/run.sh"]
