# Kubernetes Cluster Automation for Proxmox

Provision a small, single-control-plane Kubernetes homelab using Terraform, Proxmox LXC, and Ansible.

## Architecture

```mermaid
flowchart TD
    A[Master and worker specifications] --> P[API token ACL preflight]
    P --> B[Common LXC resource]
    B --> C[terraform_data per container]
    C --> D[Reconcile LXC settings and start]
    D --> E[SSH readiness]
    E --> F[Terraform outputs to Ansible inventory]
    F --> G[Common node bootstrap]
    G --> H[Initialize control plane and Calico]
    H --> I[Join workers]
    I --> J[Verify expected nodes and workloads]
```

Terraform owns container creation and resource sizing. The host-side Python script manages only the LXC settings needed for this homelab. Ansible owns the Kubernetes software and cluster configuration. The deployment script coordinates these three responsibilities; it does not duplicate any provisioning logic.

| Path | Responsibility |
| --- | --- |
| `k8s-proxmox/terraform/locals.tf` | Role-specific node specifications and common node map |
| `k8s-proxmox/terraform/main.tf` | Shared Proxmox container resource |
| `k8s-proxmox/terraform/provisioning.tf` | Per-container patch lifecycle |
| `k8s-proxmox/scripts/bootstrap_access.py` | Preview, reconcile and verify token ACLs |
| `k8s-proxmox/scripts/patch_lxc.py` | Idempotent LXC patch and start |
| `k8s-proxmox/scripts/inventory.py` | Convert Terraform outputs to inventory |
| `k8s-proxmox/ansible/` | Common, master, and worker roles |
| `k8s-proxmox/deploy.sh` | Deployment, resume, and cleanup |
| `k8s-proxmox/tests/` | Host-independent regression tests |

## Requirements

- Run infrastructure provisioning **as root on the Proxmox node that owns the containers**. The patch uses local `pct` and `/etc/pve/lxc`; it is not a remote API operation. This project targets one Proxmox host, one Kubernetes control plane and at least one worker; it does not implement HA or automatic Kubernetes node removal.
- Terraform >= 1.4, Python >= 3.11, SSH, and an existing Proxmox API token (privilege separation enabled). Access to the local `pveum` CLI is required for the permission preflight.
- An Ubuntu LXC template supported by Docker's apt repository (Ubuntu 24.04 LTS recommended). Select an actual template installed on your host. The previous Terraform default is retained for migration compatibility; set `lxc_template` explicitly for new clusters. Ensure the host has `overlay` and `br_netfilter` kernel modules loaded and suitable swap/cgroup settings.
- Network access from the guests to package repositories and container registries.

**Homelab security:** This configuration uses privileged LXC containers, disables AppArmor confinement, drops no capabilities, exposes devices, and mounts kernel interfaces. Containers share the Proxmox kernel; this is not a production or multi-tenant isolation boundary. Use VMs or a hardened supported environment for untrusted workloads. The existing insecure API TLS behavior is configurable with `proxmox_insecure`; set it to `false` with a trusted certificate. SSH uses trust-on-first-use with a dedicated known-hosts file, not disabled host-key checking.

## Setup

From the repository root:

```bash
cd k8s-proxmox
cp terraform/terraform.tfvars.example terraform/terraform.tfvars
# Edit the API endpoint/token, actual template, network, sizing and credentials.
# Reserve unused VM IDs for the cluster; don't reuse IDs owned by other guests.

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
ansible-galaxy collection install -r ansible/requirements.yml
```

For a new token, create it once on the owning Proxmox host:

```bash
pveum user token add root@pam terraform --privsep 1
```

Store the returned token ID and secret in `terraform/terraform.tfvars`. The secret is displayed only on creation; if your token already exists, keep it and do not regenerate it. The deployment script configures the required ACLs, not the token secret or its owner's permissions.

The script defaults to `~/.ssh/k8s_proxmox` for the SSH private key. Set its matching public key in Terraform's `ssh_public_key`; password-only login is not supported by the deployment script. Override the private key or virtual environment if needed:

```bash
SSH_KEY="$HOME/.ssh/id_ed25519" ANSIBLE_VENV="$PWD/.venv" ./deploy.sh
```

Keep credentials, local state and generated inventory private. Terraform may store sensitive input values in its state. Do not commit them.

## Deployment

