from chain_harvester.chain import Chain
from chain_harvester.mixins import RoutescanMixin


class PlasmaMainnetChain(RoutescanMixin, Chain):
    explorer_block_lookup = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, chain="plasma", network="mainnet", **kwargs)
