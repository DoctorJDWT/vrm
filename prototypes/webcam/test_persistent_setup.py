import unittest
from unittest.mock import Mock, patch

import persistent_setup as setup


class PersistentSetupTests(unittest.TestCase):
    def setUp(self):
        self.session = self.enterContext(patch.object(setup, "s"))
        self.session.PERSISTENT_SIDE_SLOTS = ("0000", "0001", "0003", "0004", "0005")
        self.session.physical_output.return_value = "physical"
        self.session.recovery.monitor_id.return_value = "physical-id"
        self.session.persistent_groups.side_effect = lambda groups: sorted(set(groups) - {"base"})
        self.before = {"base": ["old-base-name"]}
        self.partial = {"base": ["new-base-name"], "side": ["new-side-name"]}
        self.physical = {"physical": {}}
        self.partial_active = {**self.physical, "new-base-name": {}, "new-side-name": {}}
        self.real_helper = setup.run_helper
        self.helper = self.enterContext(patch.object(setup, "run_helper"))
        self.wait = self.enterContext(patch.object(setup, "wait_for_adapters"))

    def test_partial_enumeration_is_cleaned_on_error(self):
        for failure in (self.helper, self.wait):
            with self.subTest(failure=failure):
                self.session.reset_mock()
                self.session.virtual_groups.side_effect = [self.before, self.partial]
                self.session.displays.side_effect = [self.physical, self.partial_active, self.physical]
                failure.side_effect = RuntimeError("provisioning failed")
                with self.assertRaisesRegex(RuntimeError, "provisioning failed"):
                    setup.configure("install")
                self.assertEqual({call.args[0] for call in self.session.detach.call_args_list},
                                 {"new-base-name", "new-side-name"})
                self.session.stage.assert_called_once_with(
                    "physical", self.session.api.EnumDisplaySettings.return_value, True)
                self.session.commit.assert_called_once()
                failure.side_effect = None

    def test_display_name_reused_by_unrelated_monitor_is_never_detached(self):
        self.session.virtual_groups.return_value = self.partial
        self.session.displays.return_value = {**self.partial_active, "old-base-name": {}}
        with self.assertRaisesRegex(RuntimeError, "Another display"):
            setup.restore_physical("physical", "physical-id", Mock(), "base")
        self.session.stage.assert_not_called()
        self.session.detach.assert_not_called()

    def test_remove_checks_for_registered_nodes_without_outputs(self):
        self.session.virtual_groups.return_value = self.before
        self.session.displays.return_value = self.physical
        setup.configure("remove")
        self.helper.assert_called_once_with("remove")
        self.wait.assert_called_once_with(0, "base")

    def test_gdi_fast_path_requires_healthy_native_devices(self):
        groups = {**self.before, **{slot: [slot] for slot in self.session.PERSISTENT_SIDE_SLOTS}}
        self.session.virtual_groups.return_value = groups
        self.session.displays.return_value = self.physical
        with patch.object(setup.subprocess, "run") as verify:
            verify.return_value.returncode = 0
            setup.configure("install")
            verify.assert_called_once_with([setup.helper_path(), "verify-sides"])
            self.helper.assert_not_called()
            verify.side_effect = [Mock(returncode=21), Mock(returncode=0)]
            setup.configure("install")
            self.helper.assert_called_once_with("install")
            self.wait.assert_called_once_with(5, "base")

    def test_reboot_required_closes_handle_and_explains_retry(self):
        process = Mock()
        with patch.object(setup.shell, "ShellExecuteEx", return_value={"hProcess": process}), \
             patch.object(setup.win32event, "WaitForSingleObject"), \
             patch.object(setup.win32process, "GetExitCodeProcess", return_value=3010):
            with self.assertRaisesRegex(RuntimeError, "Restart the PC"):
                self.real_helper("install")
        process.Close.assert_called_once()

    def test_post_install_native_failure_restores_physical_display(self):
        self.session.virtual_groups.side_effect = [self.before, self.partial]
        self.session.displays.side_effect = [self.physical, self.partial_active, self.physical]
        with patch.object(setup.subprocess, "run", return_value=Mock(returncode=21)):
            with self.assertRaisesRegex(RuntimeError, "health verification failed"):
                setup.configure("install")
        self.session.commit.assert_called_once()
