# SPDX-License-Identifier: MIT
"""Regression tests for gpu_ready() with direct display managers (plasmalogin, greetd)."""

import unittest
from unittest import mock

from aurora_diag import services


def _stanza(unit_id, load="loaded", **extra):
    lines = [f"Id={unit_id}", f"LoadState={load}"]
    for k, v in extra.items():
        lines.append(f"{k}={v}")
    return "\n".join(lines)


def _gpu_ready_unit(**overrides):
    fields = dict(
        UnitFileState="enabled",
        ActiveState="active",
        SubState="exited",
        Result="success",
        Before="plasmalogin.service",
        After="systemd-udevd.service aurora-vendor-firmware.service",
        ExecMainStartTimestampMonotonic="1000000",
        ExecMainExitTimestampMonotonic="1500000",
    )
    fields.update(overrides)
    return _stanza(services.GPU_READY, **fields)


class TestGpuReadyDirectDisplayManagers(unittest.TestCase):
    def _run_with_units(self, unit_map, journal="aurora-gpu-ready: ready\n"):
        def fake_run(cmd, timeout=10):
            if cmd[:2] == ["systemctl", "show"]:
                idx = cmd.index("-p") + 2
                requested = cmd[idx:]
                blocks = [unit_map.get(name, _stanza(name, load="not-found", ExecMainStartTimestampMonotonic="0"))
                          for name in requested]
                return 0, "\n\n".join(blocks) + "\n"
            if cmd[0] == "journalctl":
                return 0, journal
            raise AssertionError(f"unexpected command: {cmd}")

        with mock.patch.object(services, "_run", side_effect=fake_run) as run_mock:
            level, detail = services.gpu_ready()
        return level, detail, run_mock

    def test_queries_direct_display_managers_alongside_alias(self):
        units = {
            services.GPU_READY: _gpu_ready_unit(Before="plasmalogin.service"),
            "plasmalogin.service": _stanza(
                "plasmalogin.service", load="loaded", ActiveState="active",
                UnitFileState="linked", ExecMainStartTimestampMonotonic="1600000",
            ),
        }
        level, detail, run_mock = self._run_with_units(units)
        cmd = run_mock.call_args_list[0].args[0]
        self.assertIn("display-manager.service", cmd)
        self.assertIn("greetd.service", cmd)
        self.assertIn("plasmalogin.service", cmd)
        self.assertEqual(level, "pass")
        self.assertIn("before plasmalogin.service", detail)
        self.assertIn("0.500 s", detail)

    def test_warns_when_plasmalogin_starts_before_gpu_wait_finishes(self):
        units = {
            services.GPU_READY: _gpu_ready_unit(Before="plasmalogin.service"),
            "plasmalogin.service": _stanza(
                "plasmalogin.service", load="loaded", ActiveState="active",
                UnitFileState="linked", ExecMainStartTimestampMonotonic="1200000",
            ),
        }
        level, detail, _ = self._run_with_units(units)
        self.assertEqual(level, "warn")
        self.assertIn("display manager started before GPU wait finished", detail)

    def test_warns_when_greetd_starts_before_gpu_wait_finishes(self):
        units = {
            services.GPU_READY: _gpu_ready_unit(Before="greetd.service"),
            "greetd.service": _stanza(
                "greetd.service", load="loaded", ActiveState="active",
                UnitFileState="enabled", ExecMainStartTimestampMonotonic="1100000",
            ),
        }
        level, detail, _ = self._run_with_units(units)
        self.assertEqual(level, "warn")
        self.assertIn("display manager started before GPU wait finished", detail)

    def test_warns_when_before_only_names_unused_alias_while_plasmalogin_is_active(self):
        units = {
            services.GPU_READY: _gpu_ready_unit(Before="display-manager.service"),
            "plasmalogin.service": _stanza(
                "plasmalogin.service", load="loaded", ActiveState="active",
                UnitFileState="linked", ExecMainStartTimestampMonotonic="1600000",
            ),
        }
        level, detail, _ = self._run_with_units(units)
        self.assertEqual(level, "warn")
        self.assertIn("missing display manager ordering", detail)

    def test_ignores_inactive_disabled_secondary_dm_when_alias_is_active(self):
        units = {
            services.GPU_READY: _gpu_ready_unit(Before="gdm.service"),
            "display-manager.service": _stanza(
                "gdm.service", load="loaded", ActiveState="active",
                UnitFileState="enabled", ExecMainStartTimestampMonotonic="1600000",
            ),
            "greetd.service": _stanza(
                "greetd.service", load="loaded", ActiveState="inactive",
                UnitFileState="disabled", ExecMainStartTimestampMonotonic="0",
            ),
        }
        level, detail, _ = self._run_with_units(units)
        self.assertEqual(level, "pass")
        self.assertIn("before gdm.service", detail)

    def test_alias_pointing_to_plasmalogin_accepts_display_manager_before(self):
        plasmalogin = _stanza(
            "plasmalogin.service", load="loaded", ActiveState="active",
            UnitFileState="enabled", ExecMainStartTimestampMonotonic="1600000",
        )
        units = {
            services.GPU_READY: _gpu_ready_unit(Before="display-manager.service"),
            "display-manager.service": plasmalogin,
            "plasmalogin.service": plasmalogin,
        }
        level, detail, _ = self._run_with_units(units)
        self.assertEqual(level, "pass")
        self.assertIn("before display-manager.service", detail)


if __name__ == "__main__":
    unittest.main()
