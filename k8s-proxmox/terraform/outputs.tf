# Keep the existing output contract for inventory generation and other consumers.
output "master_nodes" {
  value = {
    for name, node in local.masters : name => {
      ip       = node.ip
      hostname = name
      vm_id    = node.vm_id
    }
  }
}

output "worker_nodes" {
  value = {
    for name, node in local.workers : name => {
      ip       = node.ip
      hostname = name
      vm_id    = node.vm_id
    }
  }
}

output "primary_master_ip" {
  value = local.masters["k8s-master-0"].ip
}
