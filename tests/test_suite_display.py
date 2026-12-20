# SPDX-License-Identifier: MIT
"""Fixture tests for `aurora-diag suite display`."""

import os
import tempfile
import unittest
from unittest import mock

from aurora_diag import gates, privacy, suite, sysfs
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


class SuiteDisplayTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self._old_root = sysfs.ROOT
        sysfs.ROOT = self.root

    def tearDown(self):
        sysfs.ROOT = self._old_root
        self._tmp.cleanup()

    def test_laptop_internal_display_and_backlight_pass(self):
        _write(self.root, "/proc/device-tree/compatible", b"apple,j616s\x00apple,t6040\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple MacBook Pro (16-inch, M4 Pro)\x00")
        _symlink(self.root, "/sys/bus/platform/devices/238000000.dcp/driver", "/sys/bus/platform/drivers/apple-dcp")
        _write(self.root, "/sys/class/drm/card1-eDP-1/status", "connected\n")
        _write(self.root, "/sys/class/drm/card1-eDP-1/enabled", "enabled\n")
        _write(self.root, "/sys/class/drm/card1-eDP-1/dpms", "On\n")
        _write(self.root, "/sys/class/drm/card1-eDP-1/modes", "3456x2234\n")
        _write(self.root, "/sys/class/backlight/apple-panel-bl/brightness", "500\n")
        _write(self.root, "/sys/class/backlight/apple-panel-bl/actual_brightness", "500\n")
        _write(self.root, "/sys/class/backlight/apple-panel-bl/max_brightness", "1000\n")
        _write(self.root, "/sys/class/backlight/apple-panel-bl/bl_power", "0\n")

        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        with mock.patch.object(gates, "_kms_connectors", return_value={}):
            doc = suite.run_suites(m, names=["display"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        self.assertEqual(doc["cells"]["display"]["hv_state"], "working")
        self.assertEqual(doc["cells"]["ext-display"]["hv_state"], "untested")

    def test_desktop_without_internal_panel_marks_display_na(self):
        _write(self.root, "/proc/device-tree/compatible", b"apple,j473\x00apple,t8112\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple Mac mini (M2, 2023)\x00")
        # Desktop Mac mini has dcp@ in DT driving HDMI, with no panel/backlight child.
        _write(self.root, "/sys/firmware/devicetree/base/soc/dcp@238000000/status", b"okay\x00")
        _symlink(self.root, "/sys/bus/platform/devices/238000000.dcp/driver", "/sys/bus/platform/drivers/apple-dcp")
        _write(self.root, "/sys/class/drm/card1-HDMI-A-1/status", "disconnected\n")
        _write(self.root, "/sys/class/drm/card1-HDMI-A-1/enabled", "disabled\n")
        _write(self.root, "/sys/class/drm/card1-HDMI-A-1/dpms", "Off\n")
        _write(self.root, "/sys/class/drm/card1-HDMI-A-1/modes", "")

        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        with mock.patch.object(gates, "_kms_connectors", return_value={}):
            doc = suite.run_suites(m, names=["display"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        self.assertEqual(doc["cells"]["display"]["hv_state"], "na")
        self.assertEqual(doc["cells"]["ext-display"]["hv_state"], "untested")

    def test_headless_laptop_disconnected_edp_reports_no_panel_connected(self):
        _write(self.root, "/proc/device-tree/compatible", b"apple,j316s\x00apple,t6000\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple MacBook Pro (16-inch, M1 Pro, 2021)\x00")
        _symlink(self.root, "/sys/bus/platform/devices/289c00000.dcp/driver", "/sys/bus/platform/drivers/apple-dcp")
        _write(self.root, "/sys/class/drm/card1-eDP-1/status", "disconnected\n")
        _write(self.root, "/sys/class/drm/card1-eDP-1/enabled", "disabled\n")
        _write(self.root, "/sys/class/drm/card1-eDP-1/dpms", "On\n")
        _write(self.root, "/sys/class/drm/card1-eDP-1/modes", "")

        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        with mock.patch.object(gates, "_kms_connectors", return_value={}):
            doc = suite.run_suites(m, names=["display"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        by = {c["name"]: c for c in doc["suites"]["display"]["checks"]}
        self.assertEqual(by["display.internal"]["level"], "skip")
        self.assertIn("no panel connected", by["display.internal"]["reason"])
        self.assertEqual(by["display.backlight"]["level"], "skip")
        self.assertEqual(doc["cells"]["display"]["status"], "skip")
        self.assertEqual(doc["cells"]["display"]["hv_state"], "untested")

    def test_unknown_edp_status_still_fails(self):
        _write(self.root, "/proc/device-tree/compatible", b"apple,j316s\x00apple,t6000\x00apple,arm-platform\x00")
        _symlink(self.root, "/sys/bus/platform/devices/289c00000.dcp/driver", "/sys/bus/platform/drivers/apple-dcp")
        _write(self.root, "/sys/class/drm/card1-eDP-1/status", "unknown\n")
        _write(self.root, "/sys/class/drm/card1-eDP-1/enabled", "disabled\n")
        _write(self.root, "/sys/class/drm/card1-eDP-1/modes", "")

        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        with mock.patch.object(gates, "_kms_connectors", return_value={}):
            doc = suite.run_suites(m, names=["display"], redactor=red)
        self.assertEqual(doc["result"], "fail")
        self.assertEqual(doc["cells"]["display"]["hv_state"], "broken")

    def test_t8152_iboot_apple_dcp_drm_card_passes(self):
        _write(self.root, "/proc/device-tree/compatible", b"apple,j873g\x00apple,t8152\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple Mac mini (M6)\x00")
        _symlink(self.root, "/sys/class/drm/card0/device/driver", "/sys/bus/platform/drivers/apple-dcp")
        _symlink(self.root, "/sys/class/drm/card1/device/driver", "/sys/bus/platform/drivers/apple-dcp")
        _symlink(self.root, "/sys/class/drm/card2/device/driver", "/sys/bus/platform/drivers/aurora-g18")
        _write(self.root, "/sys/class/drm/card0-HDMI-A-1/status", "disconnected\n")
        _write(self.root, "/sys/class/drm/card0-HDMI-A-1/enabled", "disabled\n")
        _write(self.root, "/sys/class/drm/card0-HDMI-A-1/dpms", "Off\n")
        _write(self.root, "/sys/class/drm/card0-HDMI-A-1/modes", "")

        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        with mock.patch.object(gates, "_kms_connectors", return_value={}):
            doc = suite.run_suites(m, names=["display"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        by = {c["name"]: c for c in doc["suites"]["display"]["checks"]}
        self.assertEqual(by["display.dcp"]["level"], "pass")
        self.assertIn("apple-dcp", by["display.dcp"]["reason"])
        self.assertEqual(doc["cells"]["display"]["hv_state"], "na")

    def test_gpu_only_drm_card_without_display_driver_still_fails(self):
        _write(self.root, "/proc/device-tree/compatible", b"apple,j873g\x00apple,t8152\x00apple,arm-platform\x00")
        _symlink(self.root, "/sys/class/drm/card0/device/driver", "/sys/bus/platform/drivers/aurora-g18")

        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        with mock.patch.object(gates, "_kms_connectors", return_value={}):
            doc = suite.run_suites(m, names=["display"], redactor=red)
        by = {c["name"]: c for c in doc["suites"]["display"]["checks"]}
        self.assertEqual(by["display.dcp"]["level"], "fail")


if __name__ == "__main__":
    unittest.main()
