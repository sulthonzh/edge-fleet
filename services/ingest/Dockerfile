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
RUN useradd --system --uid 10002 --home /app ingest \
    && mkdir -p /data && chown ingest:ingest /data
WORKDIR /app
COPY --from=builder /install /usr/local
COPY src/ ./
COPY certs/ /certs/
RUN chown ingest:ingest /certs/* && chmod 600 /certs/ingest.key
USER ingest
VOLUME ["/data"]
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=6 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=2).status==200 else 1)"]
CMD ["python", "-m", "ingest.main"]
