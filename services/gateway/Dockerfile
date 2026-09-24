# syntax=docker/dockerfile:1
# Multi-stage build:
#   builder  – install dependencies into /install prefix
#   test     – runs the unit test suite (used by scripts/test-unit.sh)
#   runtime  – minimal production image, non-root, no build tooling
FROM python:3.12-slim AS builder
WORKDIR /build
COPY pyproject.toml ./
COPY src/ src/
RUN pip install --no-cache-dir --prefix=/install .

FROM python:3.12-slim AS test
WORKDIR /app
RUN pip install --no-cache-dir pytest pytest-cov paho-mqtt==2.1.0 pymodbus==3.8.6 "cryptography>=43,<46"
COPY pyproject.toml ./
COPY src/ src/
COPY tests/ tests/
CMD ["python", "-m", "pytest", "-q"]

FROM python:3.12-slim AS runtime
# DEVICE_ID selects which generated client certificate this device image
# carries (see scripts/gen-certs.sh). Each gateway bakes only its own identity.
ARG DEVICE_ID
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
RUN useradd --system --uid 10001 --home /app gateway \
    && mkdir -p /data && chown gateway:gateway /data
WORKDIR /app
COPY --from=builder /install /usr/local
COPY src/ ./
COPY certs/${DEVICE_ID}.crt /certs/device.crt
COPY certs/${DEVICE_ID}.key /certs/device.key
COPY certs/ca.crt /certs/ca.crt
COPY manifest-pub.pem /app/manifest-pub.pem
RUN chown gateway:gateway /certs/* \
    && chmod 600 /certs/device.key \
    && chmod 644 /certs/device.crt /certs/ca.crt
USER gateway
VOLUME ["/data"]
ENV MANIFEST_PUBKEY=/app/manifest-pub.pem
CMD ["python", "-m", "gateway.main"]
