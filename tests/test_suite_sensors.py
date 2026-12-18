# SPDX-License-Identifier: MIT
"""Fixture tests for `aurora-diag suite sensors`."""

import os
import tempfile
import unittest
from unittest import mock

from aurora_diag import privacy, suite, sysfs
from aurora_diag.machine import Machine
from aurora_diag.suites import sensors as sensors_suite


def _write(root, rel, content):
    path = os.path.join(root, rel.lstrip("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb" if isinstance(content, bytes) else "w") as f:
        f.write(content)


class SuiteSensorsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self._old_root = sysfs.ROOT
        sysfs.ROOT = self.root

    def tearDown(self):
        sysfs.ROOT = self._old_root
        self._tmp.cleanup()

    def test_laptop_sensors_battery_ac_and_iio_pass(self):
        _write(self.root, "/proc/device-tree/compatible", b"apple,j616s\x00apple,t6040\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple MacBook Pro (16-inch, M4 Pro)\x00")
        _write(self.root, "/sys/class/hwmon/hwmon0/name", "macsmc_hwmon\n")
        _write(self.root, "/sys/class/hwmon/hwmon0/temp1_input", "42500\n")
        _write(self.root, "/sys/class/hwmon/hwmon0/temp1_label", "SoC Die\n")
        _write(self.root, "/sys/class/hwmon/hwmon0/power1_input", "7500000\n")
        _write(self.root, "/sys/class/hwmon/hwmon0/power1_label", "Total System Power\n")
        _write(self.root, "/sys/class/power_supply/macsmc-ac/type", "Mains\n")
        _write(self.root, "/sys/class/power_supply/macsmc-ac/online", "1\n")
        _write(self.root, "/sys/class/power_supply/macsmc-battery/type", "Battery\n")
        _write(self.root, "/sys/class/power_supply/macsmc-battery/status", "Charging\n")
        _write(self.root, "/sys/class/power_supply/macsmc-battery/capacity", "82\n")
        _write(self.root, "/sys/class/power_supply/macsmc-battery/cycle_count", "14\n")
        _write(self.root, "/sys/bus/iio/devices/iio:device0/name", "aop-als\n")
        _write(self.root, "/sys/bus/iio/devices/iio:device0/in_illuminance_input", "120\n")

        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        doc = suite.run_suites(m, names=["sensors"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        self.assertEqual(doc["cells"]["smc"]["hv_state"], "working")
        self.assertEqual(doc["cells"]["battery"]["hv_state"], "working")
        self.assertEqual(doc["cells"]["sensors-aop"]["hv_state"], "working")

    def test_desktop_ignores_hid_peripheral_battery_and_marks_na(self):
        _write(self.root, "/proc/device-tree/compatible", b"apple,j473\x00apple,t8112\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple Mac mini (M2, 2023)\x00")
        _write(self.root, "/sys/class/hwmon/hwmon0/name", "macsmc_hwmon\n")
        _write(self.root, "/sys/class/hwmon/hwmon0/temp1_input", "36000\n")
        _write(self.root, "/sys/class/power_supply/hid-aa:bb:cc:dd:ee:ff-battery/type", "Battery\n")
        _write(self.root, "/sys/class/power_supply/hid-aa:bb:cc:dd:ee:ff-battery/scope", "Device\n")
        _write(self.root, "/sys/class/power_supply/hid-aa:bb:cc:dd:ee:ff-battery/capacity", "58\n")

        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        doc = suite.run_suites(m, names=["sensors"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        self.assertEqual(doc["cells"]["battery"]["hv_state"], "na")
        self.assertEqual(doc["cells"]["sensors-aop"]["hv_state"], "na")

    def test_power_now_read_once_no_toctou(self):
        _write(self.root, "/sys/class/power_supply/macsmc-battery/type", "Battery\n")
        _write(self.root, "/sys/class/power_supply/macsmc-battery/status", "Discharging\n")
        _write(self.root, "/sys/class/power_supply/macsmc-battery/capacity", "70\n")
        _write(self.root, "/sys/class/power_supply/macsmc-battery/power_now", "12500000\n")

        real_read_int = sysfs.read_int
        power_reads = [0]

        def flaky_read_int(path):
            if path.endswith("/power_now"):
                power_reads[0] += 1
                # Simulate transient sysfs failure on a second read of the same attribute.
                return 12500000 if power_reads[0] == 1 else None
            return real_read_int(path)

        with mock.patch.object(sysfs, "read_int", side_effect=flaky_read_int):
            ps = sensors_suite._power_supplies()

        self.assertEqual(power_reads[0], 1)
        self.assertEqual(len(ps["batteries"]), 1)
        self.assertEqual(ps["batteries"][0]["power_now_W"], 12.5)


if __name__ == "__main__":
    unittest.main()
