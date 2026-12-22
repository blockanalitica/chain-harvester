import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import ClientConnectorError, ClientResponseError, web

from chain_harvester_async.w3_provider import CustomAsyncHTTPProvider, CustomHTTPSessionManager


def _response(status, body, reason="Error"):
    return SimpleNamespace(
        status=status,
        reason=reason,
        headers={},
        request_info=None,
        history=(),
        read=AsyncMock(return_value=body),
    )


async def _post(response):
    manager = CustomHTTPSessionManager()
    manager.async_get_response_from_post_request = AsyncMock(return_value=response)
    return await manager.async_make_post_request("http://localhost:8545", b"{}")


async def test_ok_json_body_passes_through():
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "result": "0x1"}).encode()
    assert await _post(_response(200, body)) == body


async def test_error_status_with_json_body_passes_through():
    # Some RPCs return the JSON-RPC error payload with a non-200 status; web3 must
    # receive it so the caller sees the RPC's own error message.
    body = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": "header not found"}}
    ).encode()
    assert await _post(_response(500, body)) == body


async def test_error_status_with_empty_body_raises():
    # A bare 429 with an empty body must raise a retryable ClientError, not leak
    # into web3's JSON decoder as JSONDecodeError('').
    with pytest.raises(ClientResponseError) as exc_info:
        await _post(_response(429, b"", reason="Too Many Requests"))
    assert exc_info.value.status == 429
    assert "Too Many Requests" in exc_info.value.message


async def test_error_status_with_html_body_raises():
    with pytest.raises(ClientResponseError) as exc_info:
        await _post(_response(502, b"<html>Bad Gateway</html>", reason="Bad Gateway"))
    assert exc_info.value.status == 502
    assert "<html>Bad Gateway</html>" in exc_info.value.message


RESULT = json.dumps({"jsonrpc": "2.0", "id": 0, "result": "0x1"}).encode()


@pytest.fixture
def sleeps(monkeypatch):
    slept = []

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    return slept


def _provider(*outcomes):
    """A provider whose POSTs answer `outcomes` in order: a response, or an exception
    to raise."""
    provider = CustomAsyncHTTPProvider("http://localhost:8545")
    provider._request_session_manager.async_get_response_from_post_request = AsyncMock(
        side_effect=outcomes
    )
    return provider


def _posts(provider):
    return provider._request_session_manager.async_get_response_from_post_request.await_count


async def test_unavailable_node_is_retried_until_it_answers(sleeps):
    provider = _provider(
        _response(503, b"", reason="Service Unavailable"),
        _response(502, b"<html>Bad Gateway</html>", reason="Bad Gateway"),
        _response(429, b"", reason="Too Many Requests"),
        _response(200, RESULT),
    )
    response = await provider.make_request("eth_call", [{}, "latest"])
    assert response["result"] == "0x1"
    assert sleeps == [1, 2, 4]


async def test_unavailable_node_gives_up_after_about_a_minute(sleeps):
    provider = _provider(*[_response(503, b"", reason="Service Unavailable")] * 7)
    with pytest.raises(ClientResponseError) as exc_info:
        await provider.make_request("eth_call", [{}, "latest"])
    assert exc_info.value.status == 503
    assert _posts(provider) == 7
    assert sum(sleeps) == 63


COMPUTE_LIMIT = json.dumps(
    {"jsonrpc": "2.0", "id": 0, "error": {"code": 429, "message": "compute units exceeded"}}
).encode()


async def test_rate_limit_with_json_body_is_retried(sleeps):
    provider = _provider(
        _response(429, COMPUTE_LIMIT, reason="Too Many Requests"),
        _response(429, COMPUTE_LIMIT, reason="Too Many Requests"),
        _response(200, RESULT),
    )
    response = await provider.make_request("eth_call", [{}, "latest"])
    assert response["result"] == "0x1"
    assert sleeps == [1, 2]


async def test_rate_limit_that_never_lifts_raises_with_the_rpc_message(sleeps):
    provider = _provider(*[_response(429, COMPUTE_LIMIT, reason="Too Many Requests")] * 7)
    with pytest.raises(ClientResponseError) as exc_info:
        await provider.make_request("eth_getLogs", [{}])
    assert exc_info.value.status == 429
    assert "compute units exceeded" in exc_info.value.message
    assert _posts(provider) == 7


async def test_client_error_status_is_not_retried(sleeps):
    provider = _provider(_response(402, b"", reason="Payment Required"))
    with pytest.raises(ClientResponseError) as exc_info:
        await provider.make_request("eth_call", [{}, "latest"])
    assert exc_info.value.status == 402
    assert _posts(provider) == 1
    assert sleeps == []


async def test_failed_connection_is_retried(sleeps):
    connection_key = SimpleNamespace(ssl=None, host="localhost", port=8545)
    provider = _provider(
        ClientConnectorError(connection_key, OSError(111, "Connection refused")),
        _response(200, RESULT),
    )
    response = await provider.make_request("eth_call", [{}, "latest"])
    assert response["result"] == "0x1"
    assert _posts(provider) == 2


async def test_timeouts_keep_the_short_retry(sleeps):
    # multicall shrinks a batch only after a timeout reaches it: no minute-long wait.
    provider = _provider(*[TimeoutError()] * 3)
    with pytest.raises(TimeoutError):
        await provider.make_request("eth_call", [{}, "latest"])
    assert _posts(provider) == 3
    assert sleeps == [0.5, 1]


async def test_no_retry_configuration_means_no_retry(sleeps):
    provider = _provider(_response(503, b"", reason="Service Unavailable"))
    provider.exception_retry_configuration = None
    with pytest.raises(ClientResponseError):
        await provider.make_request("eth_call", [{}, "latest"])
    assert _posts(provider) == 1


async def test_retry_works_on_the_session_web3_builds_itself(sleeps):
    # With no session cached, web3 builds one with raise_for_status=True; a real
    # server proves the 503 still reaches our retry instead of raising inside aiohttp.
    statuses = iter([503, 200])

    async def rpc(request):
        body = await request.json()
        if next(statuses) == 503:
            return web.Response(status=503, body=b"")
        return web.json_response({"jsonrpc": "2.0", "id": body["id"], "result": "0x1"})

    app = web.Application()
    app.router.add_post("/", rpc)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    provider = CustomAsyncHTTPProvider(f"http://127.0.0.1:{port}")
    try:
        response = await provider.make_request("eth_call", [{}, "latest"])
    finally:
        await provider.disconnect()
        await runner.cleanup()
    assert response["result"] == "0x1"
    assert [seconds for seconds in sleeps if seconds] == [1]
