# Dev/lab Nomad agent config for a single-host edge site.
# Verified bring-up sequence in docs/nomad.md.

datacenter = "dc1"
data_dir   = "/tmp/nomad-dev"

server {
  enabled = true
  bootstrap_expect = 1
}

client {
  enabled = true
  # lab VM runs hot on disk; the default 80% GC threshold would fight the
  # allocations during verification
  gc_disk_usage_threshold = 99
  # gateway tasks mount host paths (/tmp/edgefleet/<gw>:/data) for their
  # durable outboxes
  host_volume "edgefleet" {
    path      = "/tmp/edgefleet"
    read_only = false
  }
}

plugin "docker" {
  config {
    volumes {
      enabled = true
    }
  }
}

bind_addr = "0.0.0.0"
