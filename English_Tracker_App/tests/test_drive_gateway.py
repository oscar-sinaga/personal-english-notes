"""Exercise Drive folder enforcement and stable file identity without OAuth."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from drive_gateway import ARCHIVE, CONTEXT, INBOX, ROOT, DOC, FOLDER, Drive, DriveError


class DriveGatewayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.drive = Drive.__new__(Drive)
        self.drive.state = Path(self.tmp.name)
        self.calls = []
        self.files = {
            key: {"id": key, "mimeType": FOLDER, "parents": [ROOT]}
            for key in (ARCHIVE, CONTEXT, INBOX)
        }
        self.drive.call = Mock(side_effect=self.call)

    def call(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        if path.endswith("/generateIds"):
            return {"ids": ["stable-id"]}
        if path == "/drive/v3/files":
            return {"files": []}
        if method == "POST" and path == "/upload/drive/v3/files":
            self.files["stable-id"] = {"id": "stable-id", "name": "CURRENT_CONTEXT.md",
                                       "parents": [CONTEXT], "mimeType": "text/markdown"}
            return self.files["stable-id"]
        if method == "PATCH" and path.startswith("/upload/"):
            return self.files[path.rsplit("/", 1)[-1]]
        if path.endswith("/export"):
            return '{"schema_version":"1.0"}'
        remote = path.rsplit("/", 1)[-1]
        if method == "PATCH":
            self.files[remote]["parents"] = [ARCHIVE]
        return self.files.get(remote)

    def test_updates_the_same_context_file(self):
        self.assertEqual(self.drive.put("CURRENT_CONTEXT.md", "one"), {"id": "stable-id"})
        self.assertEqual(self.drive.put("CURRENT_CONTEXT.md", "two"), {"id": "stable-id"})
        mutating = [(method, path) for method, path, _ in self.calls if method in {"POST", "PATCH"}]
        self.assertEqual(mutating, [("POST", "/upload/drive/v3/files"), ("PATCH", "/upload/drive/v3/files/stable-id")])
        with self.assertRaises(DriveError):
            self.drive.put("arbitrary-name.pdf", "never write arbitrary files")

    def test_failed_create_keeps_reserved_id(self):
        self.drive.call.side_effect = lambda method, path, **kwargs: (
            (_ for _ in ()).throw(DriveError("timeout")) if method == "POST" else self.call(method, path, **kwargs)
        )
        with self.assertRaises(DriveError):
            self.drive.put("CURRENT_CONTEXT.md", "first")
        self.assertEqual((self.drive.state / "CURRENT_CONTEXT.md.id").read_text(), "stable-id")
        self.drive.call.side_effect = self.call
        self.assertEqual(self.drive.put("CURRENT_CONTEXT.md", "retry"), {"id": "stable-id"})
        self.assertEqual(sum(path.endswith("/generateIds") for _, path, _ in self.calls), 1)

    def test_rejects_file_outside_inbox_and_moved_folder(self):
        self.files["foreign"] = {"id": "foreign", "parents": ["outside"], "mimeType": DOC, "name": "report"}
        with self.assertRaises(DriveError):
            self.drive.read("foreign")
        with self.assertRaises(DriveError):
            self.drive.archive("foreign", "7")
        self.files[CONTEXT]["parents"] = ["outside"]
        with self.assertRaises(DriveError):
            self.drive.put("CURRENT_CONTEXT.md", "rejected")
        self.assertFalse(any(method in {"PATCH", "POST"} for method, _, _ in self.calls))

    def test_google_doc_export_and_archive_version(self):
        self.files["doc"] = {"id": "doc", "parents": [INBOX], "mimeType": DOC, "name": "report", "version": "7"}
        self.assertEqual(self.drive.read("doc")["text"], '{"schema_version":"1.0"}')
        with self.assertRaises(DriveError):
            self.drive.archive("doc", "6")
        self.assertEqual(self.drive.archive("doc", "7"), {"archived": True})
        self.assertEqual(self.drive.archive("doc", "7"), {"archived": True})
        self.assertEqual(sum(method == "PATCH" for method, _, _ in self.calls), 1)


if __name__ == "__main__":
    unittest.main()
