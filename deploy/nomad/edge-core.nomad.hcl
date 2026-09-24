# Edge site core services on Nomad: broker (mTLS) + ingest + edge proxy.
# Deployed independently from the gateways job so a gateway rollout can never
# block the site core (and vice versa). See deploy/nomad/edge-gateways.nomad.hcl
# for the device fleet and docs/nomad.md for the verified bring-up sequence.
#
# Networking note: broker and ingest use the docker driver's native
# `network_mode = "host"` so everything on the edge node shares one netns —
# the same topology as the compose reference deployment. Nomad's group-level
# networking with static ports would place them on a bridge with published
# ports, which breaks the 127.0.0.1 wiring the fleet uses. The proxy is the
# exception: it keeps bridge networking with a published port because its
# in-container port (8080) must not collide with whatever else the node runs.
#
#   nomad job run deploy/nomad/edge-core.nomad.hcl

job "edge-core" {
  datacenters = ["*"]
  type        = "service"

  group "core" {
    count = 1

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

    task "broker" {
      driver = "docker"
      config {
        image        = "localhost:5000/edge-fleet-broker:latest"
        network_mode = "host"
      }
      resources {
        cpu    = 100
        memory = 64
      }
    }

    task "ingest" {
      driver = "docker"
      config {
        image        = "localhost:5000/edge-fleet-ingest:latest"
        network_mode = "host"
        volumes      = ["/tmp/edgefleet/ingest:/data"]
      }
      env {
        TS_PATH       = "/data/telemetry.db"
        PERSIST_PATH  = "/data/registry.db"
        RETENTION_HOURS = "168"
        BROKER_HOST   = "127.0.0.1"
        BROKER_PORT   = "8883"
        MQTT_TLS      = "true"
        MQTT_CA       = "/certs/ca.crt"
        MQTT_CERT     = "/certs/ingest.crt"
        MQTT_KEY      = "/certs/ingest.key"
        API_PORT      = "18081"
        STALE_AFTER_S = "30"
      }
      resources {
        cpu    = 100
        memory = 96
      }
    }
  }

  group "proxy" {
    count = 1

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

    network {
      port "proxy_api" {
        static = 18090
        to     = 8080
      }
    }

    task "edge-proxy" {
      driver = "docker"
      config {
        image = "localhost:5000/edge-fleet-edge-proxy:latest"
        ports = ["proxy_api"]
      }
      env {
        INGEST_UPSTREAM = "http://127.0.0.1:18081"
      }
      resources {
        cpu    = 50
        memory = 48
      }
    }
  }
}
