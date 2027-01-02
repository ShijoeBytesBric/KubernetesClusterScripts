resource "proxmox_virtual_environment_container" "node" {
  for_each     = local.nodes
  node_name    = var.proxmox_node
  vm_id        = each.value.vm_id
  unprivileged = false

  operating_system {
    template_file_id = var.lxc_template
    type             = "ubuntu"
  }

  initialization {
    hostname = each.key
    ip_config {
      ipv4 {
        address = "${each.value.ip}/${var.network_cidr_prefix}"
        gateway = var.network_gateway
      }
    }
    dns {
      servers = [var.dns_server]
    }
    user_account {
      password = var.root_password
      keys     = var.ssh_public_key != "" ? [var.ssh_public_key] : []
    }
  }

  cpu {
    cores = each.value.cores
  }

  memory {
    dedicated = each.value.memory
  }

  disk {
    datastore_id = var.storage_pool
    size         = each.value.disk_size
  }

  network_interface {
    name   = "eth0"
    bridge = var.network_bridge
  }

  features {
    nesting = false
  }

  # The patch script starts the container only after its LXC config is ready.
  started = false

  lifecycle {
    ignore_changes = [started]

    precondition {
      condition     = length(distinct([for node in local.nodes : node.vm_id])) == length(local.nodes)
      error_message = "Container IDs must be unique across masters and workers."
    }

    precondition {
      condition     = each.value.vm_id >= 100 && floor(each.value.vm_id) == each.value.vm_id
      error_message = "Container IDs must be integers of at least 100."
    }

    precondition {
      condition     = can(cidrhost("${each.value.ip}/${var.network_cidr_prefix}", 0))
      error_message = "Each container must have a valid IPv4 address and network prefix."
    }

    precondition {
      condition     = length(distinct([for node in local.nodes : node.ip])) == length(local.nodes)
      error_message = "Container IPs must be unique across masters and workers."
    }
  }
}
