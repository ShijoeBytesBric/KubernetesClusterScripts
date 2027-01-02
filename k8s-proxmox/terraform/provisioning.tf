resource "terraform_data" "patch_lxc_config" {
  # Key the provisioner by the same non-sensitive node specifications.
  for_each = local.nodes

  triggers_replace = {
    container_id = proxmox_virtual_environment_container.node[each.key].id
    script_hash  = filesha256("${path.module}/../scripts/patch_lxc.py")
  }

  lifecycle {
    # An ID alone does not detect recreation with the same VM ID.
    # In-place updates also rerun the idempotent patch.
    replace_triggered_by = [
      proxmox_virtual_environment_container.node[each.key]
    ]
  }

  provisioner "local-exec" {
    command = "python3 \"${path.module}/../scripts/patch_lxc.py\" ${each.value.vm_id}"
  }
}
