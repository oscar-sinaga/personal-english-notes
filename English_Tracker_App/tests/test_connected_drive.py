import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy/tencent"))
from connected_drive import ConnectedDrive, DriveError, metadata, DOC, INBOX, ARCHIVE


class ConnectedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.apps = Mock()
        self.drive = ConnectedDrive(self.apps, Path(self.temp.name))
        self.drive.folders = {INBOX: "inbox", ARCHIVE: "archive"}
        self.item = {"id": "abc", "title": "report.json", "mime_type": "application/json",
                     "parent_ids": [INBOX], "url": "private", "shared": False, "modified_time": "one"}

    def test_allowlist_and_private_files(self):
        with self.assertRaises(DriveError):
            self.drive.put("../../outside", "text")
        self.apps.call.assert_not_called()
        for shared in (True, None):
            with self.assertRaises(DriveError):
                metadata(dict(self.item, shared=shared))
        self.apps.call.return_value = dict(self.item, parent_ids=["other"])
        with self.assertRaises(DriveError):
            self.drive.read("abc")

    def test_changed_result_not_imported_or_archived(self):
        changed = dict(self.item, modified_time="two")
        self.apps.call.side_effect = [self.item, {"content": "{}"}, changed, changed]
        with self.assertRaises(DriveError):
            self.drive.read("abc")
        with self.assertRaises(DriveError):
            self.drive.archive("abc", metadata(self.item)["version"])
        self.assertNotIn("update_file", [c.args[0] for c in self.apps.call.call_args_list])

    def test_single_tab_doc(self):
        paragraph = {"paragraph": {"elements": [{"textRun": {"content": "hello\n"}}]}}
        tab = {"tabId": "test", "body": {"content": [paragraph]}}
        self.apps.call.return_value = {"tabs": [tab], "revisionId": "revision"}
        self.assertEqual(self.drive.document("abc"), ("hello", "test", "revision"))
        self.apps.call.return_value = {"tabs": [tab, tab]}
        with self.assertRaises(DriveError):
            self.drive.document("abc")
