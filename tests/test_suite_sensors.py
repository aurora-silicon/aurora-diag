# SPDX-License-Identifier: MIT
"""Fixture tests for `aurora-diag suite sensors`."""

import os
import tempfile
import unittest
from unittest import mock

from aurora_diag import cli, control, fans, privacy, suite, sysfs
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

    def _add_basic_hwmon_temp(self):
        _write(self.root, "/sys/class/hwmon/hwmon0/name", "macsmc_hwmon\n")
        _write(self.root, "/sys/class/hwmon/hwmon0/temp1_input", "38500\n")
        _write(self.root, "/sys/class/hwmon/hwmon0/temp1_label", "SoC Die\n")

    def test_fanless_j813_dt_confirms_fanless_and_verifies_thermal_zones(self):
        _write(self.root, "/proc/device-tree/compatible", b"apple,j813\x00apple,t8142\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple MacBook Air (13-inch, M5, 2026)\x00")
        _write(self.root, "/proc/device-tree/soc/smc@38c600000/hwmon/compatible", b"apple,smc-hwmon\x00")
        _write(self.root, "/proc/device-tree/soc/smc@38c600000/hwmon/temp-ts0p/label", b"SoC Die\x00")
        _write(self.root, "/proc/device-tree/thermal-zones/cpu-e0-thermal/thermal-sensors", b"\x00\x00\x00\x01\x00\x00\x00\x00")
        _write(self.root, "/proc/device-tree/thermal-zones/cpu-p0-thermal/thermal-sensors", b"\x00\x00\x00\x01\x00\x00\x00\x01")
        _write(self.root, "/proc/device-tree/thermal-zones/cpu-disabled/thermal-sensors", b"\x00\x00\x00\x01\x00\x00\x00\x02")
        _write(self.root, "/proc/device-tree/thermal-zones/cpu-disabled/status", b"disabled\x00")
        _write(self.root, "/proc/device-tree/thermal-zones/no-sensor-child/polling-delay", b"\x00\x00\x03\xe8")
        self._add_basic_hwmon_temp()
        _write(self.root, "/sys/class/power_supply/macsmc-battery/type", "Battery\n")
        _write(self.root, "/sys/class/power_supply/macsmc-battery/status", "Discharging\n")
        _write(self.root, "/sys/class/power_supply/macsmc-battery/capacity", "80\n")
        _write(self.root, "/sys/class/thermal/thermal_zone0/type", "cpu-e0-thermal\n")
        _write(self.root, "/sys/class/thermal/thermal_zone0/temp", "41000\n")
        _write(self.root, "/sys/class/thermal/thermal_zone1/type", "cpu-p0-thermal\n")
        _write(self.root, "/sys/class/thermal/thermal_zone1/temp", "43000\n")

        self.assertEqual(fans.dt_fans(), [])
        self.assertEqual(fans.dt_thermal_zones(), ["cpu-e0-thermal", "cpu-p0-thermal"])

        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        doc = suite.run_suites(m, names=["sensors"], redactor=red)
        by_name = {c["name"]: c for c in doc["suites"]["sensors"]["checks"]}
        self.assertEqual(doc["result"], "pass")
        self.assertEqual(by_name["sensors.fans"]["level"], "pass")
        self.assertIn("confirmed by device tree", by_name["sensors.fans"]["reason"])
        self.assertEqual(by_name["sensors.thermal_zones"]["level"], "pass")
        self.assertIn("2 thermal zone(s) exposed", by_name["sensors.thermal_zones"]["reason"])

        s = cli.summary([], m)
        self.assertEqual(s["fans"], "none (fanless, confirmed by device tree)")

    def test_fanless_dt_thermal_zones_missing_in_sysfs_fails(self):
        _write(self.root, "/proc/device-tree/compatible", b"apple,j813\x00apple,t8142\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple MacBook Air (13-inch, M5, 2026)\x00")
        _write(self.root, "/proc/device-tree/soc/smc@38c600000/hwmon/compatible", b"apple,smc-hwmon\x00")
        _write(self.root, "/proc/device-tree/thermal-zones/cpu-e0-thermal/thermal-sensors", b"\x00\x00\x00\x01\x00\x00\x00\x00")
        _write(self.root, "/proc/device-tree/thermal-zones/cpu-p0-thermal/thermal-sensors", b"\x00\x00\x00\x01\x00\x00\x00\x01")
        self._add_basic_hwmon_temp()
        _write(self.root, "/sys/class/power_supply/macsmc-battery/type", "Battery\n")
        _write(self.root, "/sys/class/power_supply/macsmc-battery/status", "Discharging\n")
        _write(self.root, "/sys/class/power_supply/macsmc-battery/capacity", "80\n")

        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        doc = suite.run_suites(m, names=["sensors"], redactor=red)
        by_name = {c["name"]: c for c in doc["suites"]["sensors"]["checks"]}
        self.assertEqual(doc["result"], "fail")
        self.assertEqual(by_name["sensors.fans"]["level"], "pass")
        self.assertEqual(by_name["sensors.thermal_zones"]["level"], "fail")
        self.assertIn("cpu-e0-thermal", by_name["sensors.thermal_zones"]["reason"])
        self.assertIn("cpu-p0-thermal", by_name["sensors.thermal_zones"]["reason"])
        self.assertEqual(doc["cells"]["smc"]["hv_state"], "broken")

    def test_non_dt_sysfs_zone_does_not_mask_missing_dt_zone(self):
        _write(self.root, "/proc/device-tree/compatible", b"apple,j813\x00apple,t8142\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple MacBook Air (13-inch, M5, 2026)\x00")
        _write(self.root, "/proc/device-tree/soc/smc@38c600000/hwmon/compatible", b"apple,smc-hwmon\x00")
        _write(self.root, "/proc/device-tree/thermal-zones/cpu-e0-thermal/thermal-sensors", b"\x00\x00\x00\x01\x00\x00\x00\x00")
        _write(self.root, "/proc/device-tree/thermal-zones/cpu-p0-thermal/thermal-sensors", b"\x00\x00\x00\x01\x00\x00\x00\x01")
        self._add_basic_hwmon_temp()
        _write(self.root, "/sys/class/power_supply/macsmc-battery/type", "Battery\n")
        _write(self.root, "/sys/class/power_supply/macsmc-battery/status", "Discharging\n")
        _write(self.root, "/sys/class/power_supply/macsmc-battery/capacity", "80\n")
        # Non-DT sysfs zone only -> still 0 of 2 DT zones bound -> fail!
        _write(self.root, "/sys/class/thermal/thermal_zone0/type", "macsmc_soc_die\n")
        _write(self.root, "/sys/class/thermal/thermal_zone0/temp", "40000\n")

        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        doc = suite.run_suites(m, names=["sensors"], redactor=red)
        by_name = {c["name"]: c for c in doc["suites"]["sensors"]["checks"]}
        self.assertEqual(by_name["sensors.thermal_zones"]["level"], "fail")
        self.assertIn("cpu-e0-thermal", by_name["sensors.thermal_zones"]["reason"])
        self.assertIn("cpu-p0-thermal", by_name["sensors.thermal_zones"]["reason"])

        # Add one DT zone alongside macsmc_soc_die (total 2 sysfs zones == 2 DT zones) -> still warn for missing cpu-p0-thermal!
        _write(self.root, "/sys/class/thermal/thermal_zone1/type", "cpu-e0-thermal\n")
        _write(self.root, "/sys/class/thermal/thermal_zone1/temp", "41000\n")
        doc2 = suite.run_suites(m, names=["sensors"], redactor=red)
        by_name2 = {c["name"]: c for c in doc2["suites"]["sensors"]["checks"]}
        self.assertEqual(by_name2["sensors.thermal_zones"]["level"], "warn")
        self.assertIn("cpu-p0-thermal", by_name2["sensors.thermal_zones"]["reason"])
        self.assertNotIn("cpu-e0-thermal", by_name2["sensors.thermal_zones"]["reason"])

        # Add second DT zone -> pass even with extra macsmc_soc_die.
        _write(self.root, "/sys/class/thermal/thermal_zone2/type", "cpu-p0-thermal\n")
        _write(self.root, "/sys/class/thermal/thermal_zone2/temp", "42000\n")
        doc3 = suite.run_suites(m, names=["sensors"], redactor=red)
        by_name3 = {c["name"]: c for c in doc3["suites"]["sensors"]["checks"]}
        self.assertEqual(by_name3["sensors.thermal_zones"]["level"], "pass")

    def test_thermal_name_length_truncation_matches(self):
        long_dt_name = "gpu-cluster-0-die-thermal"  # 25 chars > THERMAL_NAME_LENGTH - 1 (19)
        truncated_sysfs = long_dt_name[:fans.THERMAL_NAME_LENGTH - 1]
        self.assertEqual(len(truncated_sysfs), 19)
        matched, missing = fans.match_dt_thermal_zones([long_dt_name, "cpu-e0-thermal@0"], [truncated_sysfs, "cpu-e0-thermal"])
        self.assertEqual(matched, [long_dt_name, "cpu-e0-thermal@0"])
        self.assertEqual(missing, [])

    def test_thermal_name_length_truncation_consumes_each_sysfs_once(self):
        prefix = "gpu-cluster-0-die-t"  # 19 chars == THERMAL_NAME_LENGTH - 1
        self.assertEqual(len(prefix), fans.THERMAL_NAME_LENGTH - 1)
        zone_a = prefix + "hermal-a"
        zone_b = prefix + "hermal-b"
        matched, missing = fans.match_dt_thermal_zones([zone_a, zone_b], [prefix])
        self.assertEqual(matched, [zone_a])
        self.assertEqual(missing, [zone_b])

        matched2, missing2 = fans.match_dt_thermal_zones([zone_a, zone_b], [prefix, prefix])
        self.assertEqual(matched2, [zone_a, zone_b])
        self.assertEqual(missing2, [])

        # Exact match takes priority over truncated fallback for the single exposed zone.
        matched3, missing3 = fans.match_dt_thermal_zones([zone_a, prefix], [prefix])
        self.assertEqual(matched3, [prefix])
        self.assertEqual(missing3, [zone_a])

    def test_dt_probe_errors_surface_warn(self):
        self._add_basic_hwmon_temp()
        _write(self.root, "/sys/class/thermal/thermal_zone0/type", "macsmc_soc_die\n")
        _write(self.root, "/sys/class/thermal/thermal_zone0/temp", "40000\n")
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        real_timed = sensors_suite.timed

        def failing_timed(fn, timeout):
            if fn is fans.dt_fans:
                return None, "timed out after 8s"
            if fn is fans.dt_thermal_zones:
                return None, "OSError: simulated"
            return real_timed(fn, timeout)

        with mock.patch.object(sensors_suite, "timed", side_effect=failing_timed):
            doc = suite.run_suites(m, names=["sensors"], redactor=red)
        by_name = {c["name"]: c for c in doc["suites"]["sensors"]["checks"]}
        self.assertEqual(by_name["sensors.fans"]["level"], "warn")
        self.assertIn("timed out", by_name["sensors.fans"]["reason"])
        self.assertEqual(by_name["sensors.thermal_zones"]["level"], "warn")
        self.assertIn("simulated", by_name["sensors.thermal_zones"]["reason"])

    def test_dt_fans_deep_path_and_symlink_cycle_safety(self):
        # Depth 6 placement (beyond old depth < 4 cap) must be discovered.
        deep = "/proc/device-tree/soc/bus0/bus1/bus2/bus3/smc@38c600000/hwmon"
        _write(self.root, deep + "/compatible", b"apple,smc-hwmon\x00")
        _write(self.root, deep + "/fan-f0ac/label", b"Deep Fan\x00")
        # Symlink cycle must not cause infinite recursion.
        os.symlink(os.path.join(self.root, "proc/device-tree/soc"),
                   os.path.join(self.root, "proc/device-tree/soc/loop"))
        dtf = fans.dt_fans()
        self.assertEqual([f["label"] for f in dtf], ["Deep Fan"])

    def test_fanned_j704_missing_hwmon_fan_fails_instead_of_fanless(self):
        _write(self.root, "/proc/device-tree/compatible", b"apple,j704\x00apple,t8142\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple MacBook Pro (14-inch, M5, 2025)\x00")
        _write(self.root, "/proc/device-tree/soc/smc@38c600000/hwmon/compatible", b"apple,smc-hwmon\x00")
        _write(self.root, "/proc/device-tree/soc/smc@38c600000/hwmon/fan-f0ac/label", b"Fan\x00")
        _write(self.root, "/proc/device-tree/soc/smc@38c600000/hwmon/fan-f0ac/apple,fan-manual-control", b"")
        self._add_basic_hwmon_temp()
        _write(self.root, "/sys/class/power_supply/macsmc-battery/type", "Battery\n")
        _write(self.root, "/sys/class/power_supply/macsmc-battery/status", "Charging\n")
        _write(self.root, "/sys/class/power_supply/macsmc-battery/capacity", "90\n")

        dtf = fans.dt_fans()
        self.assertEqual(len(dtf), 1)
        self.assertEqual(dtf[0]["node"], "fan-f0ac")
        self.assertEqual(dtf[0]["label"], "Fan")
        self.assertTrue(dtf[0]["manual_control"])

        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        doc = suite.run_suites(m, names=["sensors"], redactor=red)
        by_name = {c["name"]: c for c in doc["suites"]["sensors"]["checks"]}
        self.assertEqual(doc["result"], "fail")
        self.assertEqual(by_name["sensors.fans"]["level"], "fail")
        self.assertIn("device tree declares 1 fan(s)", by_name["sensors.fans"]["reason"])
        self.assertNotIn("fanless", by_name["sensors.fans"]["reason"])
        self.assertEqual(doc["cells"]["smc"]["hv_state"], "broken")

        with self.assertRaisesRegex(control.Refused, "device tree declares 1 fan"):
            fans.set_fan(m, 1, 3000, start_guard=False)

        s = cli.summary([], m)
        self.assertIn("missing", s["fans"])
        self.assertNotIn("fanless", s["fans"])

        # Once hwmon exposes the fan, sensors.fans passes.
        _write(self.root, "/sys/class/hwmon/hwmon0/fan1_label", "Fan\n")
        _write(self.root, "/sys/class/hwmon/hwmon0/fan1_input", "1800\n")
        doc2 = suite.run_suites(m, names=["sensors"], redactor=red)
        by_name2 = {c["name"]: c for c in doc2["suites"]["sensors"]["checks"]}
        self.assertEqual(doc2["result"], "pass")
        self.assertEqual(by_name2["sensors.fans"]["level"], "pass")

    def test_dt_fans_respects_disabled_nodes_and_top_level_smc(self):
        # Top-level /smc@... (not under /soc) with one enabled and one disabled fan.
        _write(self.root, "/proc/device-tree/smc@50c600000/hwmon/compatible", b"apple,smc-hwmon\x00")
        _write(self.root, "/proc/device-tree/smc@50c600000/hwmon/fan-f0ac/label", b"Left Fan\x00")
        _write(self.root, "/proc/device-tree/smc@50c600000/hwmon/fan-f1ac/label", b"Right Fan\x00")
        _write(self.root, "/proc/device-tree/smc@50c600000/hwmon/fan-f1ac/status", b"disabled\x00")
        dtf = fans.dt_fans()
        self.assertEqual([f["node"] for f in dtf], ["fan-f0ac"])

        # Disabling the entire hwmon node yields None.
        _write(self.root, "/proc/device-tree/smc@50c600000/hwmon/status", b"disabled\x00")
        self.assertIsNone(fans.dt_fans())


if __name__ == "__main__":
    unittest.main()
