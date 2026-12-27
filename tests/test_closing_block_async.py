import logging
from datetime import UTC, date, datetime
from unittest.mock import AsyncMock, patch

import pytest

from chain_harvester.exceptions import ChainException
from chain_harvester_async.blocks import BlockStore
from chain_harvester_async.networks import (
    AvalancheMainnetChain,
    BaseMainnetChain,
    ElysiumMainnetChain,
    EthereumMainnetChain,
    FilecoinMainnetChain,
    GnosisMainnetChain,
    HyperliquidMainnetChain,
    LineaMainnetChain,
    OptimismMainnetChain,
    PlasmaMainnetChain,
    RobinhoodMainnetChain,
    TempoMainnetChain,
    TenderlyTestnetChain,
    XLayerMainnetChain,
)

RPC_NODES = {"ethereum": {"mainnet": "http://localhost:8545"}}

# Block n is mined at GENESIS + 2n seconds; the chain head is HEAD.
GENESIS = int(datetime(2026, 9, 25, tzinfo=UTC).timestamp())
HEAD = 50_000
# 2026-09-25 23:59:59: block 43_199 (23:59:58) closes the day, 43_200 opens the next.
END_OF_DAY = GENESIS + 86_399
CLOSING_BLOCK = 43_199


class FakeBlockStore(BlockStore):
    def __init__(self, closing_block=None):
        self.closing_block = closing_block
        self.saved = []

    async def get_block_by_number(self, chain_id, block_number):
        return None

    async def save_blocks(self, chain_id, blocks):
        pass

    async def get_closing_block(self, chain_id, for_date):
        return self.closing_block

    async def save_closing_block(self, chain_id, block):
        self.saved.append(block["number"])


@pytest.fixture
def chain(monkeypatch):
    chain = EthereumMainnetChain(
        rpc_nodes=RPC_NODES, etherscan_api_key="1234", block_store=FakeBlockStore()
    )
    chain.lookups = []

    async def get_block_info(block_number):
        if not 0 <= block_number <= HEAD:
            raise ValueError(f"block {block_number} does not exist")
        chain.lookups.append(block_number)
        timestamp = GENESIS + 2 * block_number
        return {
            "number": block_number,
            "timestamp": timestamp,
            "datetime": datetime.fromtimestamp(timestamp, tz=UTC),
        }

    async def get_latest_block_number(offset=None):
        return HEAD

    monkeypatch.setattr(chain, "get_block_info", get_block_info)
    monkeypatch.setattr(chain, "get_latest_block_number", get_latest_block_number)
    return chain


async def test_find_closing_block_accepts_the_right_answer_with_one_extra_lookup(chain):
    block = await chain.find_closing_block(END_OF_DAY, CLOSING_BLOCK)

    assert block["number"] == CLOSING_BLOCK
    assert chain.lookups == [CLOSING_BLOCK, CLOSING_BLOCK + 1, CLOSING_BLOCK]


@pytest.mark.parametrize(
    "looked_up",
    [
        CLOSING_BLOCK - 1,
        CLOSING_BLOCK - 172,  # an explorer index lagging ~6 minutes
        0,
        CLOSING_BLOCK + 1,
        CLOSING_BLOCK + 500,
        HEAD,
    ],
)
async def test_find_closing_block_corrects_a_wrong_answer(chain, looked_up):
    block = await chain.find_closing_block(END_OF_DAY, looked_up)

    assert block["number"] == CLOSING_BLOCK


async def test_find_closing_block_refuses_a_day_that_is_not_over(chain):
    with pytest.raises(ChainException, match="not over"):
        await chain.find_closing_block(GENESIS + 2 * HEAD + 10, HEAD - 3)


async def test_find_closing_block_refuses_a_time_before_the_first_block(chain):
    with pytest.raises(ChainException, match="at or before"):
        await chain.find_closing_block(GENESIS - 1, 10)


