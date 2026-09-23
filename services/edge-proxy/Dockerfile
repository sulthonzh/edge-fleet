# Config baked in (daemon-agnostic: no bind mounts). The upstream is
# templated because it differs per deployment: "ingest:8080" on the compose
# network, "127.0.0.1:18081" under Nomad host networking.
FROM nginx:1.27-alpine
ENV INGEST_UPSTREAM=http://ingest:8080
COPY templates/ /etc/nginx/templates/
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
  CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8080/health"]
