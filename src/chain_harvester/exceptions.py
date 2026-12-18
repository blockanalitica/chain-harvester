# TODO: replace ChainException with ChainHarvesterError
class ChainException(Exception):
    pass


class ChainHarvesterError(Exception):
    pass


class ConfigError(ChainHarvesterError):
    pass


class DayNotOverError(ChainHarvesterError, ChainException):
    """The chain has no block after the end of the day yet, so its closing block
    is not known. Retry once the chain has moved past the day."""

    def __init__(self, chain, timestamp):
        self.chain = chain
        self.timestamp = timestamp
        super().__init__(f"No {chain} block after {timestamp} yet: the day is not over")


class ArchiveHeightBehindError(ChainHarvesterError):
    """The hypersync replica serving a query has indexed fewer blocks than the
    requested to_block, so the requested range cannot be fully covered."""

    def __init__(self, to_block, archive_height):
        self.to_block = to_block
        self.archive_height = archive_height
        super().__init__(
            f"hypersync archive height {archive_height} is behind requested to_block {to_block}"
        )
