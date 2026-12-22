import asyncio
import json
import socket
import struct
from contextlib import asynccontextmanager

import pytest
from aiohttp import ClientConnectorError, ServerDisconnectedError
from web3.types import RPCEndpoint

from chain_harvester_async import w3_provider
from chain_harvester_async.chain import Chain


@pytest.fixture(autouse=True)
def no_delay(monkeypatch):
    monkeypatch.setattr(w3_provider, "DISCONNECT_RETRY_DELAYS", (0, 0), raising=False)


class Node:
    def __init__(self, should_drop, reset=False, delay=0):
        self.should_drop = should_drop
        self.reset = reset
        self.delay = delay
        self.connections = 0
        self.requests = 0

    async def handle(self, reader, writer):
        self.connections += 1
        connection, request = self.connections, 0
        try:
            while head := await reader.readuntil(b"\r\n\r\n"):
                length = next(
                    int(line.split(b":")[1])
                    for line in head.splitlines()
                    if line.lower().startswith(b"content-length")
                )
                sent = json.loads(await reader.readexactly(length))
                request += 1
                self.requests += 1
                await asyncio.sleep(self.delay)
                if self.should_drop(connection, request):
                    if self.reset:
                        writer.get_extra_info("socket").setsockopt(
                            socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
                        )
                    break
                calls = sent if isinstance(sent, list) else [sent]
                answers = [{"jsonrpc": "2.0", "id": c["id"], "result": "0x10"} for c in calls]
                body = json.dumps(answers if isinstance(sent, list) else answers[0]).encode()
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    b"Content-Length: %d\r\n\r\n%s" % (len(body), body)
                )
                await writer.drain()
        except asyncio.IncompleteReadError:
            pass
        finally:
            writer.close()


@asynccontextmanager
async def connected_chain(tmp_path, should_drop=lambda connection, request: False, **options):
    node = Node(should_drop, **options)
    server = await asyncio.start_server(node.handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    chain = Chain(
        chain="ethereum",
        network="mainnet",
        rpc=f"http://127.0.0.1:{port}",
        abis_path=str(tmp_path),
    )
    try:
        async with chain:
            yield chain, node
    finally:
        server.close()


async def test_sequential_calls_share_one_connection(tmp_path):
    async with connected_chain(tmp_path) as (chain, node):
        for _ in range(5):
            assert await chain.eth.get_block_number() == 16

    assert node.requests == 5
    assert node.connections == 1


def second_request_dropped(connection, request):
    return connection == 1 and request == 2


@pytest.mark.parametrize("reset", [False, True])
async def test_call_on_a_dropped_connection_is_sent_again(tmp_path, reset):
    async with connected_chain(tmp_path, second_request_dropped, reset=reset) as (chain, node):
        assert await chain.eth.get_block_number() == 16
        assert await chain.eth.get_block_number() == 16

    assert node.connections == 2


async def test_calls_web3_never_retries_survive_a_dropped_connection(tmp_path):
    async with connected_chain(tmp_path, second_request_dropped) as (chain, _):
        await chain.eth.get_block_number()
        trace = await chain.w3.provider.make_request(RPCEndpoint("debug_traceTransaction"), [])

    async with connected_chain(tmp_path, second_request_dropped) as (chain, _):
        await chain.eth.get_block_number()
        batch = await chain.w3.provider.make_batch_request([("eth_call", []), ("eth_call", [])])

    assert trace["result"] == "0x10"
    assert [answer["result"] for answer in batch] == ["0x10", "0x10"]


async def test_a_node_that_always_disconnects_raises(tmp_path):
    async with connected_chain(tmp_path, lambda connection, request: True) as (chain, node):
        with pytest.raises(ServerDisconnectedError):
            await chain.eth.get_block_number()

    assert node.requests == 3


async def test_refused_connection_is_left_to_the_provider_retry(monkeypatch):
    attempts = []

    async def refuse(*args, **kwargs):
        attempts.append(1)
        raise ClientConnectorError(None, OSError(111, "Connection refused"))

    monkeypatch.setattr(
        w3_provider.HTTPSessionManager, "async_get_response_from_post_request", refuse
    )
    with pytest.raises(ClientConnectorError):
        await w3_provider.CustomHTTPSessionManager().async_make_post_request("http://rpc", b"{}")

    assert len(attempts) == 1


@pytest.mark.parametrize("close_during_retry_delay", [False, True])
async def test_calls_in_flight_are_not_resent_once_the_chain_is_closed(
    tmp_path, monkeypatch, close_during_retry_delay
):
    if close_during_retry_delay:
        monkeypatch.setattr(w3_provider, "DISCONNECT_RETRY_DELAYS", (0.2, 0.2))
    async with connected_chain(
        tmp_path, lambda connection, request: close_during_retry_delay, delay=0.05
    ) as (chain, node):
        calls = [asyncio.create_task(chain.eth.get_block_number()) for _ in range(3)]
        while node.requests < 3:
            await asyncio.sleep(0.01)
        if close_during_retry_delay:
            await asyncio.sleep(0.1)
        await chain.aclose()
        results = await asyncio.gather(*calls, return_exceptions=True)

        assert [type(result) for result in results] == [ServerDisconnectedError] * 3
        assert node.requests == 3
        assert len(chain.w3.provider._request_session_manager.session_cache) == 0
