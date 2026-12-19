# SPDX-License-Identifier: MIT
"""Fixture tests for `aurora-diag suite platform`."""

import os
import tempfile
import unittest
from unittest import mock

from aurora_diag import privacy, suite, sysfs
from aurora_diag.machine import Machine


def _write(root, rel, content):
    path = os.path.join(root, rel.lstrip("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb" if isinstance(content, bytes) else "w") as f:
        f.write(content)


def _symlink_in_root(root, rel_link, rel_target):
    link = os.path.join(root, rel_link.lstrip("/"))
    target = os.path.join(root, rel_target.lstrip("/"))
    os.makedirs(os.path.dirname(link), exist_ok=True)
    os.makedirs(target, exist_ok=True)
    os.symlink(target, link)


class SuitePlatformTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self._old_root = sysfs.ROOT
        sysfs.ROOT = self.root
        _write(self.root, "/proc/device-tree/compatible", b"apple,k114s\x00apple,t6050\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple MacBook Pro (14-inch, M5 Pro)\x00")
        _write(self.root, "/sys/class/mtd/mtd3/name", "nvram\n")
        _write(self.root, "/sys/class/mtd/mtd3/size", "65536\n")
        _write(self.root, "/sys/class/watchdog/watchdog0/identity", "apple-wdt\n")
        _write(self.root, "/sys/class/watchdog/watchdog0/state", "inactive\n")
        os.makedirs(os.path.join(self.root, "sys/class/mmc_host/mmc0"))
        _write(self.root, "/sys/firmware/devicetree/base/soc/spmi@290914000/nfc@9/status", b"okay\x00")
        _write(self.root, "/sys/class/power_supply/macsmc-battery/type", "Battery\n")
        _write(self.root, "/sys/class/power_supply/macsmc-ac/type", "Mains\n")
        _write(self.root, "/sys/class/power_supply/macsmc-ac/online", "1\n")
        os.makedirs(os.path.join(self.root, "sys/class/leds/magsafe::charging"))

    def tearDown(self):
        sysfs.ROOT = self._old_root
        self._tmp.cleanup()

    def test_laptop_with_sdxc_magsafe_nvram_watchdog(self):
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        pp_out = "* balanced:\n  power-saver:\n  performance:\n"
        with mock.patch.object(suite, "run_cmd", return_value=(0, pp_out, "", None)):
            doc = suite.run_suites(m, names=["platform"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        self.assertEqual(doc["cells"]["nvram"]["status"], "pass")
        self.assertEqual(doc["cells"]["reboot"]["status"], "pass")
        self.assertEqual(doc["cells"]["power-profiles"]["hv_state"], "partial")
        self.assertEqual(doc["cells"]["sdcard"]["status"], "pass")
        self.assertEqual(doc["cells"]["ethernet"]["hv_state"], "na")
        self.assertEqual(doc["cells"]["nfc"]["hv_state"], "untested")
        self.assertEqual(doc["cells"]["magsafe"]["status"], "pass")

    def test_desktop_with_builtin_ethernet(self):
        os.unlink(os.path.join(self.root, "sys/class/power_supply/macsmc-battery/type"))
        os.rmdir(os.path.join(self.root, "sys/class/mmc_host/mmc0"))
        _symlink_in_root(self.root, "/sys/class/net/enp1s0/device/subsystem", "/sys/bus/pci")
        _symlink_in_root(self.root, "/sys/class/net/enp1s0/device/driver", "/sys/bus/pci/drivers/tg3")
        _write(self.root, "/sys/class/net/enp1s0/device/class", "0x020000\n")
        _write(self.root, "/sys/class/net/enp1s0/operstate", "up\n")
        _write(self.root, "/sys/class/net/enp1s0/carrier", "1\n")
        _write(self.root, "/sys/class/net/enp1s0/speed", "1000\n")
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        with mock.patch.object(suite, "run_cmd", return_value=(None, "", "", "command not found: powerprofilesctl")):
            doc = suite.run_suites(m, names=["platform"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        self.assertEqual(doc["cells"]["ethernet"]["hv_state"], "working")
        self.assertEqual(doc["cells"]["sdcard"]["hv_state"], "na")
        self.assertEqual(doc["cells"]["magsafe"]["hv_state"], "na")

    def test_unbound_pci_ethernet_reports_broken_not_na(self):
        os.unlink(os.path.join(self.root, "sys/class/power_supply/macsmc-battery/type"))
        os.rmdir(os.path.join(self.root, "sys/class/mmc_host/mmc0"))
        _write(self.root, "/sys/bus/pci/devices/0000:03:00.0/class", "0x020000\n")
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        with mock.patch.object(suite, "run_cmd", return_value=(None, "", "", "command not found: powerprofilesctl")):
            doc = suite.run_suites(m, names=["platform"], redactor=red)
        self.assertEqual(doc["result"], "fail")
        self.assertEqual(doc["cells"]["ethernet"]["status"], "fail")
        self.assertEqual(doc["cells"]["ethernet"]["hv_state"], "broken")


if __name__ == "__main__":
    unittest.main()
