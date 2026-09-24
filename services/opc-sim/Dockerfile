# syntax=docker/dockerfile:1
FROM python:3.12-slim AS builder
WORKDIR /build
COPY pyproject.toml ./
COPY src/ src/
RUN pip install --no-cache-dir --prefix=/install .

FROM python:3.12-slim AS test
WORKDIR /app
RUN pip install --no-cache-dir pytest pytest-cov asyncua==1.1.8
COPY pyproject.toml ./
COPY src/ src/
COPY tests/ tests/
CMD ["python", "-m", "pytest", "-q"]

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
RUN useradd --system --uid 10004 --home /app opc
WORKDIR /app
COPY --from=builder /install /usr/local
COPY src/ ./
USER opc
EXPOSE 4840
CMD ["python", "-m", "opc_sim.main"]
