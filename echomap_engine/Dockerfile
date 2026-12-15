ARG BUILD_FROM=ghcr.io/home-assistant/amd64-base-python:3.12-alpine3.20
FROM $BUILD_FROM

WORKDIR /app

# Bundle add-on entrypoint scripts from the echomap_engine/ build context
COPY run.sh /app/run.sh
COPY engine.py /app/engine.py

RUN chmod a+x /app/run.sh

CMD ["/app/run.sh"]
