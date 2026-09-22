# syntax=docker/dockerfile:1
FROM python:3.12-slim AS builder
WORKDIR /build
COPY pyproject.toml ./
COPY src/ src/
RUN pip install --no-cache-dir --prefix=/install .

FROM python:3.12-slim AS test
WORKDIR /app
RUN pip install --no-cache-dir pytest pytest-cov pymodbus==3.8.6
COPY pyproject.toml ./
COPY src/ src/
COPY tests/ tests/
CMD ["python", "-m", "pytest", "-q"]

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
RUN useradd --system --uid 10003 --home /app plc
WORKDIR /app
COPY --from=builder /install /usr/local
COPY src/ ./
USER plc
EXPOSE 502
CMD ["python", "-m", "plc_sim.main"]
