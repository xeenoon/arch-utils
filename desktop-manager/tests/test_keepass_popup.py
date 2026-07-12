from __future__ import annotations

import os
import tempfile
import unittest

import keepass_popup


SAMPLE_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<KeePassFile>
  <Meta>
    <RecycleBinUUID>rBinUUID0000000000000A==</RecycleBinUUID>
  </Meta>
  <Root>
    <Group>
      <UUID>rootGroupUUID000000000A==</UUID>
      <Name>Passwords</Name>
      <Entry>
        <UUID>e1==</UUID>
        <Tags>quickaccess</Tags>
        <String><Key>Title</Key><Value>GitHub</Value></String>
        <String><Key>UserName</Key><Value>octocat</Value></String>
        <String><Key>URL</Key><Value>https://github.com</Value></String>
      </Entry>
      <Entry>
        <UUID>e2==</UUID>
        <Tags>work, quickaccess</Tags>
        <String><Key>Title</Key><Value>Chase Bank</Value></String>
        <String><Key>UserName</Key><Value>alice</Value></String>
        <String><Key>URL</Key><Value>https://chase.com</Value></String>
      </Entry>
      <Entry>
        <UUID>e3==</UUID>
        <Tags></Tags>
        <String><Key>Title</Key><Value>Netflix</Value></String>
        <String><Key>UserName</Key><Value>alice</Value></String>
        <String><Key>URL</Key><Value>https://netflix.com</Value></String>
      </Entry>
      <Group>
        <UUID>subGroupUUID0000000000A==</UUID>
        <Name>Work</Name>
        <Entry>
          <UUID>e4==</UUID>
          <Tags>QuickAccess</Tags>
          <String><Key>Title</Key><Value>VPN</Value></String>
          <String><Key>UserName</Key><Value>alice.work</Value></String>
          <String><Key>URL</Key><Value></Value></String>
        </Entry>
      </Group>
    </Group>
    <Group>
      <UUID>rBinUUID0000000000000A==</UUID>
      <Name>Recycle Bin</Name>
      <Entry>
        <UUID>e5==</UUID>
        <Tags>quickaccess</Tags>
        <String><Key>Title</Key><Value>Deleted Site</Value></String>
        <String><Key>UserName</Key><Value>ghost</Value></String>
        <String><Key>URL</Key><Value></Value></String>
      </Entry>
    </Group>
  </Root>
</KeePassFile>
"""


class ParseRecentEntriesTests(unittest.TestCase):
    def test_only_tagged_entries_are_returned_in_document_order(self):
        entries = keepass_popup.parse_recent_entries(SAMPLE_XML, "quickaccess", max_entries=10)
        titles = [e.title for e in entries]
        self.assertEqual(titles, ["GitHub", "Chase Bank", "VPN"])

    def test_tag_matching_is_case_insensitive_and_comma_split(self):
        entries = keepass_popup.parse_recent_entries(SAMPLE_XML, "QUICKACCESS", max_entries=10)
        titles = {e.title for e in entries}
        self.assertIn("Chase Bank", titles)  # tagged "work, quickaccess"
        self.assertIn("VPN", titles)          # tagged "QuickAccess"

    def test_recycle_bin_entries_are_excluded_even_if_tagged(self):
        entries = keepass_popup.parse_recent_entries(SAMPLE_XML, "quickaccess", max_entries=10)
        titles = {e.title for e in entries}
        self.assertNotIn("Deleted Site", titles)

    def test_max_entries_caps_the_result(self):
        entries = keepass_popup.parse_recent_entries(SAMPLE_XML, "quickaccess", max_entries=1)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].title, "GitHub")

    def test_top_level_group_does_not_contribute_a_path_segment(self):
        entries = keepass_popup.parse_recent_entries(SAMPLE_XML, "quickaccess", max_entries=10)
        by_title = {e.title: e.path for e in entries}
        self.assertEqual(by_title["GitHub"], "GitHub")

    def test_nested_subgroup_prefixes_the_clip_path(self):
        entries = keepass_popup.parse_recent_entries(SAMPLE_XML, "quickaccess", max_entries=10)
        by_title = {e.title: e.path for e in entries}
        self.assertEqual(by_title["VPN"], "Work/VPN")


class CategorizeIconTests(unittest.TestCase):
    def test_known_keyword_categories_win_over_generic_web(self):
        self.assertEqual(
            keepass_popup.categorize_icon("GitHub", "octocat", "https://github.com"),
            keepass_popup.ICON_CODE,
        )
        self.assertEqual(
            keepass_popup.categorize_icon("Chase Bank", "alice", "https://chase.com"),
            keepass_popup.ICON_BANK,
        )
        self.assertEqual(
            keepass_popup.categorize_icon("Home WiFi", "", ""),
            keepass_popup.ICON_WIFI,
        )

    def test_unrecognized_entry_with_url_falls_back_to_web(self):
        self.assertEqual(
            keepass_popup.categorize_icon("Some Random Forum", "alice", "https://example.com"),
            keepass_popup.ICON_WEB,
        )

    def test_unrecognized_entry_without_url_falls_back_to_key(self):
        self.assertEqual(
            keepass_popup.categorize_icon("Safe Combination", "", ""),
            keepass_popup.ICON_KEY,
        )


class LoadConfigTests(unittest.TestCase):
    def test_missing_config_file_returns_defaults(self):
        config = keepass_popup.load_config("/nonexistent/path/keepass-popup.json")
        self.assertEqual(config["tag"], "quickaccess")
        self.assertEqual(config["max_entries"], 8)
        self.assertEqual(config["clip_timeout_seconds"], 12)
        self.assertTrue(config["database"].endswith("dummy.kdbx"))

    def test_config_file_overrides_are_applied_and_expanded(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            fh.write('{"database": "~/vaults/real.kdbx", "tag": "favs", "max_entries": "3"}')
            path = fh.name
        try:
            config = keepass_popup.load_config(path)
            self.assertEqual(config["database"], os.path.expanduser("~/vaults/real.kdbx"))
            self.assertEqual(config["tag"], "favs")
            self.assertEqual(config["max_entries"], 3)
            # untouched default carried over
            self.assertEqual(config["clip_timeout_seconds"], 12)
        finally:
            os.remove(path)

    def test_malformed_config_file_falls_back_to_defaults(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            fh.write("not valid json{")
            path = fh.name
        try:
            config = keepass_popup.load_config(path)
            self.assertEqual(config["tag"], "quickaccess")
        finally:
            os.remove(path)


if __name__ == "__main__":
    unittest.main()
