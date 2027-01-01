# Infrastructure shape is data; both roles use the same container resource.
locals {
  masters = {
    for i in range(var.master_count) :
    "k8s-master-${i}" => {
      vm_id     = var.master_id_start + i
      ip        = "${var.master_ip_base}.${var.master_ip_start + i}"
      cores     = var.master_cores
      memory    = var.master_memory
      disk_size = var.master_disk_size
    }
  }

  workers = {
    for i in range(var.worker_count) :
    "k8s-worker-${i}" => {
      vm_id     = var.worker_id_start + i
      ip        = "${var.worker_ip_base}.${var.worker_ip_start + i}"
      cores     = var.worker_cores
      memory    = var.worker_memory
      disk_size = var.worker_disk_size
    }
  }

  nodes = merge(local.masters, local.workers)
}
