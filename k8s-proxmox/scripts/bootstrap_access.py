#!/usr/bin/env python3
"""Inspect and reconcile scoped Proxmox ACLs before Terraform provisions LXC."""

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

PRIVILEGED_ROLE = "TerraformPrivilegedLXC"
PATH_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
TOKEN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@-]*@[A-Za-z0-9][A-Za-z0-9_.-]*![A-Za-z][A-Za-z0-9_.-]*")


@dataclass(frozen=True)
class Grant:
    path: str
    role: str
    required: frozenset[str]


def run(*args, input_text=None):
    """Use argv, not shell interpolation, and fail on a nonzero exit status."""
    result = subprocess.run(
        args, input=input_text, text=True, capture_output=True, check=True
    )
    return result.stdout.strip()


def load_config(terraform_dir):
    # Terraform evaluates the same variables and node map used by apply.
    # jsonencode emits a quoted JSON string in the console; decode both layers.
    result = run(
        "terraform", f"-chdir={terraform_dir}", "console", "-no-color",
        input_text="jsonencode(local.proxmox_access)\n",
    )
    config = json.loads(json.loads(result))
    return validate_config(config)


def validate_config(config):
    if not isinstance(config, dict):
        raise ValueError("Expected a Terraform access configuration object")
    if not isinstance(config.get("token_id"), str) or not TOKEN_ID.fullmatch(config["token_id"]):
        raise ValueError("proxmox_api_token_id must have the form user@realm!token")
    for key in ("node", "template_storage", "disk_storage", "bridge"):
        value = config.get(key)
        if not isinstance(value, str) or not PATH_COMPONENT.fullmatch(value):
            raise ValueError(f"Invalid Proxmox {key}: use an actual storage, node, or bridge name")
    ids = config.get("vm_ids")
    if (
        not isinstance(ids, list) or not ids
        or any(type(vm_id) is not int or not 100 <= vm_id <= 999999999 for vm_id in ids)
        or len(ids) != len(set(ids))
    ):
        raise ValueError("VM IDs must be unique integers between 100 and 999999999")
    return config


def required_grants(config):
    """Keep VM, storage and bridge access on the configured paths only."""
    grants = [Grant("/", PRIVILEGED_ROLE, frozenset({"Sys.Modify"}))]
    for vm_id in sorted(config["vm_ids"]):
        grants.append(Grant(
            f"/vms/{vm_id}", "PVEVMAdmin",
            frozenset({
                "VM.Allocate", "VM.Audit", "VM.Config.CPU", "VM.Config.Memory",
                "VM.Config.Disk", "VM.Config.Network", "VM.Config.Options", "VM.PowerMgmt",
            }),
        ))
    for storage in sorted({config["template_storage"], config["disk_storage"]}):
        grants.append(Grant(
            f"/storage/{storage}", "PVEDatastoreUser",
            frozenset({"Datastore.Audit", "Datastore.AllocateSpace"}),
        ))
    grants.extend([
        Grant(f"/nodes/{config['node']}", "PVEAuditor", frozenset({"Sys.Audit"})),
        # The project uses an ordinary Proxmox Linux bridge, with no VLAN tag.
        Grant(f"/sdn/zones/localnetwork/{config['bridge']}", "PVESDNUser", frozenset({"SDN.Use"})),
    ])
    return grants


class ProxmoxAccess:
    """Small adapter around the local pveum administrative CLI."""

    def __init__(self, token_id):
        self.token_id = token_id
        self.user, self.token = token_id.split("!", 1)

    @staticmethod
    def query(*args):
        return json.loads(run("pveum", *args, "--output-format", "json"))

    def token_details(self):
        tokens = self.query("user", "token", "list", self.user)
        for token in tokens:
            if token["tokenid"] == self.token:
                return token
        raise ValueError(f"API token {self.token_id} does not exist; create it before deployment")

    def permissions(self, path, *, owner=False):
        if owner:
            result = self.query("user", "permissions", self.user, "--path", path)
        else:
            result = self.query("user", "token", "permissions", self.user, self.token, "--path", path)
        # Values are inheritance flags, not allow/deny flags. A present key
        # with value 0 is an effective privilege on this exact ACL path.
        if not isinstance(result, dict) or not isinstance(result.get(path, {}), dict):
            raise ValueError(f"Unexpected pveum permissions response for {path}")
        return set(result.get(path, {}))

    def roles(self):
        return {
            role["roleid"]: set(filter(None, role["privs"].replace(",", " ").split()))
            for role in self.query("role", "list")
        }

    def token_acls(self):
        return [
            entry for entry in self.query("acl", "list")
            if entry["type"] == "token" and entry["ugid"] == self.token_id
        ]

    def create_privileged_role(self):
        run("pveum", "role", "add", PRIVILEGED_ROLE, "--privs", "Sys.Modify")

    def grant(self, grant):
        # No propagation: no privilege is inherited by any unrelated path.
        run(
            "pveum", "acl", "modify", grant.path, "--tokens", self.token_id,
            "--roles", grant.role, "--propagate", "0",
        )


def missing_grants(access, grants):
    missing = []
    for grant in grants:
        privileges = grant.required - access.permissions(grant.path)
        if privileges:
            missing.append((grant, privileges))
    return missing


