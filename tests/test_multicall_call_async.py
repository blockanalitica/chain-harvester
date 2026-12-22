from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from eth_abi import encode
from web3 import Web3

from chain_harvester_async.multicall.call import Call

TARGET = Web3.to_checksum_address("0x" + "aa" * 20)
ORIGIN = Web3.to_checksum_address("0x" + "bb" * 20)


@pytest.mark.parametrize(
    ("origin", "sender"),
    [(ORIGIN, {"from": ORIGIN}), (ORIGIN.lower(), {"from": ORIGIN}), (None, {})],
)
async def test_a_call_is_sent_from_its_origin(origin, sender):
    eth_call = AsyncMock(return_value=encode(["uint256"], [7]))
    w3 = SimpleNamespace(eth=SimpleNamespace(call=eth_call))

    result = await Call(TARGET, "total()(uint256)", w3=w3, chain_id=1, origin=origin)

    assert result == 7
    transaction = eth_call.await_args.args[0]
    assert transaction["to"] == TARGET
    assert {key: value for key, value in transaction.items() if key == "from"} == sender
