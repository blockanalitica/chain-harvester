from chain_harvester.chain import Chain
from chain_harvester.mixins import EtherscanMixin


class GnosisMainnetChain(EtherscanMixin, Chain):
    explorer_block_lookup = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, chain="gnosis", network="mainnet", **kwargs)
