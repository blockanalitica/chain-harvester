from chain_harvester.chain import Chain
from chain_harvester.mixins import EtherscanMixin


class OptimismMainnetChain(EtherscanMixin, Chain):
    explorer_block_lookup = False

    def __init__(self, etherscan_api_key, *args, **kwargs):
        super().__init__(
            *args,
            chain="optimism",
            network="mainnet",
            etherscan_api_key=etherscan_api_key,
            **kwargs,
        )
