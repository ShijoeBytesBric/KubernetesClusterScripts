#!/usr/bin/env bash
# Kubernetes on Proxmox LXC. Run on the Proxmox node owning the containers.
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
TERRAFORM_DIR="$ROOT/terraform"
ANSIBLE_DIR="$ROOT/ansible"
SCRIPTS_DIR="$ROOT/scripts"
SSH_KEY="${SSH_KEY:-$HOME/.ssh/k8s_proxmox}"
VENV="${ANSIBLE_VENV:-$ROOT/.venv}"
INVENTORY="$ANSIBLE_DIR/inventory/hosts.ini"
KNOWN_HOSTS="$ANSIBLE_DIR/inventory/known_hosts"

banner() {
    printf '\n== %s ==\n' "$1"
}

die() {
    echo "ERROR: $*" >&2
    exit 1
}

require_command() {
    command -v "$1" >/dev/null || die "Required command not found: $1"
}

tf() {
    terraform -chdir="$TERRAFORM_DIR" "$@"
}

get_nodes() {
    tf output -json | python3 "$SCRIPTS_DIR/inventory.py" nodes
}

prepare_ssh() {
    [[ -r "$SSH_KEY" ]] || die "SSH private key not found: $SSH_KEY"
    mkdir -p "$(dirname "$KNOWN_HOSTS")"
    touch "$KNOWN_HOSTS"
    chmod 600 "$KNOWN_HOSTS"
}

wait_for_ssh() {
    local ip=$1 deadline=$((SECONDS + 180))
    printf 'Waiting for SSH on %s' "$ip"
    until ssh -i "$SSH_KEY" \
        -o "UserKnownHostsFile=$KNOWN_HOSTS" \
        -o StrictHostKeyChecking=accept-new \
        -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=3 \
        "root@$ip" true 2>/dev/null; do
        if (( SECONDS >= deadline )); then
            printf '\n'
            die "SSH timeout for $ip. Check container state, key, and inventory/known_hosts."
        fi
        printf '.'
        sleep 5
    done
    printf ' ready\n'
}

step_terraform() {
    banner "1. Provision containers and reconcile LXC configuration"
    tf init
    if [[ -f "$TERRAFORM_DIR/terraform.tfstate" ]]; then
        local addresses
        addresses="$(tf state list)"
        if grep -Eq '^proxmox_virtual_environment_container\.(master|worker)\[' <<< "$addresses"; then
            die "Legacy container addresses detected. Follow the README state migration steps first."
        fi
    fi
    banner "Check Proxmox API token permissions"
    python3 "$SCRIPTS_DIR/bootstrap_access.py" --terraform-dir "$TERRAFORM_DIR" --apply
    # Review the plan before approving; do not automatically upgrade providers.
    tf apply
}

step_wait() {
    banner "2. Reconcile/start containers and wait for SSH"
    local nodes name ip vm_id
    nodes="$(get_nodes)"
    [[ -n "$nodes" ]] || die "No nodes in Terraform outputs"

    # Recover stopped containers or a changed config using the same routine
    # as Terraform. A correctly configured running container is untouched.
    while read -r name ip vm_id; do
        echo "$name (CT $vm_id)"
        python3 "$SCRIPTS_DIR/patch_lxc.py" "$vm_id"
        wait_for_ssh "$ip"
    done <<< "$nodes"
}

step_inventory() {
    banner "3. Generate Ansible inventory"
    tf output -json | python3 "$SCRIPTS_DIR/inventory.py" inventory --output "$INVENTORY"
}

step_ansible() {
    banner "4. Configure and verify Kubernetes"
    [[ -s "$INVENTORY" ]] || die "Inventory missing; run --from-step 3 first"
    (
        cd "$ANSIBLE_DIR"
        "$VENV/bin/ansible-playbook" --private-key "$SSH_KEY" site.yml
    )
}

step_destroy() {
    banner "Destroy cluster"
    local nodes name ip vm_id
    # An interrupted deployment may not have outputs; destruction still needs
    # explicit Terraform approval in that case.
    if ! nodes="$(get_nodes 2>/dev/null)"; then
        nodes=""
        echo "No complete inventory available; SSH key cleanup will be skipped."
    fi
    tf destroy
    if [[ -n "$nodes" && -f "$KNOWN_HOSTS" ]]; then
        while read -r name ip vm_id; do
            ssh-keygen -f "$KNOWN_HOSTS" -R "$ip" >/dev/null
        done <<< "$nodes"
    fi
    rm -f -- "$INVENTORY"
}

usage() {
    echo "Usage: $0 [--destroy | --ansible | --from-step {1|2|3|4} | --check-access | --help]"
}

main() {
    local start=1
    case "${1:-}" in
        "") [[ $# -eq 0 ]] || die "Unexpected arguments" ;;
        --help|-h) usage; return ;;
        --check-access)
            [[ $# -eq 1 ]] || die "Unexpected arguments"
            require_command terraform
            require_command python3
            require_command pveum
            [[ "$(id -u)" == 0 ]] || die "Access checks require root on the owning Proxmox node"
            tf init
            python3 "$SCRIPTS_DIR/bootstrap_access.py" --terraform-dir "$TERRAFORM_DIR"
            return
            ;;
        --destroy)
            [[ $# -eq 1 ]] || die "Unexpected arguments"
            require_command terraform
            require_command python3
            require_command ssh-keygen
            step_destroy
            return
            ;;
        --ansible)
            [[ $# -eq 1 ]] || die "Unexpected arguments"
            start=3
            ;;
        --from-step)
            [[ $# -eq 2 && "$2" =~ ^[1-4]$ ]] || { usage; exit 1; }
            start=$2
            ;;
        *) usage; exit 1 ;;
    esac

    require_command terraform
    require_command python3
    require_command ssh
    [[ -x "$VENV/bin/ansible-playbook" ]] || die "Install Ansible into $VENV first"
    prepare_ssh
    if (( start <= 2 )); then
        require_command pct
        [[ "$(id -u)" == 0 ]] || die "Steps 1 and 2 require root on the owning Proxmox node"
    fi

    if (( start <= 1 )); then
        require_command pveum
        step_terraform
    fi
    if (( start <= 2 )); then step_wait; fi
    if (( start <= 3 )); then step_inventory; fi
    step_ansible
    banner "Deployment complete"
}

main "$@"
