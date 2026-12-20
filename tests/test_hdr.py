# SPDX-License-Identifier: MIT
"""Read-only HDR evidence across DRM, the Wayland session and Vulkan."""

import json
import os
import subprocess
import unittest
from unittest import mock

from aurora_diag import display, gpu, kms, sysfs


class DisplayColorTests(unittest.TestCase):
    def test_per_card_properties_without_raw_edid(self):
        rows = [{"name": n} for n in ("card0-DP-1", "card0-eDP-1", "card1-DP-1")]
        props = {"Colorspace": {"value": "BT2020_RGB"}, "max bpc": {"value": 10, "range": [8, 12]},
                 "HDR_OUTPUT_METADATA": {"value": 0}, "EDID": {"value": 71}}
        state = {"connectors": [
            {"name": "DP-1", "props": props, "edid_blob": b"private"},
            {"name": "eDP-1", "props": {"HDR_OUTPUT_METADATA": {"value": 3},
                                        "PQ_REFERENCE_LUMINANCE": {"value": 100}},
             "hdr_output_metadata": {"eotf": "PQ (ST 2084)"}}]}
        with mock.patch.object(display, "connectors", return_value=rows), \
             mock.patch.object(kms, "card_state", side_effect=[state, {"error": "denied"}]) as read:
            dp, panel, other = display.status_connectors()
        self.assertEqual(read.call_args_list, [mock.call("/dev/dri/card0"), mock.call("/dev/dri/card1")])
        self.assertNotIn("EDID", json.dumps(rows))
        self.assertEqual(dp["color_properties"]["max bpc"]["range"], [8, 12])
        self.assertEqual(dp["color_properties"]["HDR_OUTPUT_METADATA"]["value"], 0)
        self.assertIsNone(dp["hdr_output_metadata"])
        self.assertEqual(panel["hdr_output_metadata"]["eotf"], "PQ (ST 2084)")
        self.assertEqual(panel["color_properties"]["PQ_REFERENCE_LUMINANCE"]["value"], 100)
        self.assertEqual(other["kms_error"], "denied")

    @mock.patch.object(sysfs, "ROOT", "/")
    @mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-1"})
    @mock.patch.object(subprocess, "run")
    def test_registry_versions_only(self, run):
        output = ("interface: 'wl_output', version:  4, name: 12\n"
                  "        description: private wp_color_manager_v1\n"
                  "interface: 'wp_color_manager_v1',   version:  2, name: 42\n")
        run.return_value = subprocess.CompletedProcess([], 0, output)
        self.assertEqual(display.wayland_color(), {"wp_color_manager_v1": 2, "xx_color_manager_v4": 0})
        run.return_value = subprocess.CompletedProcess([], 0, output.replace("wp_color_manager_v1", "xx_color_manager_v4"))
        self.assertEqual(display.wayland_color(), {"wp_color_manager_v1": 0, "xx_color_manager_v4": 2})

    @mock.patch.object(sysfs, "ROOT", "/")
    @mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": ""})
    @mock.patch.object(subprocess, "run")
    def test_missing_session_and_failed_registry_are_unknown(self, run):
        self.assertIn("error", display.wayland_color())
        run.assert_not_called()
        os.environ["WAYLAND_DISPLAY"] = "wayland-1"
        run.side_effect = [FileNotFoundError(), subprocess.TimeoutExpired("wayland-info", 3),
                           subprocess.CompletedProcess([], 1, "interface: 'wl_output', version: 1"),
                           subprocess.CompletedProcess([], 0, "unexpected")]
        for _ in range(4):
            self.assertIn("error", display.wayland_color())


class VulkanColorTests(unittest.TestCase):
    def test_instance_only_and_truncated_summary(self):
        summary = ("Instance Extensions: count = 1\n==============================\n"
                   "    VK_EXT_swapchain_colorspace   : extension revision 4\n")
        self.assertIs(gpu._swapchain_colorspace(summary), True)
        layers = "Layers: count = 1\n    VK_EXT_swapchain_colorspace : extension revision 4\n"
        self.assertIs(gpu._swapchain_colorspace(summary.replace("swapchain_colorspace", "other") + layers), False)
        self.assertIsNone(gpu._swapchain_colorspace(summary.replace("count = 1", "count = 2")))
        self.assertIsNone(gpu._swapchain_colorspace("Devices:\n"))

    def test_metadata_is_per_device_and_unknown_without_profile(self):
        for extensions, expected in (({"VK_EXT_hdr_metadata": 3}, True), ({"VK_KHR_swapchain": 1}, False),
                                     (None, None)):
            profile = {"capabilities": {"device": {"extensions": extensions}}}
            self.assertIs(gpu._profile_summary(profile)["VK_EXT_hdr_metadata"], expected)
