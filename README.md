# Kubernetes Cluster Automation for Proxmox

Deploy a Kubernetes homelab on Proxmox using Terraform, Python and Ansible. A single deployment script provisions LXC containers, configures the nodes, initializes Kubernetes and verifies cluster health.

## Architecture

```mermaid
flowchart LR
    A["deploy.sh"] --> B["API access (Python)"]
    B --> C["Provision and patch (Terraform / Python)"]
    C --> D["SSH and inventory"]
    D --> E["Bootstrap and verify (Ansible)"]
```

- **Terraform:** shared master/worker resource, configurable node sizing and per-container lifecycle.
- **Python:** scoped API permission preflight, LXC configuration reconciliation and inventory generation.
- **Ansible:** containerd, kubeadm, Calico, worker registration and readiness checks.
- **GitHub Actions:** [validate](.github/workflows/validate.yml) the infrastructure, scripts, playbooks and signed Kubernetes APT repository.

Supports one Proxmox host, one control-plane node and one or more workers. It does not provide high availability.

## Prerequisites

- Root shell on the Proxmox host that owns the containers; local `pct` and `pveum` access.
- Terraform 1.4+, Python 3.11+ with venv support, and OpenSSH.
- An installed Ubuntu LXC template supported by Docker's APT repository, a Linux bridge and available storage. The host must provide `overlay` and `br_netfilter`; guests need access to package repositories and image registries.
- An API token with privilege separation enabled and an SSH key for unattended guest access.

> **Security:** Privileged LXC containers share the host kernel. This setup disables AppArmor confinement, retains capabilities and exposes host devices and kernel interfaces. Use it only in a trusted homelab, not for untrusted workloads. Set `proxmox_insecure = false` when using a trusted API certificate. See [security and permissions](docs/operations.md#security-and-permissions).

> **Existing deployments:** If you are upgrading from the separate master/worker Terraform resources, [migrate Terraform state](docs/operations.md#migrate-existing-terraform-state) before applying changes.

## Quick start

Run from the repository root on the Proxmox host.

### 1. Configure access and infrastructure

```bash
cd k8s-proxmox
test -e terraform/terraform.tfvars || cp terraform/terraform.tfvars.example terraform/terraform.tfvars

pveam list local
pvesm status
```

For a new deployment, create the following credentials once. Run only the creation commands for credentials you do not already have.

```bash
pveum user token add root@pam terraform --privsep 1
ssh-keygen -t ed25519 -f "$HOME/.ssh/k8s_proxmox"
cat "$HOME/.ssh/k8s_proxmox.pub"
```

Edit `terraform/terraform.tfvars` using your API endpoint, token ID/secret, actual template ID, storage, network and available VM IDs. Set a root password and paste the matching public key into `ssh_public_key`. Keep the token secret, private key and Terraform state out of Git. If the SSH key is encrypted, load it into an SSH agent for unattended connections.

### 2. Install Ansible dependencies

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
ansible-galaxy collection install -r ansible/requirements.yml
```

### 3. Deploy

```bash
./deploy.sh
```

Review and approve any missing scoped API permissions, then approve the Terraform plan separately. The script checks access, provisions and prepares containers, waits for SSH, generates inventory and configures Kubernetes. It stops if a required check fails.

## Operations

| Command | Purpose |
| --- | --- |
| `./deploy.sh --check-access` | Preview missing API permissions without modifying ACLs |
| `./deploy.sh` | Full deployment or reconciliation |
| `./deploy.sh --from-step 2` | Reconcile containers, wait for SSH, then continue |
| `./deploy.sh --ansible` | Regenerate inventory and resume Kubernetes configuration |
| `./deploy.sh --destroy` | Review and destroy managed containers |

Set infrastructure values in `terraform/terraform.tfvars` (see the [example](k8s-proxmox/terraform/terraform.tfvars.example)) and Kubernetes settings in [group_vars/all.yml](k8s-proxmox/ansible/group_vars/all.yml). For all resume options, custom SSH keys, upgrade limitations and recovery procedures, see the [operations guide](docs/operations.md).

## Verified deployment

| Component | Result |
| --- | --- |
| OS | Ubuntu 26.10 LXC |
| Kubernetes | v1.37.4 |
| Container runtime | containerd 2.4.3 |
| Networking | Calico 3.33.1 configured; rollout passed |
| Cluster | 1 control plane + 2 workers, all Ready |
| Health checks | CoreDNS, kube-proxy and Calico rollouts passed |
| Ansible | Zero failed or unreachable hosts |

The deployment completed on a live Proxmox host. Verification commands and local/CI checks are documented in the [operations guide](docs/operations.md#validation).