```bash
./deploy.sh
```

The script initializes Terraform without upgrading the selected provider on every run, checks the API token's effective ACLs using the local Proxmox CLI, and previews any missing permissions. Review the exact paths, role privileges, and token ID, then type `yes` to approve ACL changes. If the required permissions already exist, no ACL changes or extra confirmation are needed. It verifies access again before running Terraform apply; review the Terraform plan separately before approving infrastructure changes.

### Proxmox access preflight

The ACL helper evaluates the same Terraform locals and variables used to create containers. It does not parse HCL itself, store the API token secret, generate credentials, modify the owning user's ACLs, or disable privilege separation. It reconciles the following roles:

| ACL path | Role | Purpose |
| --- | --- | --- |
| `/` | `TerraformPrivilegedLXC` | Custom role containing only `Sys.Modify`, required for privileged LXC creation |
| `/vms/<configured-id>` | `PVEVMAdmin` | Manage the specific cluster VM IDs |
| `/storage/<template-storage>`, `/storage/<disk-storage>` | `PVEDatastoreUser` | Read and allocate space on the configured storage |
| `/nodes/<configured-node>` | `PVEAuditor` | Read node information |
| `/sdn/zones/localnetwork/<configured-bridge>` | `PVESDNUser` | Use the configured ordinary Linux bridge |

All newly granted ACLs use `propagate=0`. The builtin roles include additional privileges beyond the minimum checks but are scoped to the named resources. **`Sys.Modify` at `/` is a powerful datacenter permission**, even without inheritance. Only use this bootstrap for a trusted homelab token; the script will not assign Administrator or escalate the owning user. This workflow supports an existing local Linux bridge (for example `vmbr0`), not a custom SDN zone or VLAN-tagged interface.

Missing ACLs require interactive approval; the script fails closed on missing owner permissions, explicit NoAccess, ineffective existing ACLs, incompatible roles, expired tokens, or post-change verification failures. For a read-only preview:

```bash
./deploy.sh --check-access
```

ACL grants are intentionally not deleted by `--destroy` or worker scale-down: the token may be in use by other automation. Review and remove stale token ACLs in Datacenter → Permissions if IDs or resources are repurposed, and revoke the token once it is no longer needed. No secret is stored in the preflight configuration.

| Command | Purpose |
| --- | --- |
| `./deploy.sh --check-access` | Preview missing API token ACLs without changing them |
| `./deploy.sh --from-step 1` | Check/approve API access, provision containers, patch, wait, regenerate inventory and configure |
| `./deploy.sh --from-step 2` | Reconcile/start existing containers and wait for SSH, then continue |
| `./deploy.sh --from-step 3` or `./deploy.sh --ansible` | Regenerate inventory from state and configure the reachable nodes |
| `./deploy.sh --from-step 4` | Use existing inventory to configure/verify Kubernetes |
| `./deploy.sh --destroy` | Review and destroy managed infrastructure, then clean generated inventory and its SSH entries |

The provisioner depends on its container through the Terraform resource reference. It runs on creation, relevant container changes (including a same-ID replacement), and when the patch script changes. A running container whose LXC configuration is already correct is not restarted. The script preserves unrelated active LXC directives and snapshot sections. Do not edit the same container or take snapshots concurrently with deployment. If the config does require changes, the container is stopped and started; plan for downtime.

Terraform deliberately ignores subsequent changes to the `started` field: the patch/recovery step owns startup. Step 2 uses the same patch routine and waits for actual SSH connectivity instead of fixed initialization sleeps.

### Configuration

- **Infrastructure:** `terraform/terraform.tfvars` — one control plane, worker count, node IDs/IPs, CPU, memory and disk.
- **Kubernetes:** `ansible/group_vars/all.yml` — Kubernetes minor version, pod CIDR, Calico version and containerd configuration path. New deployments use the Kubernetes 1.37 minor series and Calico 3.33.1, a tested combination in the Calico compatibility matrix. Kubernetes packages are installed from the matching signed repository, checked against the selected minor, and held; kubeadm uses its installed patch version to select control-plane images. The playbook rejects an implicit minor-version upgrade of an already configured node. Existing clusters require a deliberate kubeadm and Calico upgrade workflow.
- **Scaling down:** remove/decommission the Kubernetes Node object deliberately before reducing the Terraform worker count.

## Migration from the previous Terraform layout

