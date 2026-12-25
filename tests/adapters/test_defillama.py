from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from chain_harvester.adapters import defillama
from chain_harvester_async.adapters import defillama as defillama_async

USDC = "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48"
SOLANA_USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"

LOOKUPS = [
    pytest.param("ethereum", USDC, id="checksummed"),
    pytest.param("ethereum", USDC.lower(), id="lowercase"),
    pytest.param("solana", SOLANA_USDC, id="solana"),
]


@pytest.mark.parametrize(("network", "address"), LOOKUPS)
def test_price_is_found_for_any_address_case(monkeypatch, network, address):
    response = {"coins": {f"{network}:{address}": {"price": 1.01}}}
    monkeypatch.setattr(defillama, "retry_get_json", MagicMock(return_value=response))

    assert defillama.get_price_for_timestamp(address, 1, network) == Decimal("1.01")


@pytest.mark.parametrize(("network", "address"), LOOKUPS)
async def test_async_price_is_found_for_any_address_case(monkeypatch, network, address):
    response = {"coins": {f"{network}:{address}": {"price": 1.01}}}
    monkeypatch.setattr(defillama_async, "retry_get_json", AsyncMock(return_value=response))

    assert await defillama_async.get_price_for_timestamp(address, 1, network) == Decimal("1.01")


BLOCK_LOOKUPS = [
    pytest.param("plume", "https://coins.llama.fi/block/plume_mainnet/100", id="renamed"),
    pytest.param("ethereum", "https://coins.llama.fi/block/ethereum/100", id="same-name"),
]


@pytest.mark.parametrize(("chain", "url"), BLOCK_LOOKUPS)
def test_block_lookup_uses_the_chain_name_defillama_knows(monkeypatch, chain, url):
    get_json = MagicMock(return_value={"height": 7, "timestamp": 100})
    monkeypatch.setattr(defillama, "retry_get_json", get_json)

    assert defillama.get_closest_block_before_timestamp(SimpleNamespace(chain=chain), 100) == 7
    assert get_json.call_args.args == (url,)


@pytest.mark.parametrize(("chain", "url"), BLOCK_LOOKUPS)
async def test_async_block_lookup_uses_the_chain_name_defillama_knows(monkeypatch, chain, url):
    get_json = AsyncMock(return_value={"height": 7, "timestamp": 100})
    monkeypatch.setattr(defillama_async, "retry_get_json", get_json)

    block = await defillama_async.get_closest_block_before_timestamp(
        SimpleNamespace(chain=chain), 100
    )

    assert block == 7
    assert get_json.call_args.args == (url,)
