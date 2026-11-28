import json
import re
import time

import requests

from http_backoff import retry_delay
from library_data import SyncError, normalize


CREDENTIAL = "SteamDashboard/SteamWebAPI"
ENDPOINT = "https://api.steampowered.com/IPlayerService/GetOwnedGames/v1/"
TRANSIENT = {429, 500, 502, 503, 504}


def read_api_key():
    try:
        import pywintypes
        import win32cred
    except ImportError:
        raise SyncError("Windows Credential Manager support is unavailable.") from None
    try:
        blob = win32cred.CredRead(CREDENTIAL, win32cred.CRED_TYPE_GENERIC)["CredentialBlob"]
        key = blob.decode("utf-16-le") if isinstance(blob, bytes) else blob
    except (pywintypes.error, KeyError, UnicodeError):
        raise SyncError("The Windows runtime user could not read the SteamDashboard credential.") from None
    if not isinstance(key, str) or not re.fullmatch(r"[!-~]{1,512}", key):
        raise SyncError("The SteamDashboard credential could not be used.")
    return key


class SteamSource:
    def __init__(self, steamid, credential=read_api_key, session_factory=requests.Session, sleep=time.sleep):
        self.steamid = steamid
        self.credential = credential
        self.session_factory = session_factory
        self.sleep = sleep

    def __call__(self):
        key = self.credential()
        params = {"input_json": json.dumps({"steamid": self.steamid, "include_appinfo": True,
                                            "include_played_free_games": False})}
        with self.session_factory() as session:
            session.trust_env = False
            for attempt in range(3):
                delay = 0
                try:
                    with session.get(ENDPOINT, params=params, headers={"x-webapi-key": key},
                                     timeout=(3, 8), allow_redirects=False) as response:
                        status = response.status_code
                        if status == 200:
                            try:
                                return normalize(response.json())
                            except ValueError:
                                raise SyncError("Steam returned unreadable library data.") from None
                        if status in (401, 403):
                            raise SyncError("Steam denied access. Check the saved key and account visibility.")
                        if status not in TRANSIENT:
                            raise SyncError("Steam did not accept the library request.")
                        delay = retry_delay(response.headers.get("Retry-After"))
                except requests.exceptions.SSLError:
                    raise SyncError("Steam's secure connection could not be verified.") from None
                except (requests.Timeout, requests.ConnectionError, requests.exceptions.ChunkedEncodingError):
                    pass  # Retry with bounded backoff. Do not log the prepared request or exception.
                except requests.RequestException:
                    raise SyncError("The request to Steam could not be completed.") from None
                if attempt == 2 or delay > 2:
                    raise SyncError("Steam is temporarily unavailable. Refresh will be available later.",
                                    retry_after=delay)
                self.sleep(max(delay, 0.5 * (2 ** attempt)))
