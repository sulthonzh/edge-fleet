# Edge gateway fleet on Nomad — one task per device identity.
#
# Each gateway image carries only its own mTLS certificate (built via the
# DEVICE_ID build arg), and its durable SQLite outbox lives on the host at
# /tmp/edgefleet/<gw-id> so it survives task restarts — the same semantics as
# the compose named volumes. Task output is teed into the outbox volume:
# edge hosts are remote and containers are replaced often, so logs must
# outlive the container that wrote them.
#
# Deployed independently from edge-core so a gateway rollout can never block
# the site core. Images are served by the edge-local registry
# (registry:2 on the site host, 127.0.0.1:5000) — the real-world edge
# pattern for constrained links.
#
#   nomad job run deploy/nomad/edge-gateways.nomad.hcl

job "edge-gateways" {
  datacenters = ["*"]
  type        = "service"

  group "gateways" {
    count = 1

    # staged updates, swarm-comparable: one task at a time with an
    # observation window; failures halt the rollout for operator action
    update {
      max_parallel      = 1
      min_healthy_time  = "15s"
      healthy_deadline  = "3m"
      progress_deadline = "8m"
      health_check      = "task_states"
    }
    restart {
      attempts = 3
      interval = "5m"
      delay    = "10s"
      mode     = "fail"
    }
    reschedule {
      attempts       = 12
      interval       = "24h"
      delay          = "15s"
      delay_function = "exponential"
      max_delay      = "3m"
      unlimited      = false
    }

    task "gw-001" {
      driver = "docker"
      config {
        image        = "localhost:5000/edge-fleet-gw-001:latest"
        network_mode = "host"
        volumes      = ["/tmp/edgefleet/gw-001:/data"]
        command      = "sh"
        args         = ["-c", "python -m gateway.main 2>&1 | tee /data/task-output.log"]
      }
      env {
        GATEWAY_ID           = "gw-001"
        BROKER_HOST          = "127.0.0.1"
        BROKER_PORT          = "8883"
        MQTT_TLS             = "true"
        MQTT_CA              = "/certs/ca.crt"
        MQTT_CERT            = "/certs/device.crt"
        MQTT_KEY             = "/certs/device.key"
        TELEMETRY_INTERVAL_S = "2"
        CONNECTIVITY_PROFILE = "stable"
        BUFFER_PATH          = "/data/outbox.db"
        HEARTBEAT_PATH       = "/tmp/gateway-heartbeat"
      }
      resources {
        cpu    = 100
        memory = 96
      }
    }

    task "gw-002" {
      driver = "docker"
      config {
        image        = "localhost:5000/edge-fleet-gw-002:latest"
        network_mode = "host"
        volumes      = ["/tmp/edgefleet/gw-002:/data"]
        command      = "sh"
        args         = ["-c", "python -m gateway.main 2>&1 | tee /data/task-output.log"]
      }
      env {
        GATEWAY_ID           = "gw-002"
        BROKER_HOST          = "127.0.0.1"
        BROKER_PORT          = "8883"
        MQTT_TLS             = "true"
        MQTT_CA              = "/certs/ca.crt"
        MQTT_CERT            = "/certs/device.crt"
        MQTT_KEY             = "/certs/device.key"
        TELEMETRY_INTERVAL_S = "2"
        CONNECTIVITY_PROFILE = "stable"
        BUFFER_PATH          = "/data/outbox.db"
        HEARTBEAT_PATH       = "/tmp/gateway-heartbeat"
      }
      resources {
        cpu    = 100
        memory = 96
      }
    }

    task "gw-003" {
      driver = "docker"
      config {
        image        = "localhost:5000/edge-fleet-gw-003:latest"
        network_mode = "host"
        volumes      = ["/tmp/edgefleet/gw-003:/data"]
        command      = "sh"
        args         = ["-c", "python -m gateway.main 2>&1 | tee /data/task-output.log"]
      }
      env {
        GATEWAY_ID           = "gw-003"
        BROKER_HOST          = "127.0.0.1"
        BROKER_PORT          = "8883"
        MQTT_TLS             = "true"
        MQTT_CA              = "/certs/ca.crt"
        MQTT_CERT            = "/certs/device.crt"
        MQTT_KEY             = "/certs/device.key"
        TELEMETRY_INTERVAL_S = "2"
        CONNECTIVITY_PROFILE = "flaky"
        PROFILE_ONLINE_S     = "40"
        PROFILE_OFFLINE_S    = "20"
        BUFFER_PATH          = "/data/outbox.db"
        HEARTBEAT_PATH       = "/tmp/gateway-heartbeat"
      }
      resources {
        cpu    = 100
        memory = 96
      }
    }

    task "gw-004" {
      driver = "docker"
      config {
        image        = "localhost:5000/edge-fleet-gw-004:latest"
        network_mode = "host"
        volumes      = ["/tmp/edgefleet/gw-004:/data"]
        command      = "sh"
        args         = ["-c", "python -m gateway.main 2>&1 | tee /data/task-output.log"]
      }
      env {
        GATEWAY_ID           = "gw-004"
        BROKER_HOST          = "127.0.0.1"
        BROKER_PORT          = "8883"
        MQTT_TLS             = "true"
        MQTT_CA              = "/certs/ca.crt"
        MQTT_CERT            = "/certs/device.crt"
        MQTT_KEY             = "/certs/device.key"
        TELEMETRY_INTERVAL_S = "2"
        CONNECTIVITY_PROFILE = "satellite"
        PROFILE_ONLINE_S     = "12"
        PROFILE_OFFLINE_S    = "36"
        BUFFER_PATH          = "/data/outbox.db"
        HEARTBEAT_PATH       = "/tmp/gateway-heartbeat"
      }
      resources {
        cpu    = 100
        memory = 96
      }
    }

    task "gw-005" {
      driver = "docker"
      config {
        image        = "localhost:5000/edge-fleet-gw-005:latest"
        network_mode = "host"
        volumes      = ["/tmp/edgefleet/gw-005:/data"]
        command      = "sh"
        args         = ["-c", "python -m gateway.main 2>&1 | tee /data/task-output.log"]
      }
      env {
        GATEWAY_ID           = "gw-005"
        BROKER_HOST          = "127.0.0.1"
        BROKER_PORT          = "8883"
        MQTT_TLS             = "true"
        MQTT_CA              = "/certs/ca.crt"
        MQTT_CERT            = "/certs/device.crt"
        MQTT_KEY             = "/certs/device.key"
        TELEMETRY_INTERVAL_S = "2"
        CONNECTIVITY_PROFILE = "longhaul"
        PROFILE_ONLINE_S     = "15"
        PROFILE_OFFLINE_S    = "75"
        BUFFER_PATH          = "/data/outbox.db"
        HEARTBEAT_PATH       = "/tmp/gateway-heartbeat"
      }
      resources {
        cpu    = 100
        memory = 96
      }
    }
  }
}
