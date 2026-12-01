"""Offline fault injection for Shockwave variable and config writes."""

import configparser
import errno
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from klippy import configfile
from klippy.extras import save_variables


class CommandError(Exception):
    pass


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.variables = self.root / "variables.cfg"
        self.original = "[Variables]\ncheckpoint = 1\n"
        self.variables.write_text(self.original)
        self.variables.chmod(0o640)
        self.config = self.root / "printer.cfg"
        self.config.write_text("[probe]\nz_offset: 1.000\n")
        self.restarts = []
        self.printer = SimpleNamespace(
            command_error=CommandError,
            lookup_object=lambda _: SimpleNamespace(
                register_command=lambda *args, **kwargs: None,
                request_restart=self.restarts.append),
            get_start_args=lambda: {"config_file": str(self.config)})
        self.access = SimpleNamespace(get_printer=lambda: self.printer,
                                      get=lambda _: str(self.variables), error=CommandError)

    def command(self, value="2"):
        return SimpleNamespace(error=CommandError,
                               get={"VARIABLE": "checkpoint", "VALUE": value}.__getitem__)

    def autosave(self):
        instance = configfile.ConfigAutoSave(self.printer)
        instance.fileconfig = configparser.ConfigParser()
        instance.set("probe", "z_offset", "1.125")
        return instance

    def test_partial_write_preserves_disk_and_memory(self):
        instance = save_variables.SaveVariables(self.access)

        def fail(_config, output):
            output.write("[Variables]\n")
            raise OSError(errno.ENOSPC, "injected")

        with patch.object(configparser.ConfigParser, "write", fail), self.assertRaises(CommandError):
            instance.cmd_SAVE_VARIABLE(self.command())
        self.assertEqual(self.variables.read_text(), self.original)
        self.assertEqual(instance.allVariables, {"checkpoint": 1})

    def test_config_install_failure_keeps_original_and_backup(self):
        instance = self.autosave()
        original = self.config.read_text()
        rename = os.rename

        def fail_rename(source, target, **kwargs):
            if Path(target).name == self.config.name:
                raise OSError(errno.EIO, "injected")
            return rename(source, target, **kwargs)

        with patch.object(os, "replace", side_effect=OSError(errno.EIO, "injected")), \
                patch.object(os, "rename", fail_rename), self.assertRaises(CommandError):
            instance.cmd_SAVE_CONFIG(self.command())
        self.assertEqual(self.config.read_text(), original)
        backup, = self.root.glob("printer-*.cfg")
        self.assertEqual(backup.read_text(), original)
        self.assertFalse(self.restarts)

    def test_legacy_round_trip_and_restart(self):
        instance = save_variables.SaveVariables(self.access)
        instance.cmd_SAVE_VARIABLE(self.command("'100% ready'"))
        self.assertEqual(save_variables.SaveVariables(self.access).allVariables,
                         {"checkpoint": "100% ready"})
        self.assertEqual(self.variables.stat().st_mode & 0o777, 0o640)
        self.autosave().cmd_SAVE_CONFIG(self.command())
        self.assertIn("#*# z_offset = 1.125", self.config.read_text())
        self.assertEqual(self.restarts, ["restart"])

    def test_directory_sync_failure_after_replace_reconciles_visible_value(self):
        instance = save_variables.SaveVariables(self.access)
        sync = os.fsync

        def fail_directory(fd):
            if os.path.isdir(f"/proc/self/fd/{fd}"):
                raise OSError(errno.EIO, "injected")
            sync(fd)

        with patch.object(os, "fsync", fail_directory), self.assertRaisesRegex(
                CommandError, "Replacement visible"):
            instance.cmd_SAVE_VARIABLE(self.command())
        self.assertEqual(instance.allVariables, {"checkpoint": 2})
        self.assertEqual(save_variables.SaveVariables(self.access).allVariables,
                         {"checkpoint": 2})

    def test_malformed_file_and_symlink_fail_closed(self):
        self.variables.write_text("[Variables]\ncheckpoint = [\n")
        with self.assertRaises(CommandError):
            save_variables.SaveVariables(self.access)
        target = self.root / "other.cfg"
        self.variables.rename(target)
        self.variables.symlink_to(target)
        with self.assertRaises(CommandError):
            save_variables.SaveVariables(self.access)
        self.assertEqual(target.read_text(), "[Variables]\ncheckpoint = [\n")

    def test_reentrant_save_rejected_without_lost_update(self):
        instance = save_variables.SaveVariables(self.access)
        write = configparser.ConfigParser.write

        attempted = False

        def reenter(cfg, output):
            nonlocal attempted
            if attempted:
                return write(cfg, output)
            attempted = True
            with self.assertRaisesRegex(CommandError, "in progress"):
                instance.cmd_SAVE_VARIABLE(self.command("3"))
            write(cfg, output)

        with patch.object(configparser.ConfigParser, "write", reenter):
            instance.cmd_SAVE_VARIABLE(self.command())
        self.assertEqual(instance.allVariables, {"checkpoint": 2})


    def test_non_roundtrippable_literal_never_replaces_disk_record(self):
        instance = save_variables.SaveVariables(self.access)
        with self.assertRaises(CommandError):
            instance.cmd_SAVE_VARIABLE(self.command("[1e999]"))
        self.assertEqual(self.variables.read_text(), self.original)

    def test_new_file_has_private_mode_and_is_readable_after_restart(self):
        self.variables.unlink()
        instance = save_variables.SaveVariables(self.access)
        instance.cmd_SAVE_VARIABLE(self.command())
        self.assertEqual(self.variables.stat().st_mode & 0o777, 0o600)
        self.assertEqual(save_variables.SaveVariables(self.access).allVariables,
                         {"checkpoint": 2})

    def test_file_sync_failure_preserves_prior_version(self):
        instance = save_variables.SaveVariables(self.access)
        with patch.object(os, "fsync", side_effect=OSError(errno.EIO, "injected")):
            with self.assertRaises(CommandError):
                instance.cmd_SAVE_VARIABLE(self.command())
        self.assertEqual(self.variables.read_text(), self.original)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()),
                         ["printer.cfg", "variables.cfg"])

    def test_existing_backup_name_is_never_overwritten(self):
        instance = self.autosave()
        backup = self.root / "printer-test.cfg"
        backup.write_text("prior backup")
        original = self.config.read_text()
        with patch.object(configfile.time, "strftime", return_value="-test"):
            with self.assertRaises(CommandError):
                instance.cmd_SAVE_CONFIG(self.command())
        self.assertEqual(self.config.read_text(), original)
        self.assertEqual(backup.read_text(), "prior backup")
        self.assertFalse(self.restarts)
