import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import inventory
import patch_lxc


class PatchTest(unittest.TestCase):
    def test_preserves_unrelated_directives_and_snapshots(self):
        original = (
            "hostname: node\n"
            "lxc.apparmor.profile: old\n"
            "lxc.mount.entry: /dev/kmsg dev/kmsg none bind,create=file\n"
            "lxc.mount.entry: /other other none bind\n"
            "lxc.environment: CUSTOM=1\n"
            "[snapshot]\n"
            "lxc.apparmor.profile: old\n"
        )
        result = patch_lxc.patched_config(original)
        active, snapshot = result.split("[snapshot]")
        for line in patch_lxc.SETTINGS:
            self.assertEqual(active.splitlines().count(line), 1)
        self.assertIn("lxc.mount.entry: /other other none bind", active)
        self.assertIn("lxc.environment: CUSTOM=1", active)
        self.assertEqual(snapshot, "\nlxc.apparmor.profile: old\n")
        self.assertEqual(patch_lxc.patched_config(result), result)

    def test_running_and_already_configured_is_noop(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "200.conf"
            path.write_text(patch_lxc.patched_config("hostname: node\n"))
            with patch.object(patch_lxc, "pct", return_value="status: running") as pct:
                patch_lxc.reconcile(200, Path(directory))
                pct.assert_called_once_with("status", "200")

    def test_running_unconfigured_container_is_restarted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "200.conf"
            path.write_text("hostname: node\n")
            with patch.object(patch_lxc, "pct", side_effect=["status: running", "", ""]) as pct:
                patch_lxc.reconcile(200, Path(directory))
                self.assertEqual(pct.call_args_list, [
                    call("status", "200"), call("stop", "200"), call("start", "200")
                ])
            self.assertIn(patch_lxc.SETTINGS[0], path.read_text())

    def test_stopped_configured_container_starts(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "200.conf"
            path.write_text(patch_lxc.patched_config("hostname: node\n"))
            with patch.object(patch_lxc, "pct", side_effect=["status: stopped", ""]) as pct:
                patch_lxc.reconcile(200, Path(directory))
                self.assertEqual(pct.call_args_list, [call("status", "200"), call("start", "200")])

    def test_stop_failure_leaves_original_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "200.conf"
            original = "hostname: node\n"
            path.write_text(original)
            with patch.object(patch_lxc, "pct", side_effect=["status: running", RuntimeError("stop failed")]):
                with self.assertRaises(RuntimeError):
                    patch_lxc.reconcile(200, Path(directory))
            self.assertEqual(path.read_text(), original)


class InventoryTest(unittest.TestCase):
    def setUp(self):
        self.data = {
            "master_nodes": {"value": {"k8s-master-0": {
                "hostname": "k8s-master-0", "ip": "192.168.1.30", "vm_id": 200
            }}},
            "worker_nodes": {"value": {"k8s-worker-0": {
                "hostname": "k8s-worker-0", "ip": "192.168.1.40", "vm_id": 210
            }}},
        }

    def test_inventory_preserves_names_and_groups(self):
        result = inventory.render_inventory(inventory.read_nodes(self.data))
        self.assertIn("[masters]\nk8s-master-0 ansible_host=192.168.1.30 ansible_user=root", result)
        self.assertIn("[workers]\nk8s-worker-0 ansible_host=192.168.1.40 ansible_user=root", result)
        self.assertIn("[k8s_cluster:children]\nmasters\nworkers\n", result)

    def test_missing_workers_is_rejected(self):
        self.data["worker_nodes"]["value"] = {}
        with self.assertRaises(ValueError):
            inventory.read_nodes(self.data)

    def test_invalid_ip_is_rejected(self):
        self.data["master_nodes"]["value"]["k8s-master-0"]["ip"] = "not-an-ip"
        with self.assertRaises(ValueError):
            inventory.read_nodes(self.data)


if __name__ == "__main__":
    unittest.main()
