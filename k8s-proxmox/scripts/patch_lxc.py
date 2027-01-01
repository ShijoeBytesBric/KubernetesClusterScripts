#!/usr/bin/env python3
"""Reconcile the Kubernetes-specific LXC settings on the owning Proxmox host."""

import argparse
from pathlib import Path
import subprocess

# Privileged homelab workaround; not a production isolation policy.
SETTINGS = (
    "lxc.apparmor.profile: unconfined",
    "lxc.cap.drop:",
    "lxc.cgroup2.devices.allow: a",
    "lxc.mount.auto: proc:rw sys:rw cgroup:rw",
    "lxc.mount.entry: /dev/kmsg dev/kmsg none bind,create=file",
)
MANAGED_KEYS = {line.split(":", 1)[0] for line in SETTINGS[:-1]}


def is_managed(line):
    key, sep, value = line.partition(":")
    if not sep:
        return False
    return key.strip() in MANAGED_KEYS or (
        key.strip() == "lxc.mount.entry"
        and value.split()[:1] == ["/dev/kmsg"]
    )


def patched_config(original):
    """Preserve unrelated directives and snapshot/pending sections."""
    lines = original.splitlines(keepends=True)
    boundary = next(
        (index for index, line in enumerate(lines) if line.lstrip().startswith("[")),
        len(lines),
    )
    active = [line for line in lines[:boundary] if not is_managed(line)]
    prefix = "".join(active)
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    return prefix + "\n".join(SETTINGS) + "\n" + "".join(lines[boundary:])


def pct(*args):
    return subprocess.run(
        ["pct", *args], check=True, text=True, capture_output=True
    ).stdout.strip()


def reconcile(vm_id, config_dir=Path("/etc/pve/lxc")):
    config = config_dir / f"{vm_id}.conf"
    original = config.read_text()
    desired = patched_config(original)
    status = pct("status", str(vm_id))
    if status not in ("status: running", "status: stopped"):
        raise RuntimeError(f"Unexpected CT {vm_id} status: {status}")
    if original != desired:
        if status == "status: running":
            pct("stop", str(vm_id))
            status = "status: stopped"
        # pmxcfs is a special filesystem; update the existing config file.
        config.write_text(desired)
        print(f"CT {vm_id}: patched configuration")
    if status == "status: stopped":
        pct("start", str(vm_id))
        print(f"CT {vm_id}: started")
    else:
        print(f"CT {vm_id}: already configured and running")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vm_id", type=int)
    args = parser.parse_args()
    if args.vm_id < 100:
        parser.error("VM ID must be at least 100")
    try:
        reconcile(args.vm_id)
    except subprocess.CalledProcessError as exc:
        raise SystemExit(f"pct failed: {exc.stderr.strip() or exc}") from exc


if __name__ == "__main__":
    main()
