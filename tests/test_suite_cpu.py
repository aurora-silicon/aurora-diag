# SPDX-License-Identifier: MIT
"""Fixture tests for `aurora-diag suite cpu`."""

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


class SuiteCpuTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self._old_root = sysfs.ROOT
        sysfs.ROOT = self.root
        _write(self.root, "/proc/device-tree/compatible", b"apple,k114s\x00apple,t6050\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple MacBook Pro (14-inch, M5 Pro)\x00")
        _write(self.root, "/sys/devices/system/cpu/online", "0-13\n")
        _write(self.root, "/sys/devices/system/cpu/cpufreq/policy0/scaling_driver", "apple-cpufreq\n")
        _write(self.root, "/sys/devices/system/cpu/cpufreq/policy0/scaling_governor", "schedutil\n")
        _write(self.root, "/sys/devices/system/cpu/cpufreq/policy0/cpuinfo_min_freq", "600000\n")
        _write(self.root, "/sys/devices/system/cpu/cpufreq/policy0/cpuinfo_max_freq", "4380000\n")
        _write(self.root, "/sys/devices/system/cpu/cpufreq/policy0/scaling_cur_freq", "1992000\n")
        _write(self.root, "/sys/devices/system/cpu/cpufreq/policy0/related_cpus", "0 1 2 3 4 5\n")
        _write(self.root, "/sys/devices/system/cpu/cpufreq/policy6/scaling_driver", "apple-cpufreq\n")
        _write(self.root, "/sys/devices/system/cpu/cpufreq/policy6/cpuinfo_min_freq", "600000\n")
        _write(self.root, "/sys/devices/system/cpu/cpufreq/policy6/cpuinfo_max_freq", "4608000\n")
        _write(self.root, "/sys/devices/system/cpu/cpufreq/policy6/scaling_cur_freq", "3648000\n")
        _write(self.root, "/sys/devices/system/cpu/cpuidle/current_driver", "apple_idle\n")
        _write(self.root, "/sys/devices/system/cpu/cpu0/cpuidle/state0/name", "WFI\n")
        _write(self.root, "/sys/devices/system/cpu/cpu0/cpuidle/state0/usage", "100\n")
        _write(self.root, "/sys/devices/system/cpu/cpu0/cpuidle/state0/time", "5000\n")
        _write(self.root, "/sys/devices/system/cpu/cpu0/cpuidle/state1/name", "cpu-sleep\n")
        _write(self.root, "/sys/devices/system/cpu/cpu0/cpuidle/state1/usage", "420\n")
        _write(self.root, "/sys/devices/system/cpu/cpu0/cpuidle/state1/time", "900000\n")
        os.makedirs(os.path.join(self.root, "sys/bus/event_source/devices/apple_t6050_pmu"))
        _write(
            self.root,
            "/proc/cpuinfo",
            "processor\t: 0\nFeatures\t: fp asimd aes mte mtefar sme sme2\n",
        )
        _write(self.root, "/proc/sys/abi/sme_default_vector_length", "64\n")

    def tearDown(self):
        sysfs.ROOT = self._old_root
        self._tmp.cleanup()

    def test_cpu_full_pass_with_sme_and_mte(self):
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        doc = suite.run_suites(m, names=["cpu"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        for cid in ("cpufreq", "cpuidle", "perf-pmu", "sme", "mte", "cpu-info"):
            self.assertEqual(doc["cells"][cid]["hv_state"], "working", cid)

    def test_cpu_without_sme_mte_skips_cleanly(self):
        _write(self.root, "/proc/cpuinfo", "processor\t: 0\nFeatures\t: fp asimd aes pmull\n")
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        doc = suite.run_suites(m, names=["cpu"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        self.assertEqual(doc["cells"]["sme"]["hv_state"], "untested")
        self.assertEqual(doc["cells"]["mte"]["hv_state"], "untested")
        self.assertEqual(doc["cells"]["cpufreq"]["hv_state"], "working")

    def test_cpu_missing_pmu_and_cpufreq_fails(self):
        os.rmdir(os.path.join(self.root, "sys/bus/event_source/devices/apple_t6050_pmu"))
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        doc = suite.run_suites(m, names=["cpu"], redactor=red)
        self.assertEqual(doc["result"], "fail")
        self.assertEqual(doc["cells"]["perf-pmu"]["hv_state"], "broken")


if __name__ == "__main__":
    unittest.main()
