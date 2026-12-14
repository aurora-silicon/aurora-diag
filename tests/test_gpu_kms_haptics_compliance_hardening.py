# SPDX-License-Identifier: MIT
"""Hardening tests for gpu, kms, haptics, and compliance collectors."""

import json
import os
import struct
import sys
import tempfile
import unittest
from unittest import mock

from aurora_diag import compliance, control, gpu, haptics, kms, sysfs


class GpuHardeningTests(unittest.TestCase):
    def test_num_rejects_non_finite_floats(self):
        for bad in ("nan", "NaN", "inf", "-inf", "Infinity"):
            self.assertEqual(gpu._num(bad), bad)
        self.assertEqual(gpu._num("42"), 42)
        self.assertEqual(gpu._num("0x10"), 16)
        self.assertAlmostEqual(gpu._num("3.5"), 3.5)

    def test_run_handles_non_utf8_subprocess_output(self):
        rc, out, err = gpu._run(
            [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'\\xff\\xfeok\\n')"]
        )
        self.assertEqual(rc, 0)
        self.assertIn("ok", out)
        self.assertEqual(err, "")

    def test_utilisation_rejects_bool_and_malformed_resample(self):
        gpu._busy.clear()
        dev = {"path": "/sys/devices/fake-gpu"}
        self.assertIsNone(gpu.utilisation(dev, {"busy_ns": True}))
        with mock.patch("aurora_diag.gpu.time.sleep"), \
             mock.patch("aurora_diag.gpu.sysfs.read", return_value="busy_ns invalid\n"):
            self.assertIsNone(gpu.utilisation(dev, {"busy_ns": 1000}))
            self.assertNotIn(dev["path"], gpu._busy)

    def test_profile_summary_handles_malformed_shapes(self):
        with self.assertRaises(ValueError):
            gpu._profile_summary(["not", "a", "dict"])
        out = gpu._profile_summary({"capabilities": None})
        self.assertEqual(out["extension_count"], 0)
        self.assertEqual(out["features_total"], 0)
        out2 = gpu._profile_summary({"capabilities": {"device": {"properties": None, "features": "bad", "extensions": None}}})
        self.assertEqual(out2["extension_count"], 0)
        self.assertEqual(out2["limits"], {})

    def test_mesa_skips_malformed_icd_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            icd_dir = os.path.join(tmp, "usr", "share", "vulkan", "icd.d")
            os.makedirs(icd_dir)
            with open(os.path.join(icd_dir, "a_list.json"), "w") as f:
                json.dump(["not", "an", "object"], f)
            with open(os.path.join(icd_dir, "b_null_icd.json"), "w") as f:
                json.dump({"ICD": None}, f)
            with open(os.path.join(icd_dir, "c_null_lib.json"), "w") as f:
                json.dump({"ICD": {"library_path": None, "api_version": "1.3.0"}}, f)
            with open(os.path.join(icd_dir, "d_valid.json"), "w") as f:
                json.dump({"ICD": {"library_path": "libvulkan_honeykrisp.so", "api_version": "1.4.0"}}, f)
            old_root = sysfs.ROOT
            try:
                sysfs.ROOT = tmp
                with mock.patch("aurora_diag.gpu.glob.glob", wraps=gpu.glob.glob) as _:
                    res = gpu.mesa()
            finally:
                sysfs.ROOT = old_root
            libs = [i["library"] for i in res["vulkan_icds"]]
            self.assertIn("libvulkan_honeykrisp.so", libs)


