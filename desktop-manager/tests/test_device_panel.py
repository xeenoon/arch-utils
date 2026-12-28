"""Synthetic GTK rows only. No live device, clipboard or layer-shell connection."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from control_center import device_panel as panel
from control_center.phone_sms import Message
from control_center.ui import Gtk, box


@unittest.skipUnless(Gtk.init_check()[0], "requires a GTK display")
class DevicePanelTests(unittest.TestCase):
    def setUp(self):
        self.messages = self.enterContext(patch.object(panel, "RecentMessages"))
        self.window = SimpleNamespace(
            frame=box(True),
            body=box(),
            column=box(True),
            tab_bar=box(),
            search=Gtk.Entry(),
            stack=Gtk.Stack(),
            active_view=SimpleNamespace(widget=box()),
            views=[1, 2],
            hide_popup=Mock(),
        )
        self.window.body.pack_start(self.window.column, True, True, 0)
        self.window.column.add(self.window.stack)
        self.window.stack.add(self.window.active_view.widget)
        self.window.body.show_all()

    def test_uses_existing_grid_and_stops_sms_on_dismissal(self):
        grid = Gtk.ScrolledWindow()
        self.window.stack.add(grid)
        grid.show()
        gallery = Mock(widget=grid, scroller=grid, buttons={"one": object()})
        gallery.link.status = "not connected"
        device = panel.DevicePanel(self.window, "tablet", gallery)
        self.assertIs(self.window.stack.get_visible_child(), grid)
        self.assertIn("Saved previews", device.status.get_text())
        self.assertEqual(self.messages.call_args.args[0], "tablet")
        self.messages.return_value.start.assert_called_once()
        device.show_messages([Message("Example", "Synthetic preview", 1, True)])
        self.assertEqual(len(device.rows.get_children()), 1)
        device.stop()
        self.messages.return_value.stop.assert_called_once()
        self.assertFalse(device.rows.get_children())
        self.assertIs(self.window.stack.get_visible_child(), self.window.active_view.widget)
        self.assertFalse(self.window.search.get_no_show_all())

    def test_missing_link_hides_other_views_and_browse_stays_available(self):
        device = panel.DevicePanel(self.window, "tablet", None)
        self.assertFalse(self.window.stack.get_visible())
        self.assertIn("links.json", device.hint.get_text())
        with patch.object(panel.Gio.Subprocess, "new") as launch:
            device.browse.clicked()
        self.assertEqual(launch.call_args.args[0], [str(panel.CENTER), "tablet-files"])
        self.window.hide_popup.assert_called_once()
        device.stop()

    @patch.object(panel, "copy_code")
    def test_code_requires_click_on_an_incoming_message(self, copy):
        for incoming in (True, False):
            row = panel.message_row(Message("<Alice>", "Your code is 123456", 1, incoming))
            buttons = [child for child in row.get_children() if isinstance(child, Gtk.Button)]
            self.assertEqual(len(buttons), int(incoming))
            if incoming:
                copy.assert_not_called()
                buttons[0].clicked()
                self.assertEqual(copy.call_args.args[0], "123456")
                copy.call_args.args[1](True)
                self.assertEqual(buttons[0].get_label(), "Copied")
            row.destroy()
        copy.assert_called_once()


class DeviceDisplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # The daemon runs clipboard_gui.py with its own directory on sys.path.
        folder = Path(__file__).resolve().parents[1] / "clipboard"
        with patch.object(sys, "path", [str(folder), *sys.path]):
            import clipboard_gui

        cls.gui = clipboard_gui

    def setUp(self):
        self.window = Mock(_target_token=4)
        self.window.get_display().get_n_monitors.return_value = 2
        self.window.get_screen().get_monitor_plug_name.side_effect = ["A", "B"]
        self.notify = self.enterContext(patch.object(self.gui, "notify_drop"))
        self.move = self.enterContext(patch.object(self.gui.GtkLayerShell, "set_monitor"))

    def test_no_private_preview_if_query_fails_or_monitor_disappears(self):
        for name in (None, "disconnected"):
            self.gui.PopupWindow._open_on_output(self.window, "phone", 4, name)
        self.window.show_popup.assert_not_called()
        self.move.assert_not_called()
        self.assertEqual(self.notify.call_count, 2)

    def test_only_latest_request_can_show_on_the_matching_output(self):
        self.gui.PopupWindow._open_on_output(self.window, "phone", 3, "A")
        self.gui.PopupWindow._open_on_output(self.window, "tablet", 4, "B")
        self.window.show_popup.assert_called_once_with("tablet")
        self.window.get_display().get_monitor.assert_called_once_with(1)
        self.move.assert_called_once()
        self.notify.assert_not_called()

    def test_normal_clipboard_keeps_its_fallback(self):
        self.gui.PopupWindow._open_on_output(self.window, None, 4, None)
        self.window.show_popup.assert_called_once_with(None)
        self.notify.assert_not_called()
