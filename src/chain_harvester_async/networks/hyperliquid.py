from chain_harvester_async.adapters import defillama
from chain_harvester_async.chain import Chain
from chain_harvester_async.mixins import EtherscanMixin


class HyperliquidMainnetChain(EtherscanMixin, Chain):
    latest_block_offset = 30

    def __init__(self, *args, **kwargs):
        super().__init__(
            *args,
            chain="hyperliquid",
            network="mainnet",
            **kwargs,
        )

    async def get_closest_block_before_timestamp(self, timestamp):
        return await defillama.get_closest_block_before_timestamp(self, timestamp)
