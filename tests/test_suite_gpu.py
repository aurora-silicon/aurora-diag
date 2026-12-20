# SPDX-License-Identifier: MIT
"""Fixture tests for `aurora-diag suite gpu`."""

import os
import tempfile
import unittest
from unittest import mock

from aurora_diag import gates, gpu as gpu_mod, privacy, sections, suite, sysfs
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
        _write(self.root, "/dev/dri/renderD128", "")

    def tearDown(self):
        sysfs.ROOT = self._old_root
        self._tmp.cleanup()

    def test_clients_without_a_driver_do_not_match(self):
        dev = {"path": "/sys/devices/gpu", "driver": "drm_aurora"}
        self.assertFalse(gpu_mod.matches_client(dev, None))
        self.assertFalse(gpu_mod.matches_client({"driver": ""}, ""))
        clients = [{"drm-engine-render": "100 ns"}, {"drm-driver": "", "drm-engine-render": "200 ns"}]
        with mock.patch.object(gpu_mod, "fdinfo_clients", return_value=clients):
            sample = gates._gpu_sample(dev)
        self.assertEqual(sample["client_count"], 0)
        self.assertEqual(sample["total_engine_ns"], 0)

    def test_drm_aurora_with_an_external_gpu_first(self):
        dev = "/sys/devices/platform/drm_aurora"
        for n, drv in (("renderD128", "amdgpu"), ("renderD129", "drm_aurora")):
            path = "/sys/devices/platform/" + drv
            os.makedirs(sysfs.root(path))
            os.symlink("/sys/bus/platform/drivers/" + drv, sysfs.root(path + "/driver"))
            os.makedirs(sysfs.root("/sys/class/drm/" + n))
            os.symlink(sysfs.root(path), sysfs.root("/sys/class/drm/" + n + "/device"))
        _write(self.root, "/dev/dri/renderD129", "")
        _write(self.root, dev + "/gpu_memory", "limit 8388608\nuser_committed 4194304\nuser_unreclaimable 0\n")
        _write(self.root, dev + "/agx_stats", "utilisation_status valid\nutil_device_percent 37\npstate_status valid\n"
               "pstate 2\nachieved_frequency_hz 444000000\nbusy_ns 1234\nutilisation_samples 12\n")
        _write(self.root, "/proc/123/comm", "renderer")
        _write(self.root, "/proc/123/fdinfo/7", "drm-driver: aurora-agx\ndrm-client-id: 3\ndrm-engine-render: 150 ns\n")
        _write(self.root, "/proc/124/fdinfo/6", "drm-driver: amdgpu\ndrm-client-id: 1\ndrm-engine-render: 700 ns\n")
        _write(self.root, "/usr/lib64/libvulkan_aurora.so", "")
        _write(self.root, "/run/opengl-driver/lib/dri/aurora-agx_drv_video.so", "")
        with mock.patch.object(gates, "_dmesg_fresh", return_value=[]):
            doc = gpu_suite.run(Machine(), {"no_api": True})
        by = {r["name"]: r for r in doc["checks"]}
        self.assertEqual(doc["cells"]["gpu"]["status"], "pass")
        self.assertIn("drm_aurora (/dev/dri/renderD129)", doc["cells"]["gpu"]["summary"])
        self.assertIn("37% busy", by["gpu.agx_stats"]["reason"])
        self.assertIn("busy_ns 1234", by["gpu.agx_stats"]["reason"])
        self.assertIn("user_committed 4.0 MiB", by["gpu.gpu_memory"]["reason"])
        self.assertIn("user_unreclaimable 0.0 MiB", by["gpu.gpu_memory"]["reason"])
        self.assertEqual(by["gpu.library.vulkan"]["reason"], "libvulkan_aurora.so")
        self.assertEqual(by["gpu.library.vaapi"]["reason"], "aurora-agx_drv_video.so")
        self.assertEqual(gates._gpu_sample(gpu_mod.gpus()[1])["total_engine_ns"], 150)
        readings = {r["id"]: r["value"] for r in gpu_mod.readings()}
        self.assertIn("gpu.drm_aurora.client.renderer-123", readings)
        self.assertIn("4 MiB committed", sections.gpu()["headline"])

    def test_agx_missing_unreadable_and_stale(self):
        dev = {"path": "/sys/devices/gpu", "driver": "drm_aurora", "render_node": "/dev/dri/renderD129"}

        def checks():
            return {name: (level, reason) for name, level, reason in gpu_mod.agx_checks(dev)}

        self.assertEqual(checks()["render_node"][0], "fail")
        self.assertEqual(checks()["agx_stats"][0], "warn")
        for drv in ("aurora", "asahi-g14"):
            self.assertEqual(list(gpu_mod.agx_checks(dict(dev, driver=drv)))[-1][1], "skip")
        _write(self.root, dev["path"] + "/gpu_memory", "user_committed invalid")
        _write(self.root, dev["path"] + "/agx_stats", "utilisation_status stale\nbusy_ns stale")
        self.assertEqual(checks()["gpu_memory"][0], "warn")
        self.assertEqual(checks()["agx_stats"], ("pass", "utilisation stale"))
        _write(self.root, dev["path"] + "/agx_stats", "utilisation_status valid\nutil_device_percent 101")
        self.assertEqual(checks()["agx_stats"][0], "warn")
        with mock.patch.object(sysfs, "read_timeout", return_value=None):
            self.assertIn("unreadable", checks()["agx_stats"][1])

    def test_gpu_pass_with_gpubench_smoke(self):
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        fake_gpus = [{"device": "card0", "driver": "aurora", "render_node": "/dev/dri/renderD128", "path": "/sys/class/drm/card0"}]
        fake_vk = {"devices": [{"deviceName": "Apple M4 Pro", "deviceType": "PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU",
                                "driverName": "Borealis", "apiVersion": "1.4.305", "conformanceVersion": "1.4.1.0"}]}
        fake_vk["devices"].insert(0, {"deviceName": "external GPU", "driverName": "other"})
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
        self.assertIn("VK 1.4.305", doc["cells"]["gpu"]["summary"])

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