**Existing clusters only.** Do not apply the new configuration with the old addresses still in state. Resource addresses changed, so Terraform could propose deleting/recreating the containers. The deployment script guards the default local state against this mistake, but direct Terraform execution does not.

1. Stop other Terraform operations. Keep your existing `terraform.tfvars` and lock file. Remove the old unused `k8s_version`, `pod_network_cidr`, and `calico_version` assignments from the tfvars; retain your preferred values in Ansible.
2. Back up state securely, then initialize without upgrading:

```bash
cd terraform
umask 077
terraform state pull > "$HOME/k8s-state-before-refactor.json"
terraform init
terraform state list
```

3. Move each existing container to its corresponding new address, keeping its key. For example, the default one-master/two-worker deployment:

```bash
terraform state mv 'proxmox_virtual_environment_container.master["k8s-master-0"]' 'proxmox_virtual_environment_container.node["k8s-master-0"]'
terraform state mv 'proxmox_virtual_environment_container.worker["k8s-worker-0"]' 'proxmox_virtual_environment_container.node["k8s-worker-0"]'
terraform state mv 'proxmox_virtual_environment_container.worker["k8s-worker-1"]' 'proxmox_virtual_environment_container.node["k8s-worker-1"]'
```

Repeat for **every** additional worker address in your state. Do not move the old `null_resource` instances to the different `terraform_data` type. Their removal is state-only (there is no destroy provisioner); the plan should create new `terraform_data` instances.

4. Run `terraform plan`. Verify that no existing LXC container will be destroyed or replaced because of the refactor. Investigate any unrelated provider or networking changes before approving. After validation, return to `k8s-proxmox` and run `./deploy.sh`.

If an old deployment has multiple independent masters, stop and migrate that topology separately; this implementation explicitly supports only one control plane.

## Validation and troubleshooting

Run local checks without contacting Proxmox:

```bash
cd k8s-proxmox
bash -n deploy.sh
python3 -m unittest discover -s tests -v
terraform -chdir=terraform fmt -check
terraform -chdir=terraform init -backend=false
terraform -chdir=terraform validate
(cd ansible && ../.venv/bin/ansible-playbook --syntax-check -i ../tests/hosts.ini site.yml)
```

- On HTTP 403, run `./deploy.sh --check-access` and `pveum user token permissions <user@realm> <token-name>` on the Proxmox host. Never paste token secrets or state into issue reports. An API may also have root-user-only restrictions; the access check does not bypass them.
- On patch or startup failure, inspect `pct status <id>` and the container config on its owning node. A failed patch does not silently proceed.
- On SSH failure, confirm the key and guest IP. After intentionally recreating a container, verify its new host key through the Proxmox console before removing an outdated entry: `ssh-keygen -f ansible/inventory/known_hosts -R <ip>`.
- Ansible reports the expected nodes' actual Ready condition, checks CoreDNS, kube-proxy and Calico rollout status, and prints nodes/pods. Investigate an unhealthy rollout rather than suppressing errors.
- If APT rejects the retired 1.31 repository with `Signature Packet v3`, update the PR branch and rerun `./deploy.sh --ansible` after provisioning. The common role removes the stale project-managed Kubernetes source before the first APT cache refresh and recreates it with the supported version and its own keyring. APT signature validation remains enabled; an upstream signature failure still stops deployment. No container recreation is needed for this package-installation failure.
- For a partial failed `kubeadm init` or join, diagnose the failure before rerunning. Never automatically reset a working node.

## Reference

- [Proxmox user management and API tokens](https://github.com/proxmox/pve-docs/blob/master/pveum.adoc)
- [Proxmox privileged-container permissions](https://lists.proxmox.com/pipermail/pve-devel/2025-July/073993.html)
- [Terraform console](https://developer.hashicorp.com/terraform/cli/commands/console)
- [Terraform for_each](https://developer.hashicorp.com/terraform/language/meta-arguments/for_each)
- [Terraform terraform_data](https://developer.hashicorp.com/terraform/language/resources/terraform-data)
- [Terraform lifecycle](https://developer.hashicorp.com/terraform/language/meta-arguments/lifecycle)
- [BPG Proxmox container documentation (v0.66.0)](https://github.com/bpg/terraform-provider-proxmox/blob/v0.66.0/docs/resources/virtual_environment_container.md)
