"""Optional, explicitly requested Strava uploads of saved GPX workouts."""

from contextlib import contextmanager
import fcntl
from getpass import getpass
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from tempfile import NamedTemporaryFile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from watch_routes import gpx


STRAVA = "https://www.strava.com"
TOKEN_PATH = "/oauth/token"
UPLOAD_PATH = "/api/v3/uploads"


class StravaError(ValueError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, file, code, message, headers, new_url):
        return None


def request_json(path, form=None, token=None, payload=None, boundary=None):
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if form is not None:
        payload = urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if boundary:
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    request = Request(STRAVA + path, data=payload, headers=headers)
    try:
        with build_opener(NoRedirect).open(request, timeout=25) as response:
            result = json.loads(response.read(64 * 1024))
    except HTTPError as error:
        raise StravaError(f"Strava returned HTTP {error.code}") from None
    except (URLError, TimeoutError, OSError, ValueError) as error:
        raise StravaError("Could not read the Strava response") from error
    if not isinstance(result, dict):
        raise StravaError("Strava returned an invalid response")
    return result


def save_private(path, value):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(value, stream)
            stream.flush()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


@contextmanager
def storage(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(directory / "strava.lock", "a", opener=private_open) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = directory / "strava.json"
        state = json.loads(path.read_text()) if path.is_file() else {}
        if not isinstance(state, dict):
            raise StravaError("Strava settings are invalid")
        yield path, state


def private_open(path, flags):
    return os.open(path, flags, 0o600)


def credentials(result):
    token = result.get("access_token")
    refresh = result.get("refresh_token")
    expires = result.get("expires_at")
    if not isinstance(token, str) or not token or not isinstance(refresh, str) or not refresh or not isinstance(expires, int):
        raise StravaError("Strava did not return valid credentials")
    return {"access_token": token, "refresh_token": refresh, "expires_at": expires}


def connect(directory):
    if not sys.stdin.isatty():
        raise StravaError("Open a terminal to connect your Strava account")
    client_id = input("Strava API client ID: ").strip()
    secret = getpass("Strava API client secret: ").strip()
    if not client_id.isdecimal() or not secret:
        raise StravaError("Provide the client ID and secret from your Strava API settings")
    challenge = secrets.token_urlsafe(32)
    result = {}

    class Callback(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(3)

        def log_message(self, format, *args):
            pass

        def do_GET(self):
            url = urlsplit(self.path)
            values = parse_qs(url.query)
            provided = values.get("state", [""])[0]
            if url.path != "/callback" or not secrets.compare_digest(provided.encode(), challenge.encode()):
                self.send_error(400, "Invalid callback")
                return
            result.update({key: values.get(key, [""])[0] for key in ("code", "scope")})
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Return to the terminal to see the Strava connection result.")

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        server.timeout = 1
        redirect = f"http://127.0.0.1:{server.server_port}/callback"
        url = STRAVA + "/oauth/authorize?" + urlencode({
            "client_id": client_id, "redirect_uri": redirect, "response_type": "code",
            "scope": "activity:write", "state": challenge,
        })
        print("Approve access in your browser. If it does not open, use this link:", url)
        try:
            subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass
        deadline = time.monotonic() + 180
        while not result and time.monotonic() < deadline:
            server.handle_request()

    if not result.get("code") or "activity:write" not in result.get("scope", "").split(","):
        raise StravaError("Strava authorization was declined or expired")
    tokens = credentials(request_json(TOKEN_PATH, form={"client_id": client_id, "client_secret": secret,
                                                        "code": result["code"], "grant_type": "authorization_code"}))
    with storage(directory) as (path, state):
        state.update(client_id=client_id, client_secret=secret, tokens=tokens)
        save_private(path, state)


def access_token(path, state):
    tokens = state.get("tokens")
    if not tokens:
        raise StravaError("Connect Strava first with strava-connect")
    if tokens["expires_at"] <= time.time() + 60:
        state["tokens"] = tokens = credentials(request_json(TOKEN_PATH, form={
            "client_id": state["client_id"], "client_secret": state["client_secret"],
            "refresh_token": tokens["refresh_token"], "grant_type": "refresh_token",
        }))
        save_private(path, state)
    return tokens["access_token"]


def upload(directory, workout, track, status_only=False):
    start = workout["start"]
    key = hashlib.sha256(f"omarchy-watch-gt4:{start}".encode()).hexdigest()
    with storage(directory) as (path, state):
        receipts = state.setdefault("uploads", {})
        receipt = receipts.get(key)
        if receipt and receipt.get("activity_id"):
            return receipt
        if receipt:
            token = access_token(path, state)
            result = request_json(f"{UPLOAD_PATH}/{receipt['id']}", token=token)
        elif status_only:
            raise StravaError("There is no Strava upload for this workout")
        else:
            if not track:
                raise StravaError("Load this workout’s GPS route before uploading it")
            token = access_token(path, state)
            boundary = secrets.token_hex(24)
            values = {"data_type": "gpx", "external_id": f"watch-gt4-{key}.gpx", "name": "Watch GT 4 workout"}
            fields = [
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
                for name, value in values.items()
            ]
            fields.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="workout.gpx"\r\n'
                          'Content-Type: application/gpx+xml\r\n\r\n'.encode())
            fields.extend((gpx(track), f"\r\n--{boundary}--\r\n".encode()))
            result = request_json(UPLOAD_PATH, token=token, payload=b"".join(fields), boundary=boundary)
        upload_id = result.get("id")
        if type(upload_id) is not int or upload_id <= 0:
            raise StravaError("Strava did not return an upload receipt")
        receipts[key] = result
        save_private(path, state)
        return result
