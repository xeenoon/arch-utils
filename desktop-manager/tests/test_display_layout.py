"""Display editor transactions with synthetic Sway data and isolated config files."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, patch

from control_center import display_layout as layout
from control_center import displays


class LayoutTests(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "outputs"
        self.enterContext(patch.object(displays, "OUTPUTS", self.path))
        self.sway = self.enterContext(patch.object(displays, "sway"))
        self.connected = self.enterContext(patch.object(displays, "connected"))
        mode = {"width": 1920, "height": 1080, "refresh": 59940}
        self.outputs = [
            {
                "name": name,
                "active": True,
                "current_mode": mode,
                "modes": [mode, dict(mode, refresh=120000)],
                "scale": 1.0,
                "transform": "normal",
                "rect": {"x": x, "y": 0},
            }
            for name, x in [("DP-1", 0), ("DP-2", 1920)]
        ]
        self.before = layout.state(self.outputs)
        self.after = deepcopy(self.before)
        self.after["DP-1"].update(transform="90", x=840, mode=[1920, 1080, 120000])
        self.live = deepcopy(self.outputs)
        self.live[0].update(
            transform="90", rect={"x": 840, "y": 0}, current_mode=self.live[0]["modes"][1]
        )
        self.connected.side_effect = [self.outputs, self.live, self.live, self.live]

    def test_alternating_scale_and_layout_edits_preserve_the_latest_position(self):
        displays.save_scale("DP-1", 1.25, " pos -1024 0")
        displays.save_overrides({"DP-1": {"scale": "scale 1.5"}})
        self.assertIn('output "DP-1" pos -1024 0', self.path.read_text())
        displays.save_overrides({"DP-1": {"pos": "pos -800 0"}})
        displays.save_scale("DP-1", 1.25, " pos -900 0")
        saved = self.path.read_text()
        self.assertEqual(saved.count(" pos "), 1)
        self.assertIn("pos -900 0", saved)

    def test_snap_and_transform_at_mixed_scales(self):
        screen = dict(self.after["DP-1"], scale=1.5, x=1160, y=12)
        rect = layout.rectangle(screen)
        self.assertEqual((rect["width"], rect["height"]), (720, 1280))
        self.assertEqual(layout.snap(rect, [layout.rectangle(self.after["DP-2"])]), (1200, 0))

    def test_only_confirmed_fields_persist_and_custom_settings_survive(self):
        custom = (
            '# hand written\noutput "DP-1" {\n    adaptive_sync on\n    scale_filter linear\n}\n'
        )
        self.path.write_text(custom)
        self.assertTrue(displays.preview_layout(self.before, self.after, lambda: True))
        self.sway.assert_called_once_with(
            'output "DP-1" mode 1920x1080@120Hz transform 90 pos 840 0'
        )
        saved = self.path.read_text()
        self.assertTrue(saved.startswith(custom))
        self.assertNotIn("DP-2", saved)
        self.assertIn('output "DP-1" mode 1920x1080@120Hz', saved)
        displays.save_overrides({"DP-1": {"mode": "mode 1920x1080@59.94Hz"}})
        self.assertNotIn("120Hz", self.path.read_text())
        self.assertIn("transform 90", self.path.read_text())

    def test_expired_preview_restores_original_refresh_orientation_and_position(self):
        self.assertFalse(displays.preview_layout(self.before, self.after, lambda: False))
        self.assertEqual(
            self.sway.call_args_list[-2:],
            [
                call('output "DP-1" mode 1920x1080@59.94Hz transform normal'),
                call('output "DP-1" pos 0 0; output "DP-2" pos 1920 0'),
            ],
        )
        self.assertFalse(self.path.exists())

    def test_partial_sway_failure_rolls_back(self):
        self.sway.side_effect = [RuntimeError("mode rejected"), None, None]
        with self.assertRaisesRegex(RuntimeError, "rejected"):
            displays.preview_layout(self.before, self.after, Mock())
        self.assertEqual(self.sway.call_count, 3)
        self.assertFalse(self.path.exists())

    def test_partial_apply_and_automatic_neighbour_move_restore_real_state(self):
        actual = deepcopy(self.outputs)
        self.connected.side_effect = lambda: deepcopy(actual)

        def compositor(command):
            if "120Hz" in command:
                actual[0]["current_mode"] = actual[0]["modes"][1]
                actual[1]["rect"]["x"] = 1080
                raise RuntimeError("orientation rejected")
            if "59.94Hz" in command:
                actual[0]["current_mode"] = actual[0]["modes"][0]
                actual[1]["rect"]["x"] = 1000
            if 'output "DP-2" pos 1920 0' in command:
                actual[1]["rect"]["x"] = 1920

        self.sway.side_effect = compositor
        with self.assertRaisesRegex(RuntimeError, "orientation rejected"):
            displays.preview_layout(self.before, self.after, Mock())
        self.assertEqual(layout.state(actual), self.before)

    def test_rollback_query_failure_still_restores_positions_and_mode(self):
        self.connected.side_effect = [self.outputs, self.live, RuntimeError("query failed")]
        displays.preview_layout(self.before, self.after, lambda: False)
        self.assertIn("59.94Hz", self.sway.call_args_list[-2].args[0])
        self.assertIn('output "DP-2" pos 1920 0', self.sway.call_args.args[0])

    def test_timeout_preserves_external_changes_on_other_outputs(self):
        external = deepcopy(self.live)
        external[1].update(scale=1.25, rect={"x": 2400, "y": 100})
        self.connected.side_effect = [self.outputs, self.live, external]
        self.assertFalse(displays.preview_layout(self.before, self.after, lambda: False))
        self.assertEqual(
            self.sway.call_args_list[-2:],
            [
                call('output "DP-1" mode 1920x1080@59.94Hz transform normal'),
                call('output "DP-1" pos 0 0; output "DP-2" pos 2400 100'),
            ],
        )
        self.assertFalse(self.path.exists())

    def test_timeout_leaves_an_externally_edited_preview_output_alone(self):
        external = deepcopy(self.live)
        external[0]["scale"] = 1.25
        self.connected.side_effect = [self.outputs, self.live, external]
        self.assertFalse(displays.preview_layout(self.before, self.after, lambda: False))
        self.sway.assert_called_once()
        self.assertFalse(self.path.exists())

    def test_keep_does_not_undo_known_external_changes_when_rollback_query_fails(self):
        external = deepcopy(self.live)
        external[0]["scale"] = 1.25
        self.connected.side_effect = [self.outputs, self.live, external, RuntimeError("query failed")]
        with self.assertRaisesRegex(RuntimeError, "changed during the preview"):
            displays.preview_layout(self.before, self.after, lambda: True)
        self.sway.assert_called_once()
        self.assertFalse(self.path.exists())

    def test_scale_rounding_tolerance_does_not_mask_mode_or_position_changes(self):
        actual = deepcopy(self.after)
        actual["DP-1"]["scale"] += 0.003
        self.assertTrue(layout.matches(self.after, actual))
        actual["DP-1"]["scale"] += 0.01
        self.assertFalse(layout.matches(self.after, actual))
        actual = deepcopy(self.after)
        actual["DP-1"]["x"] += 1
        self.assertFalse(layout.matches(self.after, actual))

    def test_save_error_rolls_back(self):
        with (
            patch.object(displays, "write_atomic", side_effect=OSError("full")),
            self.assertRaises(OSError),
        ):
            displays.preview_layout(self.before, self.after, lambda: True)
        self.assertEqual(self.sway.call_count, 3)

    def test_invalid_edits_do_not_reach_sway(self):
        for value in [
            {"scale": 0},
            {"x": True},
            {"x": 5000.5},
            {"transform": "normal; exit"},
            {"mode": [1920, 1080, 144000]},
            {"x": 1500},
        ]:
            after = deepcopy(self.after)
            after["DP-1"].update(value)
            with self.subTest(value=value), self.assertRaises(ValueError):
                layout.validate(self.outputs, after)
        for item in self.after.values():
            item["active"] = False
        with self.assertRaisesRegex(ValueError, "one display"):
            displays.preview_layout(self.before, self.after, Mock())
        self.sway.assert_not_called()

    def test_replacement_must_be_online_before_disabling(self):
        self.connected.side_effect = [[self.outputs[0]], self.outputs]
        changes = {"DP-1": {"active": "disable"}, "DP-2": {"active": "enable"}}
        with self.assertRaisesRegex(RuntimeError, "replacement"):
            displays.apply_layout(changes)
        self.sway.assert_called_once_with('output "DP-2" enable')
        displays.apply_layout(changes)
        self.assertEqual(
            self.sway.call_args_list[-2:],
            [call('output "DP-2" enable'), call('output "DP-1" disable')],
        )

    def test_hotplug_before_apply_leaves_layout_untouched(self):
        self.connected.side_effect = [self.outputs[:1]]
        with self.assertRaisesRegex(ValueError, "changed"):
            displays.preview_layout(self.before, self.after, Mock())
        self.sway.assert_not_called()
