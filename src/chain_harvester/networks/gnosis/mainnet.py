from chain_harvester.adapters import defillama
from chain_harvester.chain import Chain
from chain_harvester.mixins import EtherscanMixin


class GnosisMainnetChain(EtherscanMixin, Chain):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, chain="gnosis", network="mainnet", **kwargs)

    def get_block_for_timestamp(self, timestamp):
        return defillama.get_closest_block_before_timestamp(self, timestamp)
