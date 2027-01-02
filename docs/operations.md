# Operations guide

Start with the [README](../README.md) for prerequisites, configuration and the deployment command. This guide covers permission management, recovery, infrastructure changes and validation.

## Host preparation and configuration

Confirm the host kernel provides the required modules (they may be built into the kernel):

```bash
modprobe overlay
modprobe br_netfilter
```

Check that the host has suitable swap/cgroup settings. To discover Ubuntu templates and storage:

```bash
pveam update
pveam available --section system
pveam list local
pvesm status
```

If needed, use `pveam download local <template-filename>` with a filename from the available list. Set `lxc_template` to the exact volume ID shown by `pveam list local`; use the correct storage name if it is not `local`. Choose an Ubuntu release supported by Docker's repository. Ubuntu 26.10 was used in the verified deployment.

The default private key is `~/.ssh/k8s_proxmox`, and the default Ansible environment is `.venv` in the project directory. To override either:

```bash
SSH_KEY="$HOME/.ssh/id_ed25519" ANSIBLE_VENV="$PWD/.venv" ./deploy.sh
```

The public key in Terraform must match the private key used at deployment time. Password-only SSH is not supported. Trust-on-first-use is scoped to a dedicated known-hosts file.

## Security and permissions

Use VMs or a hardened supported environment for untrusted workloads. Terraform state may contain secrets even when variables are marked sensitive; protect state, tfvars, credentials and generated inventory. API token secrets are only displayed at creation; do not regenerate a working token.

### API access preflight

`scripts/bootstrap_access.py` uses Terraform's evaluated configuration to derive the required ACL paths and checks the configured token's effective permissions using `pveum`. It does not parse HCL itself, generate tokens, store token secrets, modify its owner's privileges or disable privilege separation.

| ACL path | Role | Purpose |
| --- | --- | --- |
| `/` | `TerraformPrivilegedLXC` | Custom role containing only `Sys.Modify`, required for privileged LXC creation |
| `/vms/<configured-id>` | `PVEVMAdmin` | Manage configured container IDs |
| `/storage/<template-storage>`, `/storage/<disk-storage>` | `PVEDatastoreUser` | Read and allocate storage |
| `/nodes/<configured-node>` | `PVEAuditor` | Read node information |
| `/sdn/zones/localnetwork/<configured-bridge>` | `PVESDNUser` | Use the configured ordinary Linux bridge |

New ACLs use `propagate=0`. Built-in roles have additional privileges beyond the checks, but are scoped to the listed resources. **`Sys.Modify` at `/` is a powerful datacenter permission**, even without inheritance. Only approve it for a trusted homelab token. The script never grants Administrator and does not increase the owner's permissions. Custom SDN zones and VLAN-tagged interfaces are outside this workflow.

Preview ACLs without modifying them:

```bash
./deploy.sh --check-access
```

The full deployment requests explicit permission before adding missing ACLs, then verifies them before Terraform apply. It fails closed on an expired token, insufficient owner permissions, incompatible roles, explicit NoAccess, ineffective existing ACLs or post-change verification errors. If access already exists, no additional permission confirmation is needed.

Destroy and scale-down intentionally leave ACLs in place because the token may be used by other automation. Review and revoke stale grants from Datacenter → Permissions when IDs or resources are repurposed; revoke unused tokens.

## Deployment lifecycle and recovery

[The Terraform patch lifecycle](../k8s-proxmox/terraform/provisioning.tf) uses a per-container `terraform_data` resource with a container ID dependency, same-ID replacement trigger and patch-script checksum. The [LXC reconciliation script](../k8s-proxmox/scripts/patch_lxc.py) preserves unrelated directives and snapshots, leaving an already-correct, running container untouched.

Terraform ignores subsequent changes to `started`; the patch routine owns startup. A config change stops and starts the container, so allow for downtime and avoid concurrent config changes or snapshots.

Use the following options from `k8s-proxmox/`:

| Command | Purpose |
| --- | --- |
| `./deploy.sh --from-step 1` | Initialize Terraform, reconcile access, provision and complete deployment |
| `./deploy.sh --from-step 2` | Reconcile/start existing containers, wait for SSH and continue |
| `./deploy.sh --from-step 3` or `./deploy.sh --ansible` | Regenerate inventory from Terraform outputs and run Ansible |
| `./deploy.sh --from-step 4` | Run Ansible with the existing generated inventory |
| `./deploy.sh --destroy` | Review the Terraform destruction plan; clean inventory and known SSH entries when available |

Terraform initialization does not request provider upgrades automatically. Keep and review the provider lock file. Do not bypass the deployment script's permission check or the state migration guard.

### Scaling and upgrades

- Increase `worker_count` to provision more workers. Before scaling down, drain and decommission the Kubernetes node deliberately; Terraform does not remove Kubernetes Node objects automatically.
- New deployments target Kubernetes 1.37 and Calico 3.33.1. The playbook validates the Kubernetes package minor, holds the packages and selects control-plane images using the installed kubeadm patch version.
- The deployment script is not an upgrade workflow for an initialized cluster. Follow the supported kubeadm and Calico upgrade procedures; the common role rejects an implicit minor upgrade.

