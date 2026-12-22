import logging

import aiohttp
from eth_utils import toolz
from web3.exceptions import ContractLogicError, Web3RPCError

from chain_harvester.constants import (
    MULTICALL2_ADDRESSES,
    MULTICALL3_ADDRESSES,
    MULTICALL3_BYTECODE,
)
from chain_harvester_async.multicall.call import Call
from chain_harvester_async.multicall.utils import (
    gather_raise,
    state_override_supported,
)

log = logging.getLogger(__name__)


class Multicall:
    def __init__(
        self,
        calls,
        w3,
        chain_id,
        block_identifier=None,
        require_success=True,
        gas_limit=None,
        origin=None,
    ):
        self.calls = calls
        self.chain_id = chain_id
        self.block_identifier = block_identifier
        self.require_success = require_success
        self.w3 = w3
        self.chain_id = chain_id
        self.origin = origin
        self.gas_limit = gas_limit

        multicall_map = (
            MULTICALL3_ADDRESSES if self.chain_id in MULTICALL3_ADDRESSES else MULTICALL2_ADDRESSES
        )
        self.multicall_address = multicall_map[self.chain_id]
        # Per-instance so one flaky RPC call can't shrink the batch size for every
        # other multicall in the process.
        self.batcher = NotSoBrightBatcher()

    def __await__(self):
        return self.coroutine().__await__()

    @property
    def multicall_sig(self):
        if self.require_success:
            return "aggregate((address,bytes)[])(uint256,bytes[])"
        else:
            return "tryBlockAndAggregate(bool,(address,bytes)[])(uint256,uint256,(bool,bytes)[])"

    @property
    def aggregate(self):
        state_override_code = None
        # If state override is not supported, we simply skip it.
        # This will mean you're unable to access full historical data on chains without
        # state override support.
        if state_override_supported(self.chain_id):
            state_override_code = MULTICALL3_BYTECODE

        return Call(
            self.multicall_address,
            self.multicall_sig,
            w3=self.w3,
            chain_id=self.chain_id,
            returns=None,
            block_identifier=self.block_identifier,
            state_override_code=state_override_code,
            gas_limit=self.gas_limit,
            origin=self.origin,
        )

    async def coroutine(self):
        batches = await gather_raise(
            (
                self.fetch_outputs(batch, cid=str(i))
                for i, batch in enumerate(self.batcher.batch_calls(self.calls, self.batcher.step))
            )
        )
        return dict(toolz.mapcat(dict.items, toolz.concat(batches)))

    def get_args(self, calls):
        if self.require_success is True:
            return [[[call.target, call.data] for call in calls]]
        return [self.require_success, [[call.target, call.data] for call in calls]]

    async def fetch_outputs(self, calls=None, retries=0, cid=""):
        log.debug("coroutine %s started", cid)

        if calls is None:
            calls = self.calls

        try:
            args = self.get_args(calls)
            if self.require_success is True:
                # The returned block number is not reusable: Arbitrum reports the L1 height.
                _, outputs = await self.aggregate.coroutine(args)
                outputs = ((None, output) for output in outputs)
            else:
                _, _, outputs = await self.aggregate.coroutine(args)

            outputs = [
                Call.decode_output(output, call.signature, call.returns, success)
                for call, (success, output) in zip(calls, outputs, strict=True)
            ]
            log.debug("coroutine %s finished", cid)
            return outputs
        except Exception as e:
            if len(calls) == 1 and not self.require_success and _is_out_of_gas(e):
                # The contract itself burns all the gas (e.g. answers megabytes): its call
                # failed, like a revert, and must not fail the others.
                log.warning("Multicall call to %s ran out of gas", calls[0].target)
                return [
                    Call.decode_output(b"", calls[0].signature, calls[0].returns, success=False)
                ]
            _raise_or_proceed(e, len(calls), retries=retries)

        # Failed, we need to rebatch the calls and try again.
        batch_results = await gather_raise(
            (
                self.fetch_outputs(chunk, retries + 1, f"{cid}_{i}")
                for i, chunk in enumerate(self.batcher.rebatch(calls))
            )
        )

        log.debug("coroutine %s finished", cid)
        return [result for chunk in batch_results for result in chunk]


class NotSoBrightBatcher:
    """
    This class helps with processing a large volume of large multicalls.
    It's not so bright, but should quickly bring the batch size down to something
    reasonable for your node.
    """

    def __init__(self):
        self.step = 10000

    def batch_calls(self, calls, step):
        """
        Batch calls into chunks of size `self.step`.
        """
        batches = []
        start = 0
        while start < len(calls):
            batches.append(calls[start : start + step])
            start += step
        return batches

    def split_calls(self, calls, unused=None):
        """
        Split calls into 2 batches in case request is too large.
        We do this to help us find optimal `self.step` value.
        """
        center = len(calls) // 2
        chunk_1 = calls[:center]
        chunk_2 = calls[center:]
        return chunk_1, chunk_2

    def rebatch(self, calls):
        # If a separate coroutine changed `step` after calls were last batched, we will
        # use the new `step` for rebatching.
        if self.step <= len(calls) // 2:
            return self.batch_calls(calls, self.step)

        # Otherwise we will split calls in half.
        if self.step >= len(calls):
            new_step = round(len(calls) * 0.99) if len(calls) >= 100 else len(calls) - 1
            log.warning(
                f"Multicall batch size reduced from {self.step} to {new_step}. "
                f"The failed batch had {len(calls)} calls."
            )
            self.step = new_step
        return self.split_calls(calls, self.step)


def _is_out_of_gas(e):
    # web3 raises `ContractLogicError` for an RPC error that carries a `data` field.
    return (
        isinstance(e, ValueError | Web3RPCError | ContractLogicError)
        and "out of gas" in str(e).lower()
    )


def _raise_or_proceed(e, calls_count, retries):
    """Depending on the exception, either raises or ignores and allows `batcher`
    to rebatch."""
    # A single call can't be split any further, so rebatching would just retry
    # it forever (and shrink the step to 0).
    if calls_count == 1:
        raise e
    strings = ()
    if isinstance(e, aiohttp.ClientOSError):
        if "broken pipe" not in str(e).lower():
            raise e
        log.warning(e)
    elif isinstance(e, aiohttp.ClientResponseError):
        strings = "request entity too large", "connection reset by peer"
        if all(string not in str(e).lower() for string in strings):
            raise e
        log.warning(e)
    elif isinstance(e, TimeoutError):
        pass
    elif isinstance(e, ValueError | Web3RPCError | ContractLogicError):
        if not _is_out_of_gas(e):
            raise e
        log.warning(e)
    else:
        raise e