async def test_get_closing_block_info_saves_the_corrected_block(chain, monkeypatch):
    async def lagging_lookup(timestamp):
        return CLOSING_BLOCK - 172

    monkeypatch.setattr(chain, "get_closest_block_before_timestamp", lagging_lookup)

    block = await chain.get_closing_block_info(date(2026, 9, 25))

    assert block["number"] == CLOSING_BLOCK
    assert chain.block_store.saved == [CLOSING_BLOCK]


def explorer_returns(response):
    return patch(
        "chain_harvester_async.mixins.etherscan.retry_get_json", AsyncMock(return_value=response)
    )


def explorer_responds(*responses):
    return patch(
        "chain_harvester_async.mixins.etherscan.retry_get_json", AsyncMock(side_effect=responses)
    )


def defillama_returns(block_number):
    return patch(
        "chain_harvester_async.adapters.defillama.retry_get_json",
        AsyncMock(return_value={"height": block_number, "timestamp": GENESIS + 2 * block_number}),
    )


@pytest.mark.parametrize(
    "response",
    [
        {
            "status": "0",
            "message": "NOTOK",
            "result": "Free API access is not supported for this chain.",
        },
        {"status": "1", "message": "OK", "result": "Error! No closest block found"},
    ],
)
async def test_get_closest_block_before_timestamp_falls_back_to_defillama(chain, response):
    with explorer_returns(response), defillama_returns(CLOSING_BLOCK) as defillama:
        assert await chain.get_closest_block_before_timestamp(END_OF_DAY) == CLOSING_BLOCK

    defillama.assert_awaited_once_with(f"https://coins.llama.fi/block/ethereum/{END_OF_DAY}")


async def test_get_closest_block_before_timestamp_logs_the_fallback_at_info(chain, caplog):
    response = {"status": "0", "message": "NOTOK", "result": "Invalid API Key"}
    with (
        caplog.at_level(logging.INFO, logger="chain_harvester_async.chain"),
        explorer_returns(response),
        defillama_returns(CLOSING_BLOCK),
    ):
        await chain.get_closest_block_before_timestamp(END_OF_DAY)

    assert [(r.levelname, "Invalid API Key" in r.message) for r in caplog.records] == [
        ("INFO", True)
    ]


async def test_get_closest_block_before_timestamp_uses_explorer(chain):
    response = {"status": "1", "message": "OK", "result": str(CLOSING_BLOCK)}
    with explorer_returns(response), defillama_returns(0) as defillama:
        assert await chain.get_closest_block_before_timestamp(END_OF_DAY) == CLOSING_BLOCK

    defillama.assert_not_awaited()


async def test_get_closing_block_info_falls_back_to_defillama(chain):
    response = {"status": "0", "message": "NOTOK", "result": "Invalid API Key"}
    with explorer_returns(response), defillama_returns(CLOSING_BLOCK - 3):
        block = await chain.get_closing_block_info(date(2026, 9, 25))

    assert block["number"] == CLOSING_BLOCK


RATE_LIMITED = {
    "status": "0",
    "message": "NOTOK",
    "result": "Max calls per sec rate limit reached (3/sec)",
}


def no_sleep():
    return patch("chain_harvester_async.mixins.etherscan.asyncio.sleep", AsyncMock())


async def test_get_closest_block_before_timestamp_retries_etherscan_rate_limit(chain):
    responses = [RATE_LIMITED, RATE_LIMITED, {"status": "1", "result": str(CLOSING_BLOCK)}]
    with (
        explorer_responds(*responses) as explorer,
        no_sleep() as sleep,
        defillama_returns(0) as defillama,
    ):
        assert await chain.get_closest_block_before_timestamp(END_OF_DAY) == CLOSING_BLOCK

    assert explorer.await_count == 3
    delays = [call.args[0] for call in sleep.await_args_list]
    assert 1 <= delays[0] < 2
    assert 2 <= delays[1] < 3
    defillama.assert_not_awaited()


async def test_get_closest_block_before_timestamp_falls_back_after_etherscan_rate_limit(chain):
    with (
        explorer_returns(RATE_LIMITED) as explorer,
        no_sleep() as sleep,
        defillama_returns(CLOSING_BLOCK) as defillama,
    ):
        assert await chain.get_closest_block_before_timestamp(END_OF_DAY) == CLOSING_BLOCK

    assert explorer.await_count == 5
    assert sleep.await_count == 4
    defillama.assert_awaited_once_with(f"https://coins.llama.fi/block/ethereum/{END_OF_DAY}")


