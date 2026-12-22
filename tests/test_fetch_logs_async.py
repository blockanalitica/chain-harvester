import itertools
from unittest.mock import AsyncMock

import pytest
from web3.exceptions import Web3RPCError

from chain_harvester_async.chain import Chain

RPC_NODES = {
    "ethereum": {
        "mainnet": "http://localhost:8545",
    },
}


def make_chain():
    return Chain(
        chain="ethereum",
        network="mainnet",
        rpc="http://localhost:8545",
        step=10_000,
    )


async def collect_logs(chain, from_block, to_block):
    return [log async for log in chain._fetch_logs_from_rpc([], from_block, to_block)]


async def test_fetch_logs_single_block_range_terminates(monkeypatch):
    """from_block == to_block is a 1-block range: one request, no infinite loop."""
    chain = make_chain()
    get_logs = AsyncMock(return_value=[])
    eth = type("Eth", (), {"get_logs": get_logs})()
    monkeypatch.setattr(chain, "_w3", type("W3", (), {"eth": eth})())

    logs = await collect_logs(chain, 100, 100)

    assert logs == []
    assert get_logs.await_count == 1
    filters = get_logs.await_args.args[0]
    assert filters["fromBlock"] == hex(100)
    assert filters["toBlock"] == hex(100)


async def test_fetch_logs_chunks_cover_full_inclusive_range(monkeypatch):
    """Windows advance past the fetched end_block and cover [from, to] exactly once."""
    chain = make_chain()
    chain.step = 10
    seen = []

    async def fake_get_logs(filters):
        seen.append((int(filters["fromBlock"], 16), int(filters["toBlock"], 16)))
        return []

    eth = type("Eth", (), {"get_logs": staticmethod(fake_get_logs)})()
    monkeypatch.setattr(chain, "_w3", type("W3", (), {"eth": eth})())

    await collect_logs(chain, 0, 24)

    assert seen == [(0, 9), (10, 19), (20, 24)]


async def test_fetch_raw_logs_yields_undecoded_logs_with_filters(monkeypatch):
    """Public API passes address + topics through and yields logs untouched."""
    chain = make_chain()
    topic = "0x" + "11" * 32
    raw = [{"address": "0x" + "ab" * 20, "topics": [topic], "data": "0x"}]
    get_logs = AsyncMock(return_value=raw)
    eth = type("Eth", (), {"get_logs": get_logs})()
    monkeypatch.setattr(chain, "_w3", type("W3", (), {"eth": eth})())

    logs = [log async for log in chain.fetch_raw_logs(["0x" + "ab" * 20], 5, 7, topics=[[topic]])]

    assert logs == raw
    filters = get_logs.await_args.args[0]
    assert filters["topics"] == [[topic]]
    assert filters["fromBlock"] == hex(5)
    assert filters["toBlock"] == hex(7)


def rpc_error(code, message):
    return Web3RPCError(message, rpc_response={"error": {"code": code, "message": message}})


def fake_node(monkeypatch, chain, reject):
    served, rejected = [], []

    async def get_logs(filters):
        window = (int(filters["fromBlock"], 16), int(filters["toBlock"], 16))
        error = reject(*window)
        if error:
            rejected.append(window)
            raise error
        served.append(window)
        return []

    eth = type("Eth", (), {"get_logs": staticmethod(get_logs)})()
    monkeypatch.setattr(chain, "_w3", type("W3", (), {"eth": eth})())
    return served, rejected


def assert_covers(served, from_block, to_block):
    assert served[0][0] == from_block
    assert served[-1][1] == to_block
    assert all(after[0] == before[1] + 1 for before, after in itertools.pairwise(served))


async def test_fetch_raw_logs_keeps_the_step_with_hypersync_on(monkeypatch):
    chain = make_chain()
    chain.step = 10
    chain.use_hypersync = True
    served, _ = fake_node(monkeypatch, chain, lambda a, b: None)

    assert [log async for log in chain.fetch_raw_logs([], 0, 24)] == []

    assert served == [(0, 9), (10, 19), (20, 24)]


async def test_step_grows_back_after_a_dense_block(monkeypatch):
    chain = make_chain()

    def reject(start, end):
        if start <= 5_000 <= end and end - start >= 100:
            return rpc_error(
                -32602,
                "Log response size exceeded. this block range should work: "
                f"[{hex(start)}, {hex(start + 99)}]",
            )

    served, _ = fake_node(monkeypatch, chain, reject)
    await collect_logs(chain, 0, 999_999)

    assert_covers(served, 0, 999_999)
    assert served[-2][1] - served[-2][0] + 1 == 10_000
    assert len(served) < 200


async def test_step_stays_at_a_hard_block_range_limit(monkeypatch):
    chain = make_chain()

    def reject(start, end):
        if end - start >= 10:
            return rpc_error(-32600, "Under the Free tier plan, up to a 10 block range")

    served, rejected = fake_node(monkeypatch, chain, reject)
    await collect_logs(chain, 0, 999)

    assert_covers(served, 0, 999)
    assert len(served) == 100
    assert len(rejected) == 1


@pytest.mark.parametrize("code", [-32005, -32000, -32602])
async def test_too_many_results_shrinks_the_range(monkeypatch, code):
    chain = make_chain()

    def reject(start, end):
        if end - start >= 1_000:
            return rpc_error(code, "query returned more than 10000 results")

    served, _ = fake_node(monkeypatch, chain, reject)
    await collect_logs(chain, 0, 99_999)

    assert_covers(served, 0, 99_999)


@pytest.mark.parametrize(
    "hint",
    ["this block range should work: [0x0, 0x270f]", "header not found 0xffff for 0x01"],
)
async def test_an_unusable_range_hint_halves_the_range(monkeypatch, hint):
    chain = make_chain()

    def reject(start, end):
        if end - start >= 5_000:
            return rpc_error(-32602, f"Log response size exceeded. {hint}")

    served, rejected = fake_node(monkeypatch, chain, reject)
    await collect_logs(chain, 0, 9_998)

    assert rejected == [(0, 9_998)]
    assert served == [(0, 4_998), (4_999, 9_997), (9_998, 9_998)]


async def test_a_short_last_window_shrinks_from_its_own_size(monkeypatch):
    chain = make_chain()

    def reject(start, end):
        if start >= 10_000 and end - start >= 30:
            return rpc_error(-32005, "query returned more than 10000 results")

    served, _ = fake_node(monkeypatch, chain, reject)
    await collect_logs(chain, 0, 10_099)

    assert_covers(served, 0, 10_099)


async def test_a_range_that_always_fails_still_raises(monkeypatch):
    chain = make_chain()
    _, rejected = fake_node(monkeypatch, chain, lambda a, b: rpc_error(-32000, "header not found"))

    with pytest.raises(Web3RPCError, match="header not found"):
        await collect_logs(chain, 0, 99_999)

    assert len(rejected) == 7
