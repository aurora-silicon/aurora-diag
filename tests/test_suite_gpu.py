# SPDX-License-Identifier: MIT
"""Fixture tests for `aurora-diag suite gpu`."""

import os
import tempfile
import unittest
from unittest import mock

from aurora_diag import gates, gpu as gpu_mod, privacy, suite, sysfs
from aurora_diag.machine import Machine
from aurora_diag.suites import gpu as gpu_suite


def _write(root, rel, content):
    path = os.path.join(root, rel.lstrip("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb" if isinstance(content, bytes) else "w") as f:
        f.write(content)


class SuiteGpuTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self._old_root = sysfs.ROOT
        sysfs.ROOT = self.root
        _write(self.root, "/proc/device-tree/compatible", b"apple,j616s\x00apple,t6040\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple MacBook Pro (16-inch, M4 Pro)\x00")

    def tearDown(self):
        sysfs.ROOT = self._old_root
        self._tmp.cleanup()

    def test_gpu_pass_with_gpubench_smoke(self):
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        fake_gpus = [{"device": "card0", "driver": "aurora", "render_node": "/dev/dri/renderD128", "path": "/sys/class/drm/card0"}]
        fake_vk = {"devices": [{"deviceName": "Apple M4 Pro", "deviceType": "PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU",
                                "driverName": "Borealis", "apiVersion": "1.4.305", "conformanceVersion": "1.4.1.0"}]}
        fake_gl = {
            "gl_core": {"version": "4.6", "renderer": "Apple M4 Pro", "path": "native"},
            "gles": {"version": "3.2", "renderer": "Apple M4 Pro", "path": "native"},
        }
        with mock.patch.object(gpu_mod, "gpus", return_value=fake_gpus), \
             mock.patch.object(gpu_mod, "opp_table_hz", return_value=[396_000_000, 1_578_000_000]), \
             mock.patch.object(gpu_mod, "vulkan", return_value=fake_vk), \
             mock.patch.object(gpu_mod, "gl", return_value=fake_gl), \
             mock.patch.object(gpu_suite, "_find_gpubench", return_value=("gpubench-vk", "/usr/bin/gpubench-vk")), \
             mock.patch.object(suite, "run_cmd", return_value=(0, "PASS\n", "", None)), \
             mock.patch.object(gates, "_dmesg_fresh", return_value=[]):
            doc = suite.run_suites(m, names=["gpu"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        self.assertEqual(doc["cells"]["gpu"]["hv_state"], "working")
        self.assertFalse(doc["cells"]["gpu"]["passive"])

    def test_gpu_zink_over_borealis_passes(self):
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        fake_gpus = [{"device": "card0", "driver": "aurora", "render_node": "/dev/dri/renderD128", "path": "/sys/class/drm/card0"}]
        fake_vk = {"devices": [{"deviceName": "Apple A18 Pro", "deviceType": "PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU",
                                "driverName": "Borealis", "apiVersion": "1.4.363", "conformanceVersion": "1.4.1.0"}]}
        fake_gl = {
            "gl_core": {"version": "4.6", "renderer": "zink Vulkan 1.4(Apple A18 Pro (AURORA_BOREALIS))", "path": "zink"},
            "gles": {"version": "3.2", "renderer": "zink Vulkan 1.4(Apple A18 Pro (AURORA_BOREALIS))", "path": "zink"},
        }
        with mock.patch.object(gpu_mod, "gpus", return_value=fake_gpus), \
             mock.patch.object(gpu_mod, "opp_table_hz", return_value=[338_000_000, 1_470_000_000]), \
             mock.patch.object(gpu_mod, "vulkan", return_value=fake_vk), \
             mock.patch.object(gpu_mod, "gl", return_value=fake_gl), \
             mock.patch.object(gpu_suite, "_find_gpubench", return_value=("gpubench-vk", "/usr/bin/gpubench-vk")), \
             mock.patch.object(suite, "run_cmd", return_value=(0, "PASS\n", "", None)), \
             mock.patch.object(gates, "_dmesg_fresh", return_value=[]):
            doc = suite.run_suites(m, names=["gpu"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        by = {c["name"]: c for c in doc["suites"]["gpu"]["checks"]}
        self.assertEqual(by["gpu.gl"]["level"], "pass")

    def test_gpu_no_render_device_fails(self):
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        with mock.patch.object(gpu_mod, "gpus", return_value=[]), \
             mock.patch.object(gates, "_dmesg_fresh", return_value=[]):
            doc = suite.run_suites(m, names=["gpu"], redactor=red)
        self.assertEqual(doc["result"], "fail")
        self.assertEqual(doc["cells"]["gpu"]["hv_state"], "broken")


if __name__ == "__main__":
    unittest.main()
