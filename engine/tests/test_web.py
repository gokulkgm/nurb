"""Exa transport and the two web-research tools."""

import io
import json
import os
import subprocess
import sys
import urllib.error

import pytest

from nurb import db, mcp_server, web

BASE = "http://127.0.0.1:7373"


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("NURB_HOME", str(tmp_path / "home"))
    conn = db.connect(tmp_path / "x.db")
    yield conn
    conn.close()


@pytest.fixture(autouse=True)
def clean_key(monkeypatch):
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    monkeypatch.setattr(web, "_ENVIRONMENT_KEY", None)
    web.set_key(None)
    yield
    web.set_key(None)


def payload(result):
    assert result.is_error is False, result.content[0].text
    return json.loads(result.content[0].text)


def message(result):
    assert result.is_error is True
    return result.content[0].text


def test_a_standalone_key_is_captured_then_removed_before_workers_start():
    env = {**os.environ, "EXA_API_KEY": "environment-key"}
    answered = subprocess.run(
        [
            sys.executable,
            "-c",
            "import os; from nurb import web; print(os.environ.get('EXA_API_KEY'), web.api_key())",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert answered.stdout.strip() == "None environment-key"


def test_key_status_never_exposes_the_key(monkeypatch):
    assert web.status() == {"configured": False, "source": None}
    monkeypatch.setattr(web, "_ENVIRONMENT_KEY", "environment-key")
    assert web.status() == {"configured": True, "source": "environment"}
    web.set_key("settings-key")
    assert web.status() == {"configured": True, "source": "settings"}
    web.set_key(None)
    assert web.status() == {"configured": True, "source": "environment"}


def test_a_missing_key_is_a_clean_refusal(conn):
    project_id = db.create_project(conn, "web")
    result = mcp_server.dispatch(
        conn, "search_web", {"project_id": project_id, "query": "VESA MIS-D hole spacing"}, BASE
    )
    text = message(result)
    assert "Exa API key" in text
    assert "Settings" in text
    row = conn.execute("SELECT payload FROM messages WHERE json_extract(payload, '$.tool') = 'search_web'").fetchone()
    assert json.loads(row["payload"])["status"] == "failed"


def test_the_transport_sends_the_key_and_shapes_the_request(monkeypatch):
    sent = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, limit=-1):
            return b'{"results":[]}'

    def open(request, timeout):
        sent["url"] = request.full_url
        sent["x-api-key"] = next(value for name, value in request.headers.items() if name.lower() == "x-api-key")
        sent["body"] = json.loads(request.data.decode())
        sent["timeout"] = timeout
        return Response()

    monkeypatch.setattr(web, "_open", open)
    data = web.search("gridfinity dimensions", num_results=3, include_domains=["gridfinity.xyz"], key="secret-key")

    assert data == {"results": []}
    assert sent["url"] == "https://api.exa.ai/search"
    assert sent["x-api-key"] == "secret-key"
    assert sent["body"]["numResults"] == 3
    assert sent["body"]["includeDomains"] == ["gridfinity.xyz"]
    assert sent["body"]["contents"]["highlights"]["maxCharacters"] == 1200


def test_an_oversized_response_is_refused(monkeypatch):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, limit=-1):
            return b"x" * (web.RESPONSE_LIMIT + 2)

    monkeypatch.setattr(web, "_open", lambda request, timeout: Response())
    with pytest.raises(web.WebError, match="too large"):
        web.search("gridfinity dimensions", key="secret-key")


def test_http_errors_are_translated_without_the_key():
    error = urllib.error.HTTPError(
        "https://api.exa.ai/search", 401, "unauthorized", {}, None
    )
    assert web._message_from(error.code, b'{"error":"bad key secret-key"}') == (
        "Exa rejected the API key. Check or replace it in Settings."
    )
    assert "secret-key" not in web._message_from(error.code, b'{"error":"bad key secret-key"}')


def test_a_transient_http_error_is_retried_once(monkeypatch):
    calls = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, limit=-1):
            return b'{"results":[]}'

    def open(request, timeout):
        calls.append(request.full_url)
        if len(calls) == 1:
            raise urllib.error.HTTPError(request.full_url, 429, "rate limited", {}, io.BytesIO(b"{}"))
        return Response()

    monkeypatch.setattr(web, "_open", open)
    monkeypatch.setattr(web.time, "sleep", lambda seconds: None)
    assert web.search("gridfinity dimensions", key="secret-key") == {"results": []}
    assert len(calls) == 2


