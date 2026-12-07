"""Run on a private desktop to mint the host broker's OAuth credential file."""

from argparse import ArgumentParser
import json
import os
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow

ACCOUNT = "oscarmsinaga@gmail.com"
SCOPE = "https://www.googleapis.com/auth/drive"


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("desktop_client", type=Path, help="Downloaded Google Desktop OAuth client JSON")
    parser.add_argument("output", type=Path, help="New private credential file for the Tencent broker")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new output filename.")
    flow = InstalledAppFlow.from_client_secrets_file(str(args.desktop_client), [SCOPE],
                                                      autogenerate_code_verifier=True)
    credential = flow.run_local_server(host="127.0.0.1", port=0, login_hint=ACCOUNT,
                                       prompt="consent", access_type="offline")
    response = flow.authorized_session().get(
        "https://www.googleapis.com/drive/v3/about", params={"fields": "user(emailAddress)"}, timeout=15,
    )
    if not response.ok or response.json().get("user", {}).get("emailAddress", "").lower() != ACCOUNT:
        parser.error("Authorize with Oscar's personal account.")
    if not credential.refresh_token:
        parser.error("Google did not return an offline refresh token.")
    output = {"client_id": credential.client_id, "client_secret": credential.client_secret,
              "refresh_token": credential.refresh_token}
    with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        json.dump(output, file)
    print("Private credential file created. Transfer it to Tencent over SSH.")


if __name__ == "__main__":
    main()
