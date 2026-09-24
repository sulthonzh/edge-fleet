# syntax=docker/dockerfile:1
# test stage runs the orchestrator unit suite; runtime is the operator CLI.
FROM python:3.12-slim AS test
WORKDIR /app
RUN pip install --no-cache-dir pytest pytest-cov paho-mqtt==2.1.0 "cryptography>=43,<46"
COPY pytest.ini rollout.py ./
COPY tests/ tests/
CMD ["python", "-m", "pytest", "-q"]

FROM python:3.12-slim AS runtime
RUN pip install --no-cache-dir paho-mqtt==2.1.0 "cryptography>=43,<46"
WORKDIR /deploy
COPY rollout.py ./
COPY certs/ /certs/
COPY keys/ /keys/
RUN chmod 644 /certs/ops.crt /certs/ca.crt && chmod 600 /certs/ops.key /keys/manifest.key
ENV MANIFEST_KEY=/keys/manifest.key \
    MQTT_TLS=true \
    MQTT_CA=/certs/ca.crt \
    MQTT_CERT=/certs/ops.crt \
    MQTT_KEY=/certs/ops.key
ENTRYPOINT ["python", "/deploy/rollout.py"]