def validate_existing_acls(acls, missing):
    """Never overwrite an ineffective existing grant or bypass an explicit denial."""
    for grant, _ in missing:
        for acl in acls:
            path = acl["path"]
            inherited = (
                str(acl["propagate"]).lower() in ("1", "true")
                and grant.path.startswith(path.rstrip("/") + "/")
            )
            if acl["roleid"] == "NoAccess" and (path == grant.path or inherited):
                raise ValueError(f"Explicit NoAccess ACL at {path}; review it manually")
            if path == grant.path and acl["roleid"] == grant.role:
                raise ValueError(f"Existing {grant.role} ACL at {path} is ineffective; review it manually")


def reconcile(access, grants, *, apply=False, confirm=None):
    details = access.token_details()
    expire = int(details.get("expire", 0))
    if expire and expire <= time.time():
        raise ValueError("The configured Proxmox API token has expired")
    separated = str(details.get("privsep", 1)).lower() in ("1", "true")

    missing = missing_grants(access, grants)
    if not separated:
        print("WARNING: API token inherits the owning user's privileges. Privilege separation is recommended.")
    if not missing:
        print(f"API token {access.token_id} already has the required permissions; no ACL changes.")
        return
    if not separated:
        raise ValueError("Token lacks privileges and privilege separation is disabled; configure its owner manually")

    # A separated token cannot exceed its owning user's permissions. Do not
    # silently grant privileges to the owning user or alter privilege separation.
    for grant, privileges in missing:
        if not privileges <= access.permissions(grant.path, owner=True):
            raise ValueError(
                f"Token owner lacks {', '.join(sorted(privileges))} on {grant.path}; "
                "review the owner's ACLs separately"
            )

    validate_existing_acls(access.token_acls(), missing)
    roles = access.roles()
    create_role = any(grant.role == PRIVILEGED_ROLE for grant, _ in missing) and PRIVILEGED_ROLE not in roles
    for grant, privileges in missing:
        if grant.role == PRIVILEGED_ROLE:
            if not create_role and roles.get(PRIVILEGED_ROLE) != {"Sys.Modify"}:
                raise ValueError(f"Existing role {PRIVILEGED_ROLE} must contain only Sys.Modify; review it manually")
        elif not privileges <= roles.get(grant.role, set()):
            raise ValueError(f"Role {grant.role} does not provide the missing privileges on {grant.path}")

    print(f"Proposed ACL changes for {access.token_id} (no inheritance):")
    if create_role:
        print(f"  Create role {PRIVILEGED_ROLE}: Sys.Modify")
    for grant, privileges in missing:
        print(f"  {grant.path}: {grant.role} (missing: {', '.join(sorted(privileges))})")
    print("Role privileges (each role is limited to the corresponding paths above):")
    for role in sorted({grant.role for grant, _ in missing}):
        privileges = {"Sys.Modify"} if role == PRIVILEGED_ROLE else roles[role]
        print(f"  {role}: {', '.join(sorted(privileges))}")
    if any(grant.path == "/" for grant, _ in missing):
        print("WARNING: Sys.Modify at / is a powerful datacenter permission required for privileged LXC creation.")
    if not apply:
        print("Preview only; no ACLs were modified.")
        return
    if confirm is None or not confirm():
        raise ValueError("ACL changes were not approved; deployment stopped before Terraform apply")

    if create_role:
        access.create_privileged_role()
    for grant, _ in missing:
        access.grant(grant)

    remaining = missing_grants(access, grants)
    if remaining:
        description = "; ".join(
            f"{grant.path}: {', '.join(sorted(privileges))}" for grant, privileges in remaining
        )
        raise ValueError(f"ACL verification failed after applying changes: {description}")
    print("Proxmox API token permissions verified.")


def interactive_confirmation():
    # Never silently approve privilege changes when stdin is redirected.
    if not sys.stdin.isatty():
        raise ValueError("An interactive terminal is required to approve missing Proxmox permissions")
    return input("Type yes to grant the shown ACLs and continue: ").strip() == "yes"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--terraform-dir", required=True, type=Path)
    parser.add_argument("--apply", action="store_true", help="Prompt before adding missing ACLs; default is preview")
    args = parser.parse_args()
    try:
        if os.geteuid() != 0:
            raise ValueError("Run the ACL preflight as root on the owning Proxmox host")
        config = load_config(args.terraform_dir.resolve())
        local_node = Path("/etc/pve/local")
        if not local_node.is_symlink() or local_node.resolve().name != config["node"]:
            raise ValueError("Configured proxmox_node does not match the local Proxmox node")
        reconcile(
            ProxmoxAccess(config["token_id"]), required_grants(config),
            apply=args.apply, confirm=interactive_confirmation,
        )
    except (ValueError, KeyError, TypeError, FileNotFoundError, EOFError) as exc:
        raise SystemExit(f"Proxmox access preflight failed: {exc}") from exc
    except subprocess.CalledProcessError as exc:
        # Only fixed CLI commands and non-secret IDs are passed in argv.
        raise SystemExit(f"Proxmox access preflight failed: {exc.stderr.strip() or exc}") from exc


if __name__ == "__main__":
    main()
