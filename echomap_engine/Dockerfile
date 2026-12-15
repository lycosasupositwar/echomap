ARG BUILD_FROM=ghcr.io/home-assistant/amd64-base-python:3.12-alpine3.20
FROM $BUILD_FROM

WORKDIR /app

# Bundle the Home Assistant custom component for runtime sync to /config/custom_components/echomap
COPY custom_components/echomap /opt/echomap/custom_components/echomap
COPY echomap_engine/run.sh /app/run.sh
COPY echomap_engine/engine.py /app/engine.py

RUN chmod a+x /app/run.sh

CMD ["/app/run.sh"]
