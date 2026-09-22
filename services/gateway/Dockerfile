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
RUN pip install --no-cache-dir pytest pytest-cov paho-mqtt==2.1.0
COPY pyproject.toml ./
COPY src/ src/
COPY tests/ tests/
CMD ["python", "-m", "pytest", "-q"]

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
RUN useradd --system --uid 10001 --home /app gateway \
    && mkdir -p /data && chown gateway:gateway /data
WORKDIR /app
COPY --from=builder /install /usr/local
COPY src/ ./
USER gateway
VOLUME ["/data"]
CMD ["python", "-m", "gateway.main"]
