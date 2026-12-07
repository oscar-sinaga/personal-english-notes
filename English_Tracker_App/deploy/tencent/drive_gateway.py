"""Folder-scoped Google Drive transport for the isolated English Notes container."""

import fcntl
import json
import os
from pathlib import Path
import re
import sys
from uuid import uuid4

import requests

ROOT = "1AbTzAlPqjCXLs4Go2vP85b0W5zZ5nZ7N"
REFERENCES = "1axP_L3jPu0SXOK59yQkzhJg6x9s4GQNO"
CONTEXT = "1uzv_ZZA-jAdVnDYzhozrd1Rm8C88EPQc"
INBOX = "1jJoyme-pWsUWETmOxEoX9Y-YrSsIF88B"
ARCHIVE = "12bKkm-De7gH5BjH_-n7zVelJYrHj3SJG"
BACKUP = "1ypZanhVM4clypcxFZjZVnjHGDA97qyQ_"
ACCOUNT = "oscarmsinaga@gmail.com"
FOLDER = "application/vnd.google-apps.folder"
DOC = "application/vnd.google-apps.document"
JSON_TYPES = {"application/json", "text/plain", "application/octet-stream"}
BASE = "https://www.googleapis.com"
FIELDS = "id,name,mimeType,parents,trashed,modifiedTime,version,size"
ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
MAX_RESULT = 262_144
MAX_RPC = 4 * 1024 * 1024
EXPORTS = {
    "CURRENT_CONTEXT.md": (CONTEXT, "text/markdown"),
    "PANDUAN_FITUR.md": (REFERENCES, "text/markdown"),
    "Course_Syllabus.md": (REFERENCES, "text/markdown"),
    "Book_Metadata.md": (REFERENCES, "text/markdown"),
    "Learning_Methodology.md": (REFERENCES, "text/markdown"),
    "Learning_Progress.md": (BACKUP, "text/markdown"),
    "Practice_Journal.csv": (BACKUP, "text/csv"),
}


class DriveError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


