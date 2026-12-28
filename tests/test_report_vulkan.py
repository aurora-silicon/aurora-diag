# SPDX-License-Identifier: MIT
"""Vulkan versions and IP addresses in redacted documents."""

import json
import unittest

from aurora_diag import compliance, gpu, privacy, report, telemetry


API = "1.4.363"
VERSION = "1.4.6.2"
# The conformance test suite can be newer or older than the device API.
VERSIONS = ((API, VERSION, True), ("1.3.0", VERSION, True), (API, "1.3.8.0", True), (API, "0.0.0.0", False))


def device(version=VERSION, api=API):
    _, devices = gpu._parse_summary(
        "Vulkan Instance Version: 1.4.363\nDevices:\n========\nGPU0:\n"
        "    deviceName = Fixture 0\n    deviceType = INTEGRATED_GPU\n"
        "    driverName = Synthetic\n    driverInfo = peer 192.0.2.23\n"
        "    apiVersion = %s\n    conformanceVersion = %s\n" % (api, version))
    return devices[0]


def document(*devices):
    vk = {"instance_version": API, "devices": list(devices)}
    return {"tool": "aurora-diag", "version": "0.6.0", "vulkan": vk, "compliance": compliance.summary(vk, {})}


def status(dev):
    row = {k: dev.get(k) for k in ("deviceName", "driverName", "driverInfo", "apiVersion", "conformanceVersion")}
    return {"schema": "aurora-diag/status", "version": 1, "apis": {"vulkan": {"instance": API, "devices": [row]}}}


