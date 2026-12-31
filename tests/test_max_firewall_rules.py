"""Операции с брандмауэром проверяются только на подменённом исполнителе."""

from __future__ import annotations

import ntpath
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import create_autospec, patch

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from windows_features import max_blocker as blocker


class MaxFirewallTests(unittest.TestCase):
    def setUp(self):
        for context in (
            patch.dict(os.environ, {"LOCALAPPDATA": r"D:\Имя & Фамилия\AppData\Local"}),
            patch.object(blocker, "get_system_exe", return_value=r"C:\Windows\System32\netsh.exe"),
            patch.object(blocker, "log"),
        ):
            context.start()
            self.addCleanup(context.stop)
        self.manager = blocker.MaxBlockerManager()

    def test_explicit_application_locations_both_directions_and_compatible_rule_names(self):
        rules = blocker.max_firewall_rules()
        apps = {ntpath.join(ntpath.expandvars(folder), name)
                for folder in blocker.MAX_PATHS for name in ("max.exe", "oneme.exe")}
        self.assertIn(r"D:\Имя & Фамилия\AppData\Local\oneme\oneme.exe", apps)
        self.assertEqual(len(rules), len(apps) * 2)
        for name, direction in (("Inbound", "in"), ("Outbound", "out")):
            group = [rule for rule in rules if f"dir={direction}" in rule]
            self.assertEqual({rule[7] for rule in group}, {f"program={path}" for path in apps})
            for rule in group:
                self.assertEqual(rule[0], r"C:\Windows\System32\netsh.exe")
                self.assertIn(f"name=Block MAX {name}", rule)
                self.assertNotIn("*", rule[7])
                self.assertEqual(rule[-2:], ("action=block", "enable=yes"))

    def test_no_partial_batch_if_a_path_cannot_be_resolved(self):
        with patch.object(blocker, "MAX_PATHS", [r"C:\local\max", r"%NET67_UNDEFINED_FOLDER%\max"]), \
             patch.object(blocker, "run_hidden") as execute:
            self.assertFalse(self.manager.block_max_in_firewall())
            execute.assert_not_called()

    def test_no_success_message_if_netsh_rejects_a_rule(self):
        ok = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        denied = subprocess.CompletedProcess([], 1, stdout="Отказано в доступе.\r\n", stderr="")
        count = len(blocker.max_firewall_rules())
        with patch.object(blocker, "run_hidden", side_effect=[denied] + [ok] * (count - 1)) as execute:
            self.assertFalse(self.manager.block_max_in_firewall())
            self.assertEqual(execute.call_count, count)
            for call in execute.call_args_list:
                self.assertFalse(call.kwargs.get("shell"))
                self.assertTrue(call.kwargs["capture_output"])
                self.assertGreater(call.kwargs["timeout"], 0)
            self.assertIn("Отказано в доступе", str(blocker.log.call_args_list))
            self.assertNotIn("добавлены", str(blocker.log.call_args_list))

    def test_each_direction_removed_by_the_same_name_used_for_add(self):
        with patch.object(blocker, "run_hidden", return_value=subprocess.CompletedProcess([], 0)) as run:
            self.assertTrue(self.manager.block_max_in_firewall())
            names = {call.args[0][5] for call in run.call_args_list}
            run.reset_mock()
            self.assertTrue(self.manager.unblock_max_in_firewall())
            self.assertEqual(run.call_count, 2)
            self.assertEqual({call.args[0][5] for call in run.call_args_list}, names)
            run.return_value = subprocess.CompletedProcess([], 1)
            self.assertFalse(self.manager.unblock_max_in_firewall())

    def test_partial_application_can_still_be_switched_off(self):
        from program_settings.commands import set_max_block_enabled

        with patch.object(blocker, "MaxBlockerManager", autospec=True) as manager:
            instance = manager.return_value
            instance.enable_blocking.return_value = (False, "Часть правил отклонена")
            instance.is_max_blocked.return_value = True
            partial = set_max_block_enabled(True)
            self.assertEqual(partial.level, "warning")
            self.assertIn("частично", partial.title)
            self.assertIsNone(partial.revert_checked)
            instance.is_max_blocked.return_value = False
            self.assertIs(set_max_block_enabled(True).revert_checked, False)

    def test_manager_propagates_firewall_failures_without_claiming_success(self):
        manager = create_autospec(blocker.MaxBlockerManager, instance=True)
        manager.kill_max_processes.return_value = 0
        manager.create_blocking_files.return_value = (1, 1)
        manager.remove_blocking_files.return_value = (1, 1)
        manager.block_max_in_firewall.return_value = False
        manager.unblock_max_in_firewall.return_value = False
        with patch.object(blocker, "ctypes") as windows:
            windows.windll.shell32.IsUserAnAdmin.return_value = True
            ok, message = blocker.MaxBlockerManager.enable_blocking(manager)
            self.assertFalse(ok)
            self.assertIn("Не все правила", message)
            manager.set_max_blocked.assert_called_once_with(True)
            ok, message = blocker.MaxBlockerManager.disable_blocking(manager)
            self.assertFalse(ok)
            self.assertIn("Не удалось подтвердить", message)
            manager.set_max_blocked.assert_called_with(False)
