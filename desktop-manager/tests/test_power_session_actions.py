from __future__ import annotations

import json
import subprocess
import unittest

import power_popup


class PowerActionTests(unittest.TestCase):
    def test_failed_exact_resume_preflight_never_calls_systemctl(self):
        blockers = {
            "exact_resume_ready": False,
            "blockers": ["there is no persistent disk-backed swap target"],
        }

        def runner(*_args, **_kwargs):
            return subprocess.CompletedProcess([], 1, json.dumps(blockers), "")

        launched = []
        ok, detail, report = power_popup.guarded_exact_power_action(
            ["systemctl", "hibernate"],
            runner=runner,
            popen=lambda *args, **kwargs: launched.append((args, kwargs)),
        )
        self.assertFalse(ok)
        self.assertIn("no persistent disk-backed swap", detail)
        self.assertFalse(report["exact_resume_ready"])
        self.assertEqual(launched, [])

    def test_ready_exact_resume_launches_only_requested_transition(self):
        ready = {
            "exact_resume_ready": True,
            "blockers": [],
            "login1": {"hybrid_sleep": "yes"},
        }

        def runner(*_args, **_kwargs):
            return subprocess.CompletedProcess([], 0, json.dumps(ready), "")

        launched = []
        ok, _detail, _report = power_popup.guarded_exact_power_action(
            ["systemctl", "hybrid-sleep"],
            runner=runner,
            popen=lambda *args, **kwargs: launched.append((args, kwargs)),
        )
        self.assertTrue(ok)
        self.assertEqual(launched[0][0][0], ["systemctl", "hybrid-sleep"])
        self.assertTrue(launched[0][1]["start_new_session"])

    def test_logind_capability_still_blocks_a_transition(self):
        report = {
            "exact_resume_ready": True,
            "blockers": [],
            "login1": {"hibernate": "na"},
        }
        launched = []
        ok, detail, _ = power_popup.guarded_exact_power_action(
            ["systemctl", "hibernate"],
            runner=lambda *_args, **_kwargs: subprocess.CompletedProcess(
                [], 0, json.dumps(report), ""
            ),
            popen=lambda *args, **kwargs: launched.append((args, kwargs)),
        )
        self.assertFalse(ok)
        self.assertIn("capability 'na'", detail)
        self.assertEqual(launched, [])

    def test_reconstruct_action_uses_argv_not_a_shell_chain(self):
        launched = []
        power_popup.perform_power_action(
            "reconstruct",
            "restart-reconstruct",
            ["systemctl", "reboot"],
            popen=lambda *args, **kwargs: launched.append((args, kwargs)),
        )
        argv = launched[0][0][0]
        self.assertNotIn("sh", argv[:1])
        self.assertIn("--then", argv)
        self.assertEqual(argv[-2:], ["systemctl", "reboot"])

    def test_host_menu_is_five_clean_transitions(self):
        actions = power_popup.power_actions(False)
        self.assertEqual(
            [(action[0], action[1], action[3]) for action in actions],
            [
                ("suspend", "Suspend", "direct"),
                ("hybrid-sleep", "Hybrid sleep", "exact"),
                ("hibernate", "Hibernate", "exact"),
                ("restart", "Restart", "direct"),
                ("shutdown", "Power off", "direct"),
            ],
        )
        # No reconstruct rows remain, and no label carries a description blurb.
        self.assertFalse(any(action[3] == "reconstruct" for action in actions))
        self.assertTrue(
            all("(" not in action[1] and "—" not in action[1] for action in actions)
        )
        # Every row uses a plain text glyph, so there is no save-icon badge and
        # nothing depends on symbolic SVG icons being available.
        self.assertTrue(all(action[2].startswith("text:") for action in actions))
        # Power off is the only destructive (red-on-hover) row.
        self.assertTrue(actions[-1][4])
        self.assertFalse(any(action[4] for action in actions[:-1]))

    def test_sandbox_menu_only_controls_the_session(self):
        actions = power_popup.power_actions(True)
        self.assertEqual(
            [(action[1], action[5]) for action in actions],
            [
                ("Pause session", ["sandbox", "session", "pause"]),
                ("Close session", ["sandbox", "session", "close"]),
            ],
        )
        self.assertTrue(all(action[2].startswith("text:") for action in actions))
        self.assertFalse(actions[0][4])
        self.assertTrue(actions[1][4])


if __name__ == "__main__":
    unittest.main()
