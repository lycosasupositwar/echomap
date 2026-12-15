ARG BUILD_FROM=ghcr.io/home-assistant/amd64-base-python:3.12-alpine3.20
FROM $BUILD_FROM

WORKDIR /app

RUN pip install --no-cache-dir "numpy>=1.26.4,<2.0"
RUN python3 -c "import numpy as np; print('NumPy OK:', np.__version__)"

# Bundle add-on python modules, entrypoint, and synced HA integration
COPY *.py /app/
COPY run.sh /app/run.sh
COPY bundled_integration/echomap /opt/echomap/custom_components/echomap

RUN sed -i 's/\r$//' /app/run.sh && chmod a+x /app/run.sh

CMD ["/app/run.sh"]
