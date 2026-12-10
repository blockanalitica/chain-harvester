from chain_harvester_async.chain import Chain
from chain_harvester_async.mixins import EtherscanMixin


class HyperliquidMainnetChain(EtherscanMixin, Chain):
    latest_block_offset = 30
    explorer_block_lookup = False

    def __init__(self, *args, **kwargs):
        super().__init__(
            *args,
            chain="hyperliquid",
            network="mainnet",
            **kwargs,
        )
