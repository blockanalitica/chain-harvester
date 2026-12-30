import logging
from datetime import UTC, datetime

from hexbytes import HexBytes
from hypersync import (
    BlockField,
    FieldSelection,
    JoinMode,
    LogField,
    LogSelection,
    Query,
)

from chain_harvester.exceptions import ArchiveHeightBehindError
from chain_harvester_async.blocks import BlockStore

log = logging.getLogger(__name__)


async def _decode_envio_log(chain, log_entry, mixed, anonymous):
    log_data = {
        "logIndex": log_entry.log_index,
        "transactionIndex": log_entry.transaction_index,
        "transactionHash": HexBytes(log_entry.transaction_hash),
        "blockNumber": log_entry.block_number,
        "blockHash": HexBytes(log_entry.block_hash),
        "address": log_entry.address,
        "data": HexBytes(log_entry.data),
        "topics": [HexBytes(t) for t in log_entry.topics if t],
    }
    return await chain._decode_log(log_data, mixed, anonymous)


async def fetch_enriched_events(
    chain,
    contract_addresses,
    from_block,
    to_block,
    topics=None,
    anonymous=False,
    mixed=False,
):
    # `to_block` is inclusive, like the eth_getLogs path; hypersync's Query.to_block is
    # exclusive, so ask for one block past it.
    while from_block <= to_block:
        query = Query(
            from_block=from_block,
            to_block=to_block + 1,
            logs=[
                LogSelection(
                    address=contract_addresses,
                    topics=topics,
                )
            ],
            join_mode=JoinMode.DEFAULT,
            field_selection=FieldSelection(
                block=[
                    BlockField.NUMBER,
                    BlockField.TIMESTAMP,
                    BlockField.HASH,
                    BlockField.PARENT_HASH,
                ],
                log=[
                    LogField.LOG_INDEX,
                    LogField.TRANSACTION_INDEX,
                    LogField.TRANSACTION_HASH,
                    LogField.BLOCK_NUMBER,
                    LogField.BLOCK_HASH,
                    LogField.ADDRESS,
                    LogField.DATA,
                    LogField.TOPIC0,
                    LogField.TOPIC1,
                    LogField.TOPIC2,
                    LogField.TOPIC3,
                ],
            ),
        )
        log.debug("Fetching events for contracts topics from block %s to %s", from_block, to_block)
        res = await chain.hypersync_client.get(query)

        # With an inclusive bound the loop runs while from_block == to_block, so a server
        # that cannot serve block to_block yet would answer the same next_block forever.
        if res.next_block <= from_block:
            raise ArchiveHeightBehindError(to_block=to_block, archive_height=res.archive_height)
        from_block = res.next_block

        # The replica answering this query can lag behind the one that answered
        # get_height(), so silently clamping to res.archive_height would skip
        # (archive_height, to_block] while callers believe the whole range was
        # covered (and checkpoint past it). Fail loudly so callers retry later.
        if to_block > res.archive_height:
            raise ArchiveHeightBehindError(to_block=to_block, archive_height=res.archive_height)

        blocks = {}
        for block in res.data.blocks:
            blocks[block.number] = {
                "number": block.number,
                "hash": HexBytes(block.hash),
                "timestamp": int(block.timestamp, 16),
                "datetime": datetime.fromtimestamp(int(block.timestamp, 16), tz=UTC),
            }

        if chain.block_store and isinstance(chain.block_store, BlockStore):
            await chain.block_store.save_blocks(chain.chain_id, blocks.values())
        else:
            log.warning(
                "Block store is not set or not of correct type, "
                "not saving blocks fetched via HyperSync"
            )

        for log_entry in res.data.logs:
            event = await _decode_envio_log(chain, log_entry, mixed, anonymous)
            if event is None:
                continue
            block = blocks[log_entry.block_number]
            event["blockTimestamp"] = block["timestamp"]
            event["blockDateTime"] = block["datetime"]
            yield event
