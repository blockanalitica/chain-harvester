import asyncio

import pytest

from chain_harvester.exceptions import ChainException
from chain_harvester_async import blocks as blocks_module
from chain_harvester_async.blocks import fetch_blocks_from_rpc
from chain_harvester_async.chain import Chain


def block_answer(number):
    return {
        "id": number,
        "result": {
            "number": hex(number),
            "timestamp": hex(1_000 + number),
            "hash": "0x" + "ab" * 32,
        },
    }


def throttled(number):
    return {"id": number, "error": {"code": 429, "message": "compute units exceeded"}}


@pytest.fixture
def sleeps(monkeypatch):
    slept = []

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    return slept


def fake_rpc(monkeypatch, answer):
    requests = []

    async def post(url, json, headers):
        requests.append(sorted(item["id"] for item in json))
        return [answer(item["id"], len(requests)) for item in json]

    monkeypatch.setattr(blocks_module, "retry_post_json", post)
    return requests


async def test_throttled_blocks_are_asked_for_again(monkeypatch, sleeps):
    requests = fake_rpc(
        monkeypatch,
        lambda n, attempt: throttled(n) if n > 1 and attempt < 3 else block_answer(n),
    )

    blocks = await fetch_blocks_from_rpc("http://rpc", {1, 2, 3})

    assert {n: block["timestamp"] for n, block in blocks.items()} == {1: 1001, 2: 1002, 3: 1003}
    assert requests == [[1, 2, 3], [2, 3], [2, 3]]
    assert sleeps == [1, 2]


async def test_other_block_errors_are_not_retried(monkeypatch, sleeps):
    requests = fake_rpc(
        monkeypatch, lambda n, _: {"id": n, "error": {"code": -32000, "message": "no block"}}
    )

    assert await fetch_blocks_from_rpc("http://rpc", {1}) == {}
    assert requests == [[1]]
    assert sleeps == []


async def test_events_name_the_blocks_that_could_not_be_fetched(monkeypatch, sleeps, tmp_path):
    chain = Chain(chain="ethereum", network="mainnet", rpc="http://rpc", abis_path=str(tmp_path))
    requests = fake_rpc(monkeypatch, lambda n, _: throttled(n))

    async def events(*_):
        yield {"blockNumber": 5}

    monkeypatch.setattr(chain, "_fetch_events_from_rpc", events)

    with pytest.raises(ChainException, match="5"):
        [event async for event in chain.fetch_events([], 0, 10)]
    assert len(requests) == 7
