"""Client for the host's folder-scoped Drive socket. No credentials in this process."""

import json
import socket

from fastapi import HTTPException
from settings import STATE_DIR

MAX_RPC = 4 * 1024 * 1024
SOCKET = STATE_DIR / ".drive" / "google.sock"


def call(operation, **data):
    payload = json.dumps({"operation": operation, **data}, ensure_ascii=False).encode() + b"\n"
    if len(payload) > MAX_RPC:
        raise HTTPException(413, "The export is larger than the Drive exchange limit.")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stream:
            stream.settimeout(90)
            stream.connect(str(SOCKET))
            stream.sendall(payload)
            stream.shutdown(socket.SHUT_WR)
            with stream.makefile("rb") as reader:
                raw = reader.readline(MAX_RPC + 1)
            if len(raw) > MAX_RPC:
                raise ValueError("invalid response size")
            response = json.loads(raw)
    except (OSError, ValueError):
        raise HTTPException(503, "Google Drive is disconnected or unavailable. Check server authorization.") from None
    if "error" in response:
        raise HTTPException(response["status"], response["error"])
    return response["result"]
