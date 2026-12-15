# SPDX-License-Identifier: MIT
"""Fixture tests for `aurora-diag suite radio`."""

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


def _symlink(root, rel, target):
    path = os.path.join(root, rel.lstrip("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    os.symlink(target, path)


class SuiteRadioTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self._old_root = sysfs.ROOT
        sysfs.ROOT = self.root
        _write(self.root, "/proc/device-tree/compatible", b"apple,j616s\x00apple,t6040\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple MacBook Pro (16-inch, M4 Pro)\x00")
        _write(self.root, "/sys/class/rfkill/rfkill0/name", "phy0\n")
        _write(self.root, "/sys/class/rfkill/rfkill0/type", "wlan\n")
        _write(self.root, "/sys/class/rfkill/rfkill0/soft", "0\n")
        _write(self.root, "/sys/class/rfkill/rfkill0/hard", "0\n")
        _write(self.root, "/sys/class/rfkill/rfkill0/state", "1\n")
        _write(self.root, "/sys/class/net/wlp1s0f0/operstate", "up\n")
        _write(self.root, "/sys/class/net/wlp1s0f0/carrier", "1\n")
        _write(self.root, "/sys/class/ieee80211/phy0/name", "phy0\n")
        _symlink(self.root, "/sys/class/net/wlp1s0f0/phy80211", "../../ieee80211/phy0")
        _symlink(self.root, "/sys/class/net/wlp1s0f0/device/driver", "/sys/bus/pci/drivers/brcmfmac")
        _symlink(self.root, "/sys/class/bluetooth/hci0/device/driver", "/sys/bus/pci/drivers/hci_bcm4377")

    def tearDown(self):
        sysfs.ROOT = self._old_root
        self._tmp.cleanup()

    def test_radio_wifi_linked_and_bt_powered(self):
        m = Machine()
        red = privacy.Redactor([], [], [], ["SecretSSID"], uuids=True)

        def fake_cmd(cmd, timeout=5.0, env=None):
            if cmd[0] == "iw":
                return 0, "Connected to aa:bb:cc:dd:ee:ff\n\tSSID: SecretSSID\n\tfreq: 5180\n\tsignal: -48 dBm\n", "", None
            if cmd[0] == "btmgmt":
                return 0, "hci0:\tPrimary controller\n\tcurrent settings: powered connectable\n", "", None
            return None, "", "", "command not found"

        with mock.patch.object(suite, "run_cmd", side_effect=fake_cmd):
            doc = suite.run_suites(m, names=["radio"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        self.assertEqual(doc["cells"]["wifi"]["hv_state"], "working")
        self.assertEqual(doc["cells"]["bluetooth"]["hv_state"], "working")

    def test_radio_hard_rfkill_fails(self):
        _write(self.root, "/sys/class/rfkill/rfkill0/hard", "1\n")
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        with mock.patch.object(suite, "run_cmd", return_value=(None, "", "", "command not found")):
            doc = suite.run_suites(m, names=["radio"], redactor=red)
        by = {c["name"]: c for c in doc["suites"]["radio"]["checks"]}
        self.assertEqual(by["radio.rfkill"]["level"], "fail")


if __name__ == "__main__":
    unittest.main()
