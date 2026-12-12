"""One local socket request, one ephemeral Codex Apps client. No model turns."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from drive_gateway import (ACCOUNT, ARCHIVE, DOC, EXPORTS, FOLDER, INBOX, MAX_RESULT, MAX_RPC,
                           ROOT, Drive, DriveError, dispatch, file_id)


class Apps:
    def __init__(self, process):
        self.process = process
        self.counter = 0
        self.rpc("initialize", {"clientInfo": {"name": "english_notes", "title": "English Notes",
                                               "version": "1.0"}, "capabilities": {"experimentalApi": True}})
        self.rpc("initialized", {}, notify=True)
        self.thread = self.rpc("thread/start", {"ephemeral": True, "sandbox": "read-only",
                                                 "cwd": os.getcwd()})["thread"]["id"]
        inventory = self.rpc("mcpServerStatus/list", {"serverName": "codex_apps",
                             "threadId": self.thread, "detail": "toolsAndAuthOnly"})
        profile = inventory["data"][0]["tools"]["google_drive.get_profile"]
        hint = profile["inputSchema"]["properties"]["link_id"]["description"]
        match = re.search(r'"link_id":\s*"(link_[a-f0-9]+)"[^}]*"profile_email":\s*"'
                          + re.escape(ACCOUNT) + '"', hint)
        if not match:
            raise DriveError("Connect the personal Drive account in Codex first.", 503)
        self.link = match[1]
        if self.call("get_profile").get("email", "").lower() != ACCOUNT:
            raise DriveError("The connected Drive account does not match.", 403)

    def rpc(self, method, params, notify=False):
        self.counter += 1
        request = {"method": method, "params": params}
        if not notify:
            request["id"] = self.counter
        self.process.stdin.write((json.dumps(request) + "\n").encode())
        self.process.stdin.flush()
        while not notify:
            message = json.loads(self.process.stdout.readline(16 * 1024 * 1024))
            if "id" not in message:
                continue
            if "method" in message:
                raise DriveError("Drive needs your approval in Codex.", 403)
            if message["id"] != self.counter or "error" in message:
                raise DriveError("Drive connector unavailable.", 503)
            return message["result"]

    def call(self, operation, **args):
        response = self.rpc("mcpServer/tool/call", {
            "threadId": self.thread, "server": "codex_apps", "tool": "google_drive." + operation,
            "arguments": {"link_id": self.link, **args},
        })
        if response.get("isError") or not isinstance(response.get("structuredContent"), dict):
            raise DriveError("Drive could not complete " + operation + ". Check the connection.", 503)
        return response["structuredContent"]


@contextmanager
def connector():
    command = Path.home() / ".local/bin/codex"
    with tempfile.TemporaryDirectory(prefix="notes-") as workspace:
        previous = os.getcwd()
        os.chdir(workspace)
        process = subprocess.Popen([command, "app-server"], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            yield Apps(process)
        finally:
            os.chdir(previous)
            process.stdin.close()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def metadata(raw):
    if raw.get("shared") is not False:
        raise DriveError("Only private learning files can be used.", 403)
    stamp = str(raw.get("modified_time") or "")
    digest = hashlib.sha256((raw["id"] + stamp + str(raw.get("size"))).encode()).digest()
    return {"id": file_id(raw["id"]), "name": raw["title"], "mimeType": raw["mime_type"],
            "parents": raw.get("parent_ids"), "url": raw["url"], "modifiedTime": stamp,
            "version": str(int.from_bytes(digest[:12], "big")), "size": raw.get("size")}


class ConnectedDrive(Drive):
    def __init__(self, apps, state):
        self.apps, self.state = apps, state
        self.folders = {}

    def metadata(self, remote_id, **kwargs):
        item = metadata(self.apps.call("get_file_metadata", fileId=file_id(remote_id)))
        if item["id"] != remote_id:
            raise DriveError("Drive item mismatch.", 409)
        return item

    def folder(self, folder_id):
        if folder_id not in self.folders:
            if folder_id != ROOT:
                self.folder(ROOT)
            item = self.metadata(folder_id)
            if item["mimeType"] != FOLDER or (folder_id != ROOT and item["parents"] != [ROOT]):
                raise DriveError("Folder outside the learning workspace.", 409)
            self.folders[folder_id] = item["url"]
        return self.folders[folder_id]

    def listing(self, folder):
        url = self.folder(folder)
        token = None
        for _ in range(10):
            page = self.apps.call("list_folder_page", url=url, page_size=100, page_token=token)
            for item in page["files"]:
                if item.get("shared") is False and item.get("parent_ids") in (None, [folder]):
                    yield metadata(item)
            token = page.get("next_page_token")
            if not token:
                return
        raise DriveError("The learning folder has too many entries.", 409)

    def reports(self):
        return sorted((item for item in self.listing(INBOX) if self.is_report(item)),
                      key=lambda row: row["modifiedTime"], reverse=True)[:30]

    def document(self, remote_id):
        doc = self.apps.call("get_document", document_id=remote_id)
        tabs = doc.get("tabs") or []
        if len(tabs) != 1 or tabs[0].get("childTabs"):
            raise DriveError("Use a single-tab Google Doc.", 422)
        tab = tabs[0]
        content = tab["body"]["content"]
        pieces = []
        for block in content:
            if "sectionBreak" in block:
                continue
            if "paragraph" not in block:
                raise DriveError("Use plain paragraphs in this Google Doc.", 422)
            for element in block["paragraph"]["elements"]:
                if "textRun" not in element:
                    raise DriveError("Only plain text is supported in learning documents.", 422)
                pieces.append(element["textRun"]["content"])
        return "".join(pieces).removesuffix("\n"), tab["tabId"], doc["revisionId"]

    def read(self, remote_id):
        self.folder(INBOX)
        item = self.result_metadata(remote_id)
        if item["parents"] != [INBOX] or not item["modifiedTime"]:
            raise DriveError("Open a current Session Results item.", 409)
        if item["mimeType"] == DOC:
            body = self.document(remote_id)[0]
        else:
            if int(item.get("size") or 0) > MAX_RESULT:
                raise DriveError("The report exceeds 256 KiB.", 422)
            body = self.apps.call("fetch", url=item["url"])["content"]
        if len(body.encode()) > MAX_RESULT:
            raise DriveError("The report exceeds 256 KiB.", 422)
        if self.result_metadata(remote_id)["version"] != item["version"]:
            raise DriveError("Drive report changed, preview again.", 409)
        return {"item": item, "text": body}

    def archive(self, remote_id, version):
        self.folder(INBOX)
        self.folder(ARCHIVE)
        item = self.result_metadata(remote_id)
        if item["parents"] != [ARCHIVE]:
            if not item["modifiedTime"] or item["version"] != version:
                raise DriveError("Report changed after preview.", 409)
            self.apps.call("update_file", fileId=remote_id, addParents=ARCHIVE, removeParents=INBOX)
            if self.result_metadata(remote_id)["parents"] != [ARCHIVE]:
                raise DriveError("Archive move not confirmed.", 409)
        return {"archived": True}

    def put(self, name, text):
        if name not in EXPORTS or not isinstance(text, str) or not text.strip():
            raise DriveError("Invalid learning export.", 422)
        folder = EXPORTS[name][0]
        # Owner-only named documents. Retain the exact Markdown/CSV as text.
        pin = self.state / (name + ".doc-id")
        rows = [item for item in self.listing(folder) if item["name"] == name]
        if pin.exists():
            remote_id = file_id(pin.read_text())
            if len(rows) != 1 or rows[0]["id"] != remote_id:
                raise DriveError("Saved export moved or duplicated. Check Drive.", 409)
        elif rows:
            raise DriveError("A file with this name already exists. Preserve it and rename it first.", 409)
        else:
            result = self.apps.call("create_file", title=name, mime_type=DOC, parent_folder_id=folder)
            remote_id = file_id(result["fileId"])
            pin.write_text(remote_id)
        item = self.metadata(remote_id)
        if item["mimeType"] != DOC or item["parents"] != [folder] or item["name"] != name:
            raise DriveError("Unexpected export destination.", 409)
        old, tab, revision = self.document(remote_id)
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if old != text:
            requests = []
            if old:
                requests.append({"deleteContentRange": {"range": {"tabId": tab, "startIndex": 1,
                                 "endIndex": 1 + len(old.encode("utf-16-le")) // 2}}})
            requests.append({"insertText": {"location": {"tabId": tab, "index": 1}, "text": text}})
            self.apps.call("batch_update_document", document_id=remote_id, requests=requests,
                           write_control={"requiredRevisionId": revision})
            if self.document(remote_id)[0] != text:
                raise DriveError("Drive did not preserve the export text.", 409)
        return {"id": remote_id}


def main():
    try:
        raw = sys.stdin.buffer.readline(MAX_RPC + 1)
        if len(raw) > MAX_RPC:
            raise DriveError("Request too large.", 413)
        request = json.loads(raw)
        state = Path(os.environ["STATE_DIRECTORY"])
        with (state / "request.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with connector() as apps:
                response = {"result": dispatch(request, ConnectedDrive(apps, state))}
    except DriveError as error:
        response = {"error": str(error), "status": error.status}
    except Exception:
        response = {"error": "Drive connector unavailable. Manual exchange is available.", "status": 503}
    sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