## Migrate existing Terraform state

**Existing clusters from the previous master/worker layout only.** Without migration, the changed Terraform addresses could cause container replacement. The deployment script detects legacy addresses in the default local state; direct Terraform execution does not have that safeguard.

1. Stop other Terraform operations. Preserve your existing `terraform.tfvars` and lock file. Remove obsolete `k8s_version`, `pod_network_cidr` and `calico_version` assignments from tfvars; configure Kubernetes settings in Ansible instead.
2. From `k8s-proxmox/`, back up state securely and initialize without upgrading:

```bash
cd terraform
umask 077
terraform state pull > "$HOME/k8s-state-before-refactor.json"
terraform init
terraform state list
```

3. Move each existing container to the shared address, preserving its key. Example for one control plane and two workers:

```bash
terraform state mv 'proxmox_virtual_environment_container.master["k8s-master-0"]' 'proxmox_virtual_environment_container.node["k8s-master-0"]'
terraform state mv 'proxmox_virtual_environment_container.worker["k8s-worker-0"]' 'proxmox_virtual_environment_container.node["k8s-worker-0"]'
terraform state mv 'proxmox_virtual_environment_container.worker["k8s-worker-1"]' 'proxmox_virtual_environment_container.node["k8s-worker-1"]'
```

Repeat for every additional worker in state. Do not move the old `null_resource` instances to `terraform_data`: those resource types differ. Removal of the old null resources is state-only (there is no destroy provisioner); the plan should add new patch resources.

4. Run `terraform plan` and check that no existing container will be destroyed or replaced by the refactor. Investigate unexpected provider or networking changes before approving. Return to `k8s-proxmox/` and run `./deploy.sh`.

If an old deployment has multiple independent masters, stop and migrate that topology separately. Existing-cluster state migration has not been exercised in the verified fresh deployment.

## Troubleshooting

| Symptom | Action |
| --- | --- |
| HTTP 403 on container creation | Run `./deploy.sh --check-access`; inspect `pveum user token permissions <user@realm> <token-name>`. Never share token secrets or state. Some API operations also have root-user-only restrictions. |
| Container patch, start or SSH failure | Inspect `pct status <id>`, the LXC config and guest IP/key. Resume with `--from-step 2` after fixing the issue. |
| Changed SSH host key | If the container was intentionally recreated, verify the new key through its console before removing the stale entry with `ssh-keygen -f ansible/inventory/known_hosts -R <ip>` from `k8s-proxmox/`. |
| APT signature failure from the retired 1.31 repository | Update to the supported project configuration and resume with `./deploy.sh --ansible`. The common role removes the obsolete project-managed source before refreshing APT; do not bypass signature verification. |
| Partial kubeadm initialization or join | Inspect the relevant failure logs and node state before rerunning. Do not reset a working node automatically. |
| Node not Ready or failed rollout | Inspect node conditions, pods, events and component logs. Fix the cause rather than suppressing health checks. |

## Validation

### Live cluster

On the Proxmox host, enter the control-plane container (default VM ID: 200, or use your configured ID):

```bash
pct enter 200
kubectl get nodes -o wide
kubectl get pods -A
```

A successful deployment waits for all expected nodes to be Ready and for CoreDNS, kube-proxy and Calico DaemonSet rollouts to complete. All listed system pods were Running in the verified deployment. To additionally test workload scheduling and DNS:

```bash
kubectl run dns-test --image=busybox:1.36 --restart=Never --rm -it -- nslookup kubernetes.default.svc.cluster.local
```

Exit the container console with `exit`. Application-level cross-node traffic, repeated deployment idempotency and existing-cluster migration are additional validation tasks, not claims from the initial successful deployment.

### Local checks

Run from `k8s-proxmox/` after installing the project's venv and Ansible collections:

```bash
bash -n deploy.sh
python3 -m unittest discover -s tests -v
terraform -chdir=terraform fmt -check
terraform -chdir=terraform init -backend=false
terraform -chdir=terraform validate

cd ansible
../.venv/bin/ansible-playbook --syntax-check -i ../tests/hosts.ini site.yml
ANSIBLE_ROLES_PATH="$PWD/roles" ../.venv/bin/ansible-playbook -i localhost, ../tests/test_kubernetes_repository.yml
```

The [CI workflow](../.github/workflows/validate.yml) also evaluates the Terraform ACL configuration using example values and checks the selected Kubernetes APT repository signature without installing Kubernetes packages or contacting the live Proxmox host.

## References

- [Proxmox users and API tokens](https://github.com/proxmox/pve-docs/blob/master/pveum.adoc)
- [Terraform terraform_data lifecycle](https://developer.hashicorp.com/terraform/language/resources/terraform-data)
- [Kubernetes kubeadm installation](https://kubernetes.io/docs/setup/production-environment/tools/kubeadm/install-kubeadm/)
- [Calico compatibility](https://docs.tigera.io/calico/latest/getting-started/kubernetes/requirements)
