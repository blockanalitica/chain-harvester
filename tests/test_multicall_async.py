from types import SimpleNamespace

from eth_abi import decode, encode
from web3.exceptions import Web3RPCError

from chain_harvester_async.multicall.call import Call
from chain_harvester_async.multicall.multicall import Multicall

ARBITRUM = 42161
L1_BLOCK = 26_685_019
L2_BLOCK = 535_625_819
AGGREGATE = Call("0x" + "00" * 20, "aggregate((address,bytes)[])(uint256,bytes[])").signature


class ArbitrumNode:
    """Like Arbitrum, it reports the L1 height as the block number."""

    def __init__(self, max_calls):
        self.max_calls = max_calls
        self.blocks = []

    async def call(self, tx, block_identifier, *_):
        self.blocks.append(block_identifier)
        output = encode(["uint256"], [7])
        body = tx["data"][4:]
        if tx["data"][:4] == AGGREGATE.fourbyte:
            (calls,) = decode(["(address,bytes)[]"], body)
            answer = encode(["uint256", "bytes[]"], [L1_BLOCK, [output] * len(calls)])
        else:
            _, calls = decode(["bool", "(address,bytes)[]"], body)
            answer = encode(
                ["uint256", "uint256", "(bool,bytes)[]"],
                [L1_BLOCK, 0, [(True, output)] * len(calls)],
            )
        if len(calls) > self.max_calls:
            raise Web3RPCError("out of gas")
        return answer


async def _run(require_success):
    node = ArbitrumNode(max_calls=1)
    calls = [
        Call(f"0x{i:040x}", "totalSupply()(uint256)", returns=[(i, None)]) for i in range(1, 6)
    ]
    data = await Multicall(
        calls,
        SimpleNamespace(eth=node),
        ARBITRUM,
        block_identifier=L2_BLOCK,
        require_success=require_success,
    )
    return data, node.blocks


async def test_split_batches_stay_on_the_requested_block():
    data, blocks = await _run(require_success=True)
    assert data == dict.fromkeys(range(1, 6), 7)
    assert set(blocks) == {L2_BLOCK}


async def test_split_try_batches_stay_on_the_requested_block():
    data, blocks = await _run(require_success=False)
    assert data == dict.fromkeys(range(1, 6), 7)
    assert set(blocks) == {L2_BLOCK}
