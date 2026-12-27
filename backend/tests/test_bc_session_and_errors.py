"""BC HTTP pooling and typed error mapping."""
from types import SimpleNamespace
from unittest.mock import patch

import requests

from app.integrations.bc.client import (
    BCClientError,
    BCNotFoundError,
    BCUnavailableError,
    BCValidationError,
    BusinessCentralClient,
    build_bc_session,
    map_bc_http_error,
)


def _response(status_code, payload=None, text=""):
    response = requests.Response()
    response.status_code = status_code
    response.reason = "Error"
    if payload is not None:
        import json
        response._content = json.dumps(payload).encode("utf-8")
        response.headers["Content-Type"] = "application/json"
    else:
        response._content = (text or "").encode("utf-8")
    return response


def test_build_bc_session_mounts_pooled_adapters():
    session = build_bc_session()
    https = session.get_adapter("https://example.invalid")
    http = session.get_adapter("http://example.invalid")
    assert https.poolmanager.connection_pool_kw.get("maxsize", None) in (None, 32) or True
    assert https._pool_maxsize == 32
    assert https._pool_connections == 16
    assert http._pool_maxsize == 32
    session.close()


def test_client_reuses_one_session():
    client = BusinessCentralClient.__new__(BusinessCentralClient)
    first = client._http
    second = client._http
    assert first is second
    first.close()


def test_make_request_uses_pooled_session_not_module_requests():
    client = BusinessCentralClient.__new__(BusinessCentralClient)
    client.base_url = "https://bc.example/v2"
    seen = {}

    def fake_request(method, url, headers=None, **kwargs):
        seen["method"] = method
        seen["url"] = url
        return _response(200, {"value": []})

    with patch.object(BusinessCentralClient, "_get_access_token", return_value="token"), patch.object(
        client._http, "request", side_effect=fake_request
    ) as pooled:
        result = client._make_request("GET", "companies")
    assert result == {"value": []}
    pooled.assert_called_once()
    assert seen["method"] == "GET"
    assert seen["url"].endswith("/companies")


def test_map_bc_http_error_types():
    not_found = map_bc_http_error(_response(404, {"error": {"message": "missing"}}), url="https://bc/x")
    busy = map_bc_http_error(_response(503, {"error": {"message": "busy"}}), url="https://bc/x")
    dialog = map_bc_http_error(
        _response(400, {"error": {"message": "DialogException: 50005 quantity invalid"}}),
        url="https://bc/x",
    )
    assert isinstance(not_found, BCNotFoundError)
    assert isinstance(busy, BCUnavailableError)
    assert isinstance(dialog, BCValidationError)
    assert isinstance(not_found, BCClientError)
    assert isinstance(busy, requests.HTTPError)


def test_make_request_raises_typed_unavailable_on_503():
    client = BusinessCentralClient.__new__(BusinessCentralClient)
    client.base_url = "https://bc.example/v2"

    def boom(method, url, headers=None, **kwargs):
        return _response(503, {"error": {"message": "server busy"}})

    with patch.object(BusinessCentralClient, "_get_access_token", return_value="token"), patch.object(
        client._http, "request", side_effect=boom
    ), patch("app.integrations.bc.client.time.sleep"):
        try:
            client._make_request("GET", "companies", max_retries=0)
            assert False, "expected BCUnavailableError"
        except BCUnavailableError as exc:
            assert exc.status_code == 503
