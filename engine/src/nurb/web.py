"""Web research through Exa.

The serve owns these calls: part code never gets network access, and the API key never
enters SQLite, a transcript, or a tool result. The key lives in memory here after the
desktop hands it over, with EXA_API_KEY as the standalone fallback.
"""

import json
import os
import threading
import time
import urllib.error
import urllib.request

API = "https://api.exa.ai"
TIMEOUT_SECONDS = 20
RESPONSE_LIMIT = 2**20
ERROR_LIMIT = 300

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect with the API key attached."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)
_runtime_key = None
_key_lock = threading.Lock()
# Read the standalone key once, then take it out of the process environment: the
# build worker inherits its parent's environment, and part code must never see it.
_ENVIRONMENT_KEY = os.environ.pop("EXA_API_KEY", None)


class WebError(Exception):
    """What the model is told when web research cannot answer."""


def _clean_key(key):
    key = (key or "").strip()
    if not key:
        return None
    if any(ord(mark) < 33 or ord(mark) > 126 for mark in key):
        raise WebError("the Exa API key must be one line of ASCII characters without spaces")
    return key


def set_key(key):
    """Keep one runtime key, or clear it with None/empty."""
    global _runtime_key
    cleaned = _clean_key(key)
    with _key_lock:
        _runtime_key = cleaned


def _environment_key():
    return _clean_key(_ENVIRONMENT_KEY)


def api_key():
    with _key_lock:
        if _runtime_key:
            return _runtime_key
    return _environment_key()


def status():
    with _key_lock:
        runtime = bool(_runtime_key)
    if runtime:
        return {"configured": True, "source": "settings"}
    if _environment_key():
        return {"configured": True, "source": "environment"}
    return {"configured": False, "source": None}


def _key_or_refuse(key=None):
    key = _clean_key(key) or api_key()
    if key is None:
        raise WebError(
            "web search is not set up: add an Exa API key in Settings under Agents, "
            "or set EXA_API_KEY before starting the nurb engine"
        )
    return key


def _message_from(status_code, body):
    try:
        data = json.loads(body or b"{}")
    except (TypeError, ValueError):
        data = {}
    error = data.get("error") if isinstance(data, dict) else None
    if not isinstance(error, str) or not error.strip():
        error = f"HTTP {status_code}"
    error = " ".join(error.split())[:ERROR_LIMIT]
    if status_code == 401:
        return "Exa rejected the API key. Check or replace it in Settings."
    if status_code == 402:
        return "the Exa account has no available credit or budget"
    if status_code == 429:
        return "Exa rate limit reached; wait a moment and try again"
    if status_code >= 500:
        return f"Exa is unavailable right now ({error}); try again"
    return f"Exa refused the request: {error}"


def _open(request, timeout):
    return _OPENER.open(request, timeout=timeout)


def _post(path, payload, key=None, timeout=TIMEOUT_SECONDS):
    key = _key_or_refuse(key)
    body = json.dumps(payload, separators=(",", ":")).encode()
    raw = None
    for attempt in range(2):
        request = urllib.request.Request(
            f"{API}{path}",
            data=body,
            method="POST",
            headers={
                "x-api-key": key,
                "Content-Type": "application/json",
                "User-Agent": "nurb",
            },
        )
        try:
            with _open(request, timeout) as response:
                raw = response.read(RESPONSE_LIMIT + 1)
            break
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read(ERROR_LIMIT * 4)
            except OSError:
                detail = b""
            if attempt == 0 and exc.code in (429, 500, 502, 503, 504):
                time.sleep(0.75)
                continue
            raise WebError(_message_from(exc.code, detail)) from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise WebError("could not reach Exa. Check the internet connection and try again.") from None
    if len(raw) > RESPONSE_LIMIT:
        raise WebError("Exa sent too large a response; narrow the request and try again")
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        raise WebError("Exa sent an unreadable response") from None
    if not isinstance(data, dict):
        raise WebError("Exa sent an unreadable response")
    return data


def search(query, num_results=5, include_domains=None, key=None):
    payload = {
        "query": query,
        "type": "auto",
        "numResults": num_results,
        "contents": {
            "highlights": {"query": query, "maxCharacters": 1200},
        },
    }
    if include_domains:
        payload["includeDomains"] = include_domains
    return _post("/search", payload, key=key)


def contents(urls, max_characters, key=None):
    payload = {
        "urls": urls,
        "text": {
            "maxCharacters": max_characters,
            "verbosity": "compact",
            "linkStyle": "citation",
        },
    }
    return _post("/contents", payload, key=key)


def check_key(key):
    """Prove one key can make an authenticated request. This costs one tiny search."""
    _post("/search", {"query": "Exa API", "type": "auto", "numResults": 1}, key=key)
    return True
