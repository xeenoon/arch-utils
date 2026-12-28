"""Scale preview safety, layout and persistence without a running compositor."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, patch

from control_center import displays


class ScaleTests(TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.path = folder / "outputs"
        self.enterContext(patch.object(displays, "OUTPUTS", self.path))
        self.sway = self.enterContext(patch.object(displays, "sway"))
        self.outputs = self.enterContext(patch.object(displays, "active_outputs"))
        self.before = {
            "DP-1": {"scale": 1.5, "rect": {"x": 0, "y": 0, "width": 800, "height": 600}}
        }
        self.after = {"DP-1": {"scale": 1, "rect": {"x": 0, "y": 0, "width": 1200, "height": 900}}}
        self.outputs.side_effect = [self.before.copy(), self.after, self.after]

    def test_revert_on_cancel_timeout_or_closed_window(self):
        self.assertFalse(displays.preview_scale("DP-1", 100, lambda: False))
        self.assertEqual(
            self.sway.call_args_list,
            [call('output "DP-1" scale 1.0'), call('output "DP-1" scale 1.5')],
        )
        self.assertFalse(self.path.exists())

    def test_failed_query_still_attempts_revert(self):
        self.outputs.side_effect = [self.before, self.after, RuntimeError("query failed")]
        displays.preview_scale("DP-1", 100, lambda: False)
        self.sway.assert_called_with('output "DP-1" scale 1.5')

    def test_save_failure_restores_previous_scale(self):
        self.outputs.side_effect = [self.before, self.after, self.after, self.after]
        with (
            patch.object(displays, "write_atomic", side_effect=OSError("full")),
            self.assertRaisesRegex(OSError, "full"),
        ):
            displays.preview_scale("DP-1", 100, lambda: True)
        self.sway.assert_called_with('output "DP-1" scale 1.5')

    def test_keep_preserves_symlink_directives_and_updates_only_own_override(self):
        config = self.path.with_suffix(".conf")
        config.write_text('output "DP-1" {\n    scale 1.5\n    adaptive_sync on\n}\n# custom')
        self.path.symlink_to(config)
        original = config.read_text()
        self.assertTrue(displays.preview_scale("DP-1", 100, lambda: True))
        self.sway.assert_called_once()
        displays.save_scale("DP-2", 1.25, "")
        displays.save_scale("DP-1", 1.75, " pos -100 0")
        self.assertTrue(self.path.is_symlink())
        saved = config.read_text()
        self.assertTrue(saved.startswith(original))
        self.assertEqual(saved.count('output "DP-1" scale'), 1)
        self.assertIn('output "DP-2" scale 1.25', saved)
        self.assertTrue(saved.endswith('output "DP-1" scale 1.75 pos -100 0\n'))

    def test_no_rollback_over_an_external_change(self):
        self.outputs.side_effect = [self.before.copy(), self.after, {"DP-1": {"scale": 2}}]
        displays.preview_scale("DP-1", 100, lambda: False)
        self.sway.assert_called_once()

    def test_invalid_presets_and_connectors_cannot_reach_sway(self):
        for name, value in [("DP-1", 75), ("DP-1", 300), ("DP-1; exit", 125)]:
            with self.assertRaises(ValueError):
                displays.preview_scale(name, value, Mock())
        self.sway.assert_not_called()

    def test_adjacent_screens_stay_attached_and_rollback_restores_position(self):
        neighbour = {"DP-2": {"rect": {"x": 800, "y": 0, "width": 1024, "height": 768}}}
        self.outputs.side_effect = [self.before | neighbour, self.after, self.after]
        displays.preview_scale("DP-1", 100, lambda: False)
        self.assertEqual(
            self.sway.call_args_list[-2:],
            [call('output "DP-1" pos -400 0'), call('output "DP-1" scale 1.5 pos 0 0')],
        )

    def test_complex_layout_requires_advanced_editor(self):
        left = {"x": -800, "y": 0, "width": 800, "height": 600}
        right = {"x": 800, "y": 0, "width": 800, "height": 600}
        with self.assertRaisesRegex(ValueError, "Arrange displays"):
            displays.anchored_position(
                self.before["DP-1"]["rect"], self.after["DP-1"]["rect"], [left, right]
            )