class KmsHardeningTests(unittest.TestCase):
    def _write_fdt(self, tmp, blob):
        p = os.path.join(tmp, "sys", "firmware")
        os.makedirs(p, exist_ok=True)
        with open(os.path.join(p, "fdt"), "wb") as f:
            f.write(blob)

    def test_fdt_node_order_rejects_oob_offsets_and_truncated_tokens(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_root = sysfs.ROOT
            sysfs.ROOT = tmp
            try:
                # 1. Header claims struct block starts past EOF.
                hdr_oob = struct.pack(">10I", 0xd00dfeed, 64, 1024, 64, 40, 17, 16, 0, 0, 16)
                self._write_fdt(tmp, hdr_oob)
                self.assertIsNone(kms.fdt_node_order())

                # 2. FDT_BEGIN_NODE without NUL terminator inside struct block.
                hdr_nonul = struct.pack(">10I", 0xd00dfeed, 48, 40, 48, 40, 17, 16, 0, 0, 8)
                self._write_fdt(tmp, hdr_nonul + struct.pack(">I", 1) + b"abcd")
                self.assertIsNone(kms.fdt_node_order())

                # 3. Truncated FDT_PROP (only 4 bytes left, needs 8-byte header).
                hdr_prop = struct.pack(">10I", 0xd00dfeed, 48, 40, 48, 40, 17, 16, 0, 0, 8)
                self._write_fdt(tmp, hdr_prop + struct.pack(">II", 3, 4))
                self.assertIsNone(kms.fdt_node_order())

                # 4. Valid minimal FDT still parses cleanly.
                struct_blk = struct.pack(">I", 1) + b"\x00\x00\x00\x00" + struct.pack(">I", 1) + b"soc\x00" + struct.pack(">III", 2, 2, 9)
                hdr_ok = struct.pack(">10I", 0xd00dfeed, 40 + len(struct_blk), 40, 40 + len(struct_blk), 40, 17, 16, 0, 0, len(struct_blk))
                self._write_fdt(tmp, hdr_ok + struct_blk)
                self.assertEqual(kms.fdt_node_order(), ["/", "/soc"])
            finally:
                sysfs.ROOT = old_root

    def test_prop_info_second_ioctl_error_does_not_fabricate_zeros(self):
        card = kms.Card.__new__(kms.Card)
        card._props = {}
        first_prop = kms.Property(prop_id=7, flags=kms.PROP_ENUM, name=b"Colorspace",
                                  count_values=0, count_enum_blobs=2)
        calls = [0]

        def fake_ioctl(req, st):
            calls[0] += 1
            if calls[0] == 1:
                return first_prop
            raise OSError("EIO")

        card._ioctl = fake_ioctl
        info = card.prop_info(7)
        self.assertEqual(info["enum"], {})

    def test_blob_rejects_oversized_and_clamps_returned_length(self):
        card = kms.Card.__new__(kms.Card)
        card._ioctl = lambda req, st: kms.Blob(blob_id=1, length=32 * 1024 * 1024)
        with self.assertRaises(OSError):
            card.blob(1)

        calls = [0]

        def shrink_ioctl(req, st):
            calls[0] += 1
            if calls[0] == 1:
                return kms.Blob(blob_id=2, length=8)
            return kms.Blob(blob_id=2, length=3, data=st.data)

        card._ioctl = shrink_ioctl
        self.assertEqual(len(card.blob(2)), 3)


class HapticsHardeningTests(unittest.TestCase):
    def test_status_handles_short_feature_report(self):
        with mock.patch("aurora_diag.haptics.find_actuator", return_value=("/dev/hidraw0", "Apple Actuator")), \
             mock.patch("aurora_diag.haptics.get_report", return_value=b"\x22"):
            st = haptics.status(mock.Mock())
            self.assertTrue(st["supported"])
            self.assertIn("error", st)

    def test_get_report_rejects_negative_ioctl_and_bad_size(self):
        with self.assertRaises(ValueError):
            haptics.get_report("/dev/hidraw0", haptics.PRESS, size=0)
        with mock.patch("aurora_diag.haptics.os.open", return_value=99), \
             mock.patch("aurora_diag.haptics.os.close"), \
             mock.patch("aurora_diag.haptics.fcntl.ioctl", return_value=-1):
            with self.assertRaises(OSError):
                haptics.get_report("/dev/hidraw0", haptics.PRESS, size=8)

    def test_set_strength_rejects_bool_float_non_int_and_short_report(self):
        good_st = {"supported": True, "device": "/dev/hidraw0", "name": "Apple Actuator",
                   "press": 35, "release": 20}
        with mock.patch("aurora_diag.haptics.status", return_value=good_st), \
             mock.patch("aurora_diag.haptics.control.refusal", return_value=None):
            with mock.patch("aurora_diag.haptics.get_report") as mget:
                for bad in (True, False, "abc", 1.5, float("nan"), 0, 256):
                    with self.assertRaises(control.Refused, msg=f"bad={bad!r}"):
                        haptics.set_strength(mock.Mock(), bad, None, dry_run=True)
                mget.assert_not_called()

            with mock.patch("aurora_diag.haptics.get_report", return_value=b"\x22\x00"):
                with self.assertRaises(control.Refused):
                    haptics.set_strength(mock.Mock(), 35, None, dry_run=True)


class ComplianceHardeningTests(unittest.TestCase):
    def test_gl_context_rejects_nan_bool_and_string_limits(self):
        limits = dict(compliance.GL46_MIN)
        limits["MAX_TEXTURE_LOD_BIAS"] = float("nan")
        limits["MAX_SAMPLES"] = True
        limits["MAX_TEXTURE_SIZE"] = "16384"
        res = compliance.gl_context({"version": "4.6 (Core Profile)", "limits": limits}, es=False)
        joined = "\n".join(res["missing"])
        self.assertIn("MAX_TEXTURE_LOD_BIAS", joined)
        self.assertIn("MAX_SAMPLES", joined)
        self.assertIn("MAX_TEXTURE_SIZE", joined)

    def test_non_string_versions_and_malformed_containers_do_not_crash(self):
        vk = compliance.vulkan_device({"apiVersion": 14, "feature_values": "bad"})
        self.assertEqual(vk["required_checked"], 0)
        gl = compliance.gl_context({"version": 46, "limits": None})
        self.assertEqual(gl["checked"], 0)
        out = compliance.summary(
            {"devices": ["bad", {"deviceName": "AGX", "deviceType": 123, "apiVersion": "1.3.0"}]},
            {"gl_core": "bad"},
        )
        self.assertIn("vulkan:AGX", out)
        self.assertNotIn("gl:gl_core", out)


if __name__ == "__main__":
    unittest.main()