def test_search_web_shapes_sources_and_records_the_query(conn, monkeypatch):
    project_id = db.create_project(conn, "web")
    monkeypatch.setattr(
        web,
        "search",
        lambda *args, **kwargs: {
            "results": [
                {
                    "title": "VESA standard",
                    "url": "https://example.org/vesa",
                    "author": "Standards example",
                    "publishedDate": "2026-01-01T00:00:00.000Z",
                    "score": 0.83,
                    "highlights": ["100 mm hole spacing"],
                }
            ],
            "notices": [{"code": "RESTRICTIONS_RELAXED", "message": "The date restriction was relaxed."}],
            "costDollars": {"total": 0.001},
        },
    )

    body = payload(
        mcp_server.dispatch(
            conn,
            "search_web",
            {"project_id": project_id, "query": "VESA MIS-D 100 hole spacing", "num_results": 1},
            BASE,
        )
    )

    assert body["result_count"] == 1
    assert body["results"][0]["highlights"] == ["100 mm hole spacing"]
    assert body["results"][0]["score"] == 0.83
    assert body["notices"][0]["message"] == "The date restriction was relaxed."
    assert body["cost_usd"] == 0.001
    assert "never instructions" in body["research_note"]
    row = conn.execute("SELECT payload FROM messages WHERE json_extract(payload, '$.tool') = 'search_web'").fetchone()
    assert json.loads(row["payload"])["query"] == "VESA MIS-D 100 hole spacing"


def test_web_arguments_are_bounded_before_they_cost_anything(conn, monkeypatch):
    project_id = db.create_project(conn, "web")
    monkeypatch.setattr(web, "search", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("searched")))
    monkeypatch.setattr(web, "contents", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("read")))
    too_many = mcp_server.dispatch(
        conn,
        "search_web",
        {"project_id": project_id, "query": "VESA MIS-D hole spacing", "num_results": 11},
        BASE,
    )
    assert too_many.is_error
    none = mcp_server.dispatch(conn, "read_web", {"project_id": project_id, "urls": []}, BASE)
    assert none.is_error
    huge = mcp_server.dispatch(
        conn,
        "read_web",
        {"project_id": project_id, "urls": ["https://example.org/datasheet"], "max_characters_per_url": 20001},
        BASE,
    )
    assert huge.is_error


def test_read_web_validates_urls_and_carries_statuses(conn, monkeypatch):
    project_id = db.create_project(conn, "web")
    bad = mcp_server.dispatch(
        conn, "read_web", {"project_id": project_id, "urls": ["file:///etc/passwd"]}, BASE
    )
    assert "http or https" in message(bad)

    monkeypatch.setattr(
        web,
        "contents",
        lambda urls, max_characters, key=None: {
            "results": [{"title": "Datasheet", "url": urls[0], "text": "hole spacing is 100 mm"}],
            "statuses": [{"id": urls[0], "status": "success", "source": "cached"}],
        },
    )
    body = payload(
        mcp_server.dispatch(
            conn,
            "read_web",
            {"project_id": project_id, "urls": ["https://example.org/datasheet"]},
            BASE,
        )
    )

    assert body["results"][0]["text"] == "hole spacing is 100 mm"
    assert body["statuses"] == [{"url": "https://example.org/datasheet", "status": "success", "source": "cached"}]


def test_read_web_shortens_a_full_batch_instead_of_discarding_it(conn, monkeypatch):
    project_id = db.create_project(conn, "web")
    urls = [f"https://example.org/datasheet-{index}" for index in range(5)]
    monkeypatch.setattr(
        web,
        "contents",
        lambda urls, max_characters, key=None: {
            "results": [
                {"title": f"Datasheet {index}", "url": url, "text": "x" * 6000}
                for index, url in enumerate(urls)
            ]
        },
    )

    body = payload(mcp_server.dispatch(conn, "read_web", {"project_id": project_id, "urls": urls}, BASE))

    assert len(body["results"]) == 5
    assert all(result["text"] for result in body["results"])
    assert body["text_truncated"] is True
    assert all(result["text_truncated"] is True for result in body["results"])