class VulkanVersions(unittest.TestCase):
    def test_profile_limits_are_not_device_or_compliance_rows(self):
        limits = {"other": {"deviceName": "Fixture", "apiVersion": API, "conformanceVersion": VERSION},
                  "unrelated": {"api": API, "conformance_submitted": False, "conformance": VERSION}}
        cv = {"major": 1, "minor": 4, "subminor": 6, "patch": 2}
        props = {"VkPhysicalDeviceVulkan12Properties": {"conformanceVersion": cv},
                 "VkPhysicalDeviceProperties": {"limits": limits}}
        dev = device()
        dev.update(gpu._profile_summary({"capabilities": {"device": {"properties": props}}}))
        red = privacy.Redactor()
        doc = document(dev)
        out = report.redact(doc, red)
        row = out["vulkan"]["devices"][0]
        self.assertEqual(row["limits"]["other"]["conformanceVersion"], "<ip>")
        self.assertEqual(row["limits"]["unrelated"]["conformance"], "<ip>")
        self.assertEqual(row["conformanceVersion"], VERSION)
        self.assertEqual(row["conformance"], VERSION)
        self.assertEqual(out["compliance"]["vulkan:Fixture 0"]["conformance"], VERSION)
        self.assertEqual(red.tree(out), out)
        self.assertEqual(red.tree({"nested": doc})["nested"]["vulkan"]["devices"][0]["conformance"], "<ip>")

    def test_summary_fallback(self):
        red = privacy.Redactor()
        for api, version, submitted in VERSIONS:
            out = report.redact(document(device(version, api)), red)
            self.assertEqual(out["vulkan"]["devices"][0]["conformanceVersion"], version)
            row = out["compliance"]["vulkan:Fixture 0"]
            self.assertEqual(row["conformance"], version)
            self.assertIs(row["conformance_submitted"], submitted)

    def test_status_event(self):
        red = privacy.Redactor()
        for api, version, _ in VERSIONS:
            doc = status(device(version, api))
            doc["software"] = {"other": {"deviceName": "Fixture", "apiVersion": API, "conformanceVersion": version}}
            event, encoded = telemetry.build_status_event(doc, redactor=red)
            self.assertEqual(json.loads(encoded), event)
            out = event["data"]
            self.assertEqual(out["software"]["other"]["conformanceVersion"], "<ip>")
            self.assertEqual(out["apis"]["vulkan"]["devices"][0]["conformanceVersion"], version)
            self.assertEqual(out["apis"]["vulkan"]["devices"][0]["driverInfo"], "peer <ip>")
            self.assertEqual(red("peer " + version), "peer <ip>")

    def test_gpu_suite_versions_stay_in_the_gpu_details_only(self):
        dev = device()
        row = {k: dev[k] for k in ("deviceName", "driverName", "apiVersion", "conformanceVersion")}
        rows = [row, dict(row, apiVersion="1.3.0"), dict(row, conformanceVersion="192.0.2.23"), dict(row, extra=True)]
        gpu_suite = {"details": {"vulkan": rows}}
        doc = {"schema": "aurora-diag/suite", "version": 1, "suites": {"gpu": gpu_suite, "other": gpu_suite}}
        out = privacy.Redactor().tree(doc)["suites"]
        self.assertEqual([d["conformanceVersion"] for d in out["gpu"]["details"]["vulkan"]],
                         [VERSION, VERSION, "<ip>", "<ip>"])
        self.assertEqual(out["other"]["details"]["vulkan"][0]["conformanceVersion"], "<ip>")

    def test_invalid_versions_are_still_masked(self):
        red = privacy.Redactor()
        for api, version in (("192.0.2", "192.0.2.23"), ("1.4.4096", VERSION), ("1.1024.0", VERSION),
                             (API, "1.5.6.2"), ("1.04.2", VERSION), (API, "1.4.256.2"), (API, "1.4.06.2"),
                             (API, "1.40.6.2"), (API, "0.0.0.1"), (API, "192.0.2.23")):
            with self.subTest(api=api, version=version):
                dev = device(version, api)
                out = report.redact(document(dev), red)
                self.assertEqual(out["vulkan"]["devices"][0]["conformanceVersion"], "<ip>")
                self.assertEqual(out["compliance"]["vulkan:Fixture 0"]["conformance"], "<ip>")
                self.assertEqual(red.tree(status(dev))["apis"]["vulkan"]["devices"][0]["conformanceVersion"], "<ip>")
                self.assertEqual(red.tree({"other": dev})["other"]["conformanceVersion"], "<ip>")

    def test_last_non_cpu_device_of_that_name_controls_compliance(self):
        first = device()
        second = dict(device("1.3.8.0"), index=1, conformance=VERSION)
        red = privacy.Redactor()
        out = report.redact(document(first, second), red)
        a, b = out["vulkan"]["devices"]
        self.assertEqual(a["conformanceVersion"], VERSION)
        self.assertEqual(b["conformanceVersion"], "<ip>")
        self.assertEqual(b["conformance"], "<ip>")
        self.assertEqual(out["compliance"]["vulkan:Fixture 0"]["conformance"], "<ip>")

        out = report.redact(document(first, dict(second, deviceType="CPU")), red)
        self.assertEqual(out["compliance"]["vulkan:Fixture 0"]["conformance"], VERSION)

    def test_compliance_must_match_the_device_and_flag(self):
        doc = document(device())
        row = doc["compliance"]["vulkan:Fixture 0"]
        doc["compliance"]["gl:other"] = dict(row)
        doc["compliance"]["vulkan:other"] = dict(row)
        for change in ({"conformance_submitted": False}, {"conformance_submitted": 1},
                       {"api": "1.4.0"}, {"conformance": "1.3.8.0"}):
            doc["compliance"]["vulkan:Fixture 0"] = dict(row, **change)
            out = report.redact(doc, privacy.Redactor())
            for check in out["compliance"].values():
                self.assertEqual(check["conformance"], "<ip>")

    def test_version_does_not_override_name_redaction(self):
        out = report.redact(document(device()), privacy.Redactor(ssids=[VERSION]))
        self.assertEqual(out["vulkan"]["devices"][0]["conformanceVersion"], "<ssid>")
        self.assertEqual(out["compliance"]["vulkan:Fixture 0"]["conformance"], "<ssid>")


if __name__ == "__main__":
    unittest.main()