async def test_get_abi_from_source_retries_etherscan_rate_limit(chain):
    responses = [RATE_LIMITED, {"status": "1", "result": "[]"}]
    with (
        explorer_responds(*responses) as explorer,
        no_sleep(),
    ):
        assert await chain.get_abi_from_source("0xabc") == []

    assert explorer.await_count == 2


async def test_base_uses_defillama_not_blockscout():
    chain = BaseMainnetChain(rpc="http://localhost:8545", blockscout_api_key="key")
    with (
        patch(
            "chain_harvester_async.mixins.blockscout.retry_get_json",
            AsyncMock(return_value={"status": "1", "result": "1"}),
        ) as blockscout,
        defillama_returns(CLOSING_BLOCK) as defillama,
    ):
        assert await chain.get_closest_block_before_timestamp(END_OF_DAY) == CLOSING_BLOCK

    blockscout.assert_not_awaited()
    defillama.assert_awaited_once_with(f"https://coins.llama.fi/block/base/{END_OF_DAY}")


@pytest.mark.parametrize(
    ("chain_class", "name"),
    [
        (FilecoinMainnetChain, "filecoin"),
        (GnosisMainnetChain, "gnosis"),
        (HyperliquidMainnetChain, "hyperliquid"),
        (LineaMainnetChain, "linea"),
        (OptimismMainnetChain, "optimism"),
        (PlasmaMainnetChain, "plasma"),
        (TempoMainnetChain, "tempo"),
        (XLayerMainnetChain, "xlayer"),
    ],
)
async def test_get_closest_block_before_timestamp_uses_defillama(chain_class, name):
    chain = chain_class(rpc="http://localhost:8545")
    with (
        patch.object(chain, "get_explorer_block_before_timestamp", AsyncMock()) as explorer,
        defillama_returns(CLOSING_BLOCK) as defillama,
    ):
        assert await chain.get_closest_block_before_timestamp(END_OF_DAY) == CLOSING_BLOCK

    explorer.assert_not_awaited()
    defillama.assert_awaited_once_with(f"https://coins.llama.fi/block/{name}/{END_OF_DAY}")


@pytest.mark.parametrize(
    ("chain_class", "mixin", "response"),
    [
        (
            AvalancheMainnetChain,
            "routescan",
            {"status": "0", "message": "NOTOK", "result": "Error! No closest block found"},
        ),
        (
            AvalancheMainnetChain,
            "routescan",
            {"status": "0", "message": "NOTOK", "result": None},
        ),
        (
            RobinhoodMainnetChain,
            "blockscout",
            {"status": "0", "message": "Block does not exist", "result": None},
        ),
        (
            ElysiumMainnetChain,
            "kinetiq",
            {"status": "0", "message": "Block does not exist", "result": None},
        ),
    ],
)
async def test_explorer_failures_fall_back_to_defillama(chain_class, mixin, response):
    chain = chain_class(rpc="http://localhost:8545")
    with (
        patch(
            f"chain_harvester_async.mixins.{mixin}.retry_get_json",
            AsyncMock(return_value=response),
        ),
        defillama_returns(CLOSING_BLOCK) as defillama,
    ):
        assert await chain.get_closest_block_before_timestamp(END_OF_DAY) == CLOSING_BLOCK

    defillama.assert_awaited_once_with(f"https://coins.llama.fi/block/{chain.chain}/{END_OF_DAY}")


async def test_get_closest_block_before_timestamp_fails_without_a_lookup():
    chain = TenderlyTestnetChain(
        rpc="http://localhost:8545", account="a", project="p", testnet_id="t", api_key="k"
    )
    with defillama_returns(CLOSING_BLOCK) as defillama, pytest.raises(NotImplementedError):
        await chain.get_closest_block_before_timestamp(END_OF_DAY)

    defillama.assert_not_awaited()
