# SPDX-License-Identifier: MIT
"""Fixture tests for `aurora-diag suite input`."""

import os
import tempfile
import unittest

from aurora_diag import privacy, suite, sysfs
from aurora_diag.machine import Machine


def _write(root, rel, content):
    path = os.path.join(root, rel.lstrip("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb" if isinstance(content, bytes) else "w") as f:
        f.write(content)


class SuiteInputTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self._old_root = sysfs.ROOT
        sysfs.ROOT = self.root

    def tearDown(self):
        sysfs.ROOT = self._old_root
        self._tmp.cleanup()

    def test_laptop_with_touchscreen_and_kbd_backlight(self):
        _write(self.root, "/proc/device-tree/compatible", b"apple,k114s\x00apple,t6050\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple MacBook Pro (14-inch, M5 Pro)\x00")
        _write(self.root, "/sys/class/input/event0/device/name", "Apple MTP multi-touch Force Click\n")
        _write(self.root, "/sys/class/input/event1/device/name", "Apple MTP keyboard\n")
        _write(self.root, "/sys/class/input/event2/device/name", "Apple MTP multi-touch\n")
        _write(self.root, "/sys/class/input/event3/device/name", "Apple MTP touch screen\n")
        _write(self.root, "/sys/class/leds/apple::kbd_backlight/brightness", "128\n")
        _write(self.root, "/sys/class/leds/apple::kbd_backlight/max_brightness", "255\n")
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        doc = suite.run_suites(m, names=["input"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        self.assertEqual(doc["cells"]["input"]["hv_state"], "working")
        self.assertEqual(doc["cells"]["kbd-backlight"]["hv_state"], "working")
        self.assertEqual(doc["cells"]["touchscreen"]["hv_state"], "working")
        self.assertEqual(doc["cells"]["touchbar"]["hv_state"], "na")
        self.assertEqual(doc["cells"]["touchid-external"]["hv_state"], "untested")

    def test_desktop_headless_without_kbd_backlight(self):
        _write(self.root, "/proc/device-tree/compatible", b"apple,j473\x00apple,t8112\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple Mac mini (M2, 2023)\x00")
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        doc = suite.run_suites(m, names=["input"], redactor=red)
        self.assertEqual(doc["result"], "skip")
        self.assertEqual(doc["cells"]["input"]["hv_state"], "untested")
        self.assertEqual(doc["cells"]["kbd-backlight"]["hv_state"], "na")
        self.assertEqual(doc["cells"]["touchscreen"]["hv_state"], "na")

    def test_external_magic_keyboard_touchid_detected(self):
        _write(self.root, "/proc/device-tree/compatible", b"apple,j473\x00apple,t8112\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple Mac mini (M2, 2023)\x00")
        _write(self.root, "/sys/class/input/event0/device/name", "Apple Inc. Magic Keyboard with Touch ID\n")
        _write(self.root, "/sys/bus/usb/devices/1-1/idVendor", "05ac\n")
        _write(self.root, "/sys/bus/usb/devices/1-1/idProduct", "029a\n")
        _write(self.root, "/sys/bus/usb/devices/1-1/product", "Magic Keyboard with Touch ID\n")
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        doc = suite.run_suites(m, names=["input"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        self.assertEqual(doc["cells"]["touchid-external"]["status"], "pass")


if __name__ == "__main__":
    unittest.main()