def file_id(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise DriveError("Invalid Drive file ID.", 422)
    return value


class Drive:
    def __init__(self, credentials, state, http=None):
        self.state = state
        self.http = http or requests.Session()
        self.http.trust_env = False
        try:
            config = json.loads(credentials.read_bytes())
            response = self.http.post(
                "https://oauth2.googleapis.com/token",
                data={**{k: config[k] for k in ("client_id", "client_secret", "refresh_token")},
                      "grant_type": "refresh_token"},
                timeout=(4, 10), allow_redirects=False,
            )
            if response.status_code in (400, 401, 403):
                raise DriveError("Google Drive authorization needs to be completed or renewed.", 503)
            if response.status_code != 200:
                raise DriveError("Google Drive authorization is temporarily unavailable.", 503)
            self.http.headers["Authorization"] = "Bearer " + response.json()["access_token"]
        except (OSError, ValueError, KeyError, TypeError):
            raise DriveError("Google Drive is disconnected. Complete server authorization.", 503) from None
        account = self.call("GET", "/drive/v3/about", params={"fields": "user(emailAddress)"})
        if account.get("user", {}).get("emailAddress", "").lower() != ACCOUNT:
            raise DriveError("The connection is not authorized for Oscar's personal Google Drive.", 403)

    def call(self, method, path, *, missing=False, media=False, **kwargs):
        with self.http.request(method, BASE + path, timeout=(4, 12), allow_redirects=False,
                               stream=media, **kwargs) as response:
            if response.status_code == 404 and missing:
                return None
            if response.status_code in (401, 403, 404):
                raise DriveError("Google Drive denied access. Check authorization and folder access.", 503)
            if response.status_code == 409:
                raise DriveError("Drive changed during synchronization. Retry the operation.", 409)
            if not 200 <= response.status_code < 300:
                raise DriveError("Google Drive is temporarily unavailable.", 502)
            if media:
                data = bytearray()
                for chunk in response.iter_content(16_384):
                    data.extend(chunk)
                    if len(data) > MAX_RESULT:
                        raise DriveError("The report exceeds 256 KiB.", 422)
                try:
                    return data.decode("utf-8-sig")
                except UnicodeError:
                    raise DriveError("The report must use UTF-8 text.", 422) from None
            return response.json()

    def metadata(self, remote_id, *, missing=False):
        return self.call("GET", "/drive/v3/files/" + file_id(remote_id),
                         params={"fields": FIELDS}, missing=missing)

    def folder(self, folder_id):
        metadata = self.metadata(folder_id)
        if (metadata.get("trashed") or metadata.get("mimeType") != FOLDER
                or (folder_id != ROOT and metadata.get("parents") != [ROOT])):
            raise DriveError("The configured Drive folder is outside the learning workspace.", 409)

    @staticmethod
    def is_report(item):
        return item["mimeType"] == DOC or (
            item["mimeType"] in JSON_TYPES and item["name"].lower().endswith(".json")
        )

    def result_metadata(self, remote_id):
        item = self.metadata(remote_id)
        if item.get("trashed") or item.get("parents") not in ([INBOX], [ARCHIVE]) or not self.is_report(item):
            raise DriveError("Choose a JSON report or Google Doc from Session Results.", 422)
        return item

    def reports(self):
        self.folder(INBOX)
        items = []
        page_token = None
        for _ in range(10):
            params = {"q": f"'{INBOX}' in parents and trashed = false",
                      "orderBy": "modifiedTime desc", "pageSize": 100,
                      "fields": f"nextPageToken,files({FIELDS})"}
            if page_token:
                params["pageToken"] = page_token
            response = self.call("GET", "/drive/v3/files", params=params)
            items.extend(item for item in response.get("files", []) if self.is_report(item))
            page_token = response.get("nextPageToken")
            if len(items) >= 30 or not page_token:
                break
        return items[:30]

    def read(self, remote_id):
        self.folder(INBOX)
        item = self.result_metadata(remote_id)
        if item["parents"] != [INBOX]:
            raise DriveError("This file is already in Processed & Archive.", 409)
        path = "/drive/v3/files/" + item["id"]
        if item["mimeType"] == DOC:
            body = self.call("GET", path + "/export", params={"mimeType": "text/plain"}, media=True)
        else:
            body = self.call("GET", path, params={"alt": "media"}, media=True)
        if self.result_metadata(remote_id)["version"] != item["version"]:
            raise DriveError("The Drive report changed while being read. Preview it again.", 409)
        return {"item": item, "text": body}

    def archive(self, remote_id, version):
        self.folder(INBOX)
        self.folder(ARCHIVE)
        item = self.result_metadata(remote_id)
        if item["parents"] == [ARCHIVE]:
            return {"archived": True}
        if item["version"] != version:
            raise DriveError("The report changed after preview. Leave the updated file in Session Results.", 409)
        result = self.call("PATCH", "/drive/v3/files/" + item["id"],
                           params={"addParents": ARCHIVE, "removeParents": INBOX, "fields": FIELDS},
                           json={})
        if result.get("parents") != [ARCHIVE]:
            raise DriveError("Google Drive did not confirm the archive move.")
        return {"archived": True}

    def put(self, name, text):
        if name not in EXPORTS or not isinstance(text, str):
            raise DriveError("Unknown learning export.", 422)
        folder_id, mime_type = EXPORTS[name]
        self.folder(folder_id)
        with (self.state / "exports.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            saved_id = self.state / (name + ".id")
            item = None
            if saved_id.is_file():
                remote_id = file_id(saved_id.read_text())
                item = self.metadata(remote_id, missing=True)
            else:
                matches = self.call("GET", "/drive/v3/files", params={
                    "q": f"'{folder_id}' in parents and name = '{name}' and trashed = false",
                    "fields": f"nextPageToken,files({FIELDS})",
                })
                items = matches.get("files", [])
                if len(items) > 1 or matches.get("nextPageToken"):
                    raise DriveError("Keep one copy of each named export in its Drive folder.", 409)
                item = items[0] if items else None
                remote_id = (file_id(item["id"]) if item else file_id(self.call(
                    "GET", "/drive/v3/files/generateIds", params={"count": 1, "space": "drive"}
                )["ids"][0]))
            if item and (item.get("parents") != [folder_id] or item.get("trashed")
                         or item.get("name") != name or item.get("mimeType") != mime_type):
                raise DriveError("The existing Drive export has moved or has a different format.", 409)
            if not saved_id.is_file():
                temporary = saved_id.with_suffix(".tmp")
                temporary.write_text(remote_id)
                temporary.replace(saved_id)

            if item:
                result = self.call("PATCH", "/upload/drive/v3/files/" + remote_id,
                                   params={"uploadType": "media", "fields": FIELDS},
                                   headers={"Content-Type": mime_type}, data=text.encode())
            else:
                boundary = "english-notes-" + uuid4().hex
                metadata = json.dumps({"id": remote_id, "name": name, "parents": [folder_id]})
                body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
                        f"{metadata}\r\n--{boundary}\r\nContent-Type: {mime_type}\r\n\r\n").encode()
                body += text.encode() + f"\r\n--{boundary}--\r\n".encode()
                result = self.call("POST", "/upload/drive/v3/files",
                                   params={"uploadType": "multipart", "fields": FIELDS},
                                   headers={"Content-Type": f"multipart/related; boundary={boundary}"}, data=body)
            if result.get("id") != remote_id or result.get("parents") != [folder_id]:
                raise DriveError("Google Drive did not confirm the target folder.")
            return {"id": remote_id}


def dispatch(request, drive):
    match request.get("operation"):
        case "status":
            drive.folder(ROOT)
            for folder_id in (REFERENCES, CONTEXT, INBOX, ARCHIVE, BACKUP):
                drive.folder(folder_id)
            return {"connected": True}
        case "put":
            return drive.put(request["name"], request["text"])
        case "list":
            return drive.reports()
        case "read":
            return drive.read(request["file_id"])
        case "archive":
            return drive.archive(request["file_id"], request["version"])
        case _:
            raise DriveError("Unknown Google Drive operation.", 422)


def main():
    try:
        raw = sys.stdin.buffer.readline(MAX_RPC + 1)
        if len(raw) > MAX_RPC:
            raise DriveError("The export exceeds the transport size limit.", 413)
        credentials = Path(os.environ["CREDENTIALS_DIRECTORY"]) / "oauth.json"
        result = dispatch(json.loads(raw), Drive(credentials, Path(os.environ["STATE_DIRECTORY"])))
        response = {"result": result}
    except DriveError as error:
        response = {"error": str(error), "status": error.status}
    except requests.RequestException:
        response = {"error": "Cannot reach Google Drive. Try again later.", "status": 503}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        response = {"error": "Google Drive configuration or response is unavailable.", "status": 503}
    sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
