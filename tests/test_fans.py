# SPDX-License-Identifier: MIT
"""Unit tests for device-tree fan and thermal-zone lookup caching."""

import os
import tempfile
import unittest
from unittest import mock

from aurora_diag import fans, sysfs, tui
from aurora_diag.machine import Machine


def _write(root, rel, content):
    path = os.path.join(root, rel.lstrip("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb" if isinstance(content, bytes) else "w") as f:
        f.write(content)


class DtLookupCacheTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self._old_root = sysfs.ROOT
        self._old_cache_root = fans._DT_CACHE_ROOT
        sysfs.ROOT = self.root
        fans.clear_dt_cache()

    def tearDown(self):
        fans.clear_dt_cache()
        fans._DT_CACHE_ROOT = self._old_cache_root
        sysfs.ROOT = self._old_root
        self._tmp.cleanup()

    def test_dt_fans_fanless_empty_list_cached_on_live_root(self):
        _write(self.root, "/proc/device-tree/soc/smc@38c600000/hwmon/compatible", b"apple,smc-hwmon\x00")
        fans._DT_CACHE_ROOT = self.root

        with mock.patch.object(sysfs, "listdir", wraps=sysfs.listdir) as listdir_spy:
            first = fans.dt_fans()
            first_calls = listdir_spy.call_count
            second = fans.dt_fans()
            second_calls = listdir_spy.call_count

        self.assertEqual(first, [])
        self.assertEqual(second, [])
        self.assertGreater(first_calls, 0)
        self.assertEqual(second_calls, first_calls)

    def test_dt_fans_none_result_cached_on_live_root(self):
        _write(self.root, "/proc/device-tree/model", b"Apple Mac Test\x00")
        fans._DT_CACHE_ROOT = self.root

        with mock.patch.object(sysfs, "listdir", wraps=sysfs.listdir) as listdir_spy:
            first = fans.dt_fans()
            first_calls = listdir_spy.call_count
            second = fans.dt_fans()
            second_calls = listdir_spy.call_count

        self.assertIsNone(first)
        self.assertIsNone(second)
        self.assertGreater(first_calls, 0)
        self.assertEqual(second_calls, first_calls)

    def test_dt_fans_cache_isolates_caller_mutation(self):
        _write(self.root, "/proc/device-tree/soc/smc@38c600000/hwmon/compatible", b"apple,smc-hwmon\x00")
        _write(self.root, "/proc/device-tree/soc/smc@38c600000/hwmon/fan-f0ac/label", b"Fan\x00")
        fans._DT_CACHE_ROOT = self.root

        with mock.patch.object(sysfs, "listdir", wraps=sysfs.listdir) as listdir_spy:
            first = fans.dt_fans()
            first_calls = listdir_spy.call_count
            first[0]["label"] = "Mutated"
            first.append({"node": "bogus", "label": "Bogus", "path": "bogus", "manual_control": False})
            second = fans.dt_fans()
            second_calls = listdir_spy.call_count

        self.assertEqual(len(second), 1)
        self.assertEqual(second[0]["node"], "fan-f0ac")
        self.assertEqual(second[0]["label"], "Fan")
        self.assertEqual(second_calls, first_calls)

    def test_dt_thermal_zones_cached_and_mutation_safe_on_live_root(self):
        _write(self.root, "/proc/device-tree/thermal-zones/cpu-e0-thermal/thermal-sensors", b"\x00\x00\x00\x01")
        _write(self.root, "/proc/device-tree/thermal-zones/cpu-p0-thermal/thermal-sensors", b"\x00\x00\x00\x01")
        fans._DT_CACHE_ROOT = self.root

        with mock.patch.object(sysfs, "listdir", wraps=sysfs.listdir) as listdir_spy:
            first = fans.dt_thermal_zones()
            first_calls = listdir_spy.call_count
            first.append("mutated-zone")
            second = fans.dt_thermal_zones()
            second_calls = listdir_spy.call_count

        self.assertEqual(second, ["cpu-e0-thermal", "cpu-p0-thermal"])
        self.assertGreater(first_calls, 0)
        self.assertEqual(second_calls, first_calls)

    def test_dt_thermal_zones_empty_list_cached_on_live_root(self):
        _write(self.root, "/proc/device-tree/model", b"Apple Mac Test\x00")
        fans._DT_CACHE_ROOT = self.root

        with mock.patch.object(fans, "_dt_bases", wraps=fans._dt_bases) as bases_spy:
            first = fans.dt_thermal_zones()
            first_calls = bases_spy.call_count
            second = fans.dt_thermal_zones()
            second_calls = bases_spy.call_count

        self.assertEqual(first, [])
        self.assertEqual(second, [])
        self.assertEqual(first_calls, 1)
        self.assertEqual(second_calls, 1)

    def test_switching_live_root_or_clearing_cache_avoids_stale_results(self):
        _write(self.root, "/proc/device-tree/soc/smc@38c600000/hwmon/compatible", b"apple,smc-hwmon\x00")
        _write(self.root, "/proc/device-tree/thermal-zones/cpu-e0-thermal/thermal-sensors", b"\x00\x00\x00\x01")
        fans._DT_CACHE_ROOT = self.root
        self.assertEqual(fans.dt_fans(), [])
        self.assertEqual(fans.dt_thermal_zones(), ["cpu-e0-thermal"])

        with tempfile.TemporaryDirectory() as other_root:
            _write(other_root, "/proc/device-tree/soc/smc@38c600000/hwmon/compatible", b"apple,smc-hwmon\x00")
            _write(other_root, "/proc/device-tree/soc/smc@38c600000/hwmon/fan-f0ac/label", b"Fan\x00")
            _write(other_root, "/proc/device-tree/thermal-zones/gpu-thermal/thermal-sensors", b"\x00\x00\x00\x01")
            sysfs.ROOT = other_root
            fans._DT_CACHE_ROOT = other_root
            self.assertEqual([f["node"] for f in fans.dt_fans()], ["fan-f0ac"])
            self.assertEqual(fans.dt_thermal_zones(), ["gpu-thermal"])

        # Back on original root, clear_dt_cache() forces a fresh walk.
        sysfs.ROOT = self.root
        fans._DT_CACHE_ROOT = self.root
        _write(self.root, "/proc/device-tree/soc/smc@38c600000/hwmon/fan-f1ac/label", b"Right Fan\x00")
        self.assertEqual(fans.dt_fans(), [])
        fans.clear_dt_cache()
        self.assertEqual([f["node"] for f in fans.dt_fans()], ["fan-f1ac"])

    def test_non_live_fixture_root_is_not_cached(self):
        # Default _DT_CACHE_ROOT is "/", while sysfs.ROOT is self.root.
        _write(self.root, "/proc/device-tree/soc/smc@38c600000/hwmon/compatible", b"apple,smc-hwmon\x00")
        self.assertEqual(fans.dt_fans(), [])

        # In-place mutation of a fixture tree is immediately observed.
        _write(self.root, "/proc/device-tree/soc/smc@38c600000/hwmon/fan-f0ac/label", b"Fan\x00")
        self.assertEqual([f["node"] for f in fans.dt_fans()], ["fan-f0ac"])

    def test_live_overview_redraw_walks_fanless_dt_once(self):
        _write(self.root, "/proc/device-tree/compatible", b"apple,j813\x00apple,t8142\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple MacBook Air (13-inch, M5, 2026)\x00")
        _write(self.root, "/proc/device-tree/soc/smc@38c600000/hwmon/compatible", b"apple,smc-hwmon\x00")
        fans._DT_CACHE_ROOT = self.root
        m = Machine()

        with mock.patch.object(fans, "_dt_bases", wraps=fans._dt_bases) as bases_spy:
            rows1 = tui.overview_rows([], m)
            rows2 = tui.overview_rows([], m)
            rows3 = tui.overview_rows([], m)

        self.assertEqual(bases_spy.call_count, 1)
        for rows in (rows1, rows2, rows3):
            fan_rows = [r for r in rows if r["id"] == "fans"]
            self.assertEqual(len(fan_rows), 1)
            self.assertEqual(fan_rows[0]["value"], "none (fanless)")


if __name__ == "__main__":
    unittest.main()
