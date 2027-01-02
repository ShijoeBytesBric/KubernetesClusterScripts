import contextlib
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bootstrap_access as bootstrap


CONFIG = {
    "token_id": "root@pam!terraform",
    "node": "custom-node",
    "template_storage": "templates",
    "disk_storage": "guest-disk",
    "bridge": "vmbr7",
    "vm_ids": [302, 401, 402],
}


class FakeAccess:
    """In-memory CLI adapter exercising the actual reconciliation logic."""

    token_id = CONFIG["token_id"]

    def __init__(self, grants):
        self.grants = grants
        self.effective = {grant.path: set() for grant in grants}
        self.owner = {grant.path: set(grant.required) for grant in grants}
        self.role_map = {grant.role: set(grant.required) for grant in grants
                         if grant.role != bootstrap.PRIVILEGED_ROLE}
        self.details = {"privsep": 1, "expire": 0}
        self.acls = []
        self.created_roles = []
        self.applied = []

    def token_details(self):
        return self.details

    def permissions(self, path, *, owner=False):
        return (self.owner if owner else self.effective)[path]

    def roles(self):
        return self.role_map

    def token_acls(self):
        return self.acls

    def create_privileged_role(self):
        self.created_roles.append(bootstrap.PRIVILEGED_ROLE)
        self.role_map[bootstrap.PRIVILEGED_ROLE] = {"Sys.Modify"}

    def grant(self, grant):
        self.applied.append(grant)
        self.effective[grant.path].update(self.role_map[grant.role])


class ConfigTest(unittest.TestCase):
    def test_reads_only_nonsecret_terraform_access_local(self):
        with patch.object(bootstrap, "run", return_value=json.dumps(json.dumps(CONFIG))) as run:
            self.assertEqual(bootstrap.load_config(Path("/config/terraform")), CONFIG)
            run.assert_called_once_with(
                "terraform", "-chdir=/config/terraform", "console", "-no-color",
                input_text="jsonencode(local.proxmox_access)\n",
            )

    def test_grants_match_only_configured_resources(self):
        grants = bootstrap.required_grants(CONFIG)
        self.assertEqual({g.path for g in grants}, {
            "/", "/vms/302", "/vms/401", "/vms/402",
            "/storage/templates", "/storage/guest-disk",
            "/nodes/custom-node", "/sdn/zones/localnetwork/vmbr7",
        })
        self.assertEqual(grants[0].required, {"Sys.Modify"})
        self.assertTrue(all(g.role != "Administrator" for g in grants))

    def test_deduplicates_storage(self):
        config = dict(CONFIG, disk_storage=CONFIG["template_storage"])
        grants = bootstrap.required_grants(config)
        self.assertEqual(sum(g.path.startswith("/storage/") for g in grants), 1)

    def test_rejects_invalid_paths_and_duplicate_vm_ids(self):
        for config in (
            dict(CONFIG, bridge="../vmbr0"),
            dict(CONFIG, token_id="root@pam"),
            dict(CONFIG, vm_ids=[302, 302]),
            dict(CONFIG, vm_ids=[True]),
            dict(CONFIG, vm_ids=[99]),
        ):
            with self.subTest(config=config), self.assertRaises(ValueError):
                bootstrap.validate_config(config)


class ReconciliationTest(unittest.TestCase):
    def setUp(self):
        self.grants = bootstrap.required_grants(CONFIG)
        self.access = FakeAccess(self.grants)

    def reconcile(self, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()):
            bootstrap.reconcile(self.access, self.grants, **kwargs)

    def test_dry_run_never_writes(self):
        approve = Mock(return_value=True)
        self.reconcile(confirm=approve)
        approve.assert_not_called()
        self.assertEqual(self.access.created_roles, [])
        self.assertEqual(self.access.applied, [])

    def test_declined_approval_never_writes(self):
        with self.assertRaisesRegex(ValueError, "not approved"):
            self.reconcile(apply=True, confirm=lambda: False)
        self.assertEqual(self.access.applied, [])
        self.assertEqual(self.access.created_roles, [])

    def test_approved_grants_are_idempotent(self):
        self.reconcile(apply=True, confirm=lambda: True)
        self.assertEqual(self.access.applied, self.grants)
        self.assertEqual(self.access.created_roles, [bootstrap.PRIVILEGED_ROLE])
        approve = Mock(return_value=True)
        self.reconcile(apply=True, confirm=approve)
        approve.assert_not_called()
        self.assertEqual(self.access.applied, self.grants)

    def test_only_missing_permissions_are_granted(self):
        self.access.effective["/"] = {"Sys.Modify"}
        self.reconcile(apply=True, confirm=lambda: True)
        self.assertNotIn(self.grants[0], self.access.applied)
        self.assertEqual(self.access.created_roles, [])

    def test_existing_conflicting_custom_role_is_not_modified(self):
        self.access.role_map[bootstrap.PRIVILEGED_ROLE] = {"Sys.Modify", "Permissions.Modify"}
        with self.assertRaisesRegex(ValueError, "must contain only Sys.Modify"):
            self.reconcile(apply=True, confirm=lambda: True)
        self.assertEqual(self.access.applied, [])

    def test_missing_owner_permissions_stop_before_writes(self):
        self.access.owner["/vms/302"].remove("VM.Allocate")
        with self.assertRaisesRegex(ValueError, "Token owner lacks"):
            self.reconcile(apply=True, confirm=lambda: True)
        self.assertEqual(self.access.applied, [])

    def test_ineffective_existing_acl_is_not_overwritten(self):
        self.access.acls = [{"path": "/vms/302", "roleid": "PVEVMAdmin", "propagate": 1}]
        with self.assertRaisesRegex(ValueError, "ineffective"):
            self.reconcile(apply=True, confirm=lambda: True)
        self.assertEqual(self.access.applied, [])

    def test_explicit_noaccess_is_not_overridden(self):
        self.access.acls = [{"path": "/vms", "roleid": "NoAccess", "propagate": 1}]
        with self.assertRaisesRegex(ValueError, "Explicit NoAccess"):
            self.reconcile(apply=True, confirm=lambda: True)
        self.assertEqual(self.access.applied, [])

    def test_separation_disabled_is_not_changed(self):
        self.access.details["privsep"] = 0
        with self.assertRaisesRegex(ValueError, "privilege separation is disabled"):
            self.reconcile(apply=True, confirm=lambda: True)
        self.assertEqual(self.access.applied, [])

    def test_post_apply_verification_stops_deployment_on_failure(self):
        self.access.grant = Mock()
        with self.assertRaisesRegex(ValueError, "ACL verification failed"):
            self.reconcile(apply=True, confirm=lambda: True)


class CliTest(unittest.TestCase):
    def test_nonpropagating_permission_is_effective(self):
        access = bootstrap.ProxmoxAccess(CONFIG["token_id"])
        with patch.object(access, "query", return_value={"/": {"Sys.Modify": 0}}) as query:
            self.assertEqual(access.permissions("/"), {"Sys.Modify"})
            query.assert_called_once_with(
                "user", "token", "permissions", "root@pam", "terraform", "--path", "/"
            )

    def test_grant_never_enables_propagation(self):
        access = bootstrap.ProxmoxAccess(CONFIG["token_id"])
        with patch.object(bootstrap, "run") as run:
            access.grant(bootstrap.required_grants(CONFIG)[0])
            run.assert_called_once_with(
                "pveum", "acl", "modify", "/", "--tokens", CONFIG["token_id"],
                "--roles", bootstrap.PRIVILEGED_ROLE, "--propagate", "0",
            )


if __name__ == "__main__":
    unittest.main()
