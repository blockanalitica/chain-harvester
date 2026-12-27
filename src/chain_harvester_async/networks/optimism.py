from chain_harvester_async.chain import Chain
from chain_harvester_async.mixins import BlockscoutMixin


class OptimismMainnetChain(BlockscoutMixin, Chain):
    latest_block_offset = 30
    explorer_block_lookup = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, chain="optimism", network="mainnet", **kwargs)
