#!/usr/bin/env python3
"""Read Terraform's existing JSON output contract and render Ansible inventory."""

import argparse
import ipaddress
import json
from pathlib import Path
import sys


def read_nodes(data):
    nodes = {}
    for group, output in (("masters", "master_nodes"), ("workers", "worker_nodes")):
        nodes[group] = []
        for name, node in sorted(data[output]["value"].items()):
            if node["hostname"] != name or not name.replace("-", "").isalnum():
                raise ValueError(f"Invalid node hostname: {name}")
            ip = str(ipaddress.IPv4Address(node["ip"]))
            vm_id = int(node["vm_id"])
            if vm_id < 100:
                raise ValueError(f"Invalid VM ID: {vm_id}")
            nodes[group].append((name, ip, vm_id))
    if len(nodes["masters"]) != 1 or not nodes["workers"]:
        raise ValueError("Expected one master and at least one worker")
    return nodes


def render_inventory(nodes):
    lines = ["# Generated from Terraform outputs; do not edit.", ""]
    for group, entries in nodes.items():
        lines.append(f"[{group}]")
        for name, ip, _ in entries:
            lines.append(f"{name} ansible_host={ip} ansible_user=root")
        lines.append("")
    lines.extend(["[k8s_cluster:children]", "masters", "workers", ""])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("inventory", "nodes"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        nodes = read_nodes(json.load(sys.stdin))
        if args.mode == "nodes":
            for entries in nodes.values():
                for name, ip, vm_id in entries:
                    print(name, ip, vm_id)
        else:
            if args.output is None:
                parser.error("inventory mode requires --output")
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(render_inventory(nodes))
            print(f"Inventory written to {args.output}")
    except (KeyError, TypeError, ValueError) as exc:
        raise SystemExit(f"Invalid Terraform outputs: {exc}") from exc


if __name__ == "__main__":
    main()
