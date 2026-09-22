# Config is baked into the image so the stack runs on any docker daemon
# (including remote contexts) without bind mounts.
FROM eclipse-mosquitto:2.0
COPY mosquitto.conf /mosquitto/config/mosquitto.conf
VOLUME ["/mosquitto/data"]
