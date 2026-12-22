from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from eth_abi import encode
from hexbytes import HexBytes
from web3 import Web3
from web3.exceptions import ContractLogicError

from chain_harvester.constants import NULL_ADDRESS
from chain_harvester.decoders import MissingABIEventDecoderError
from chain_harvester_async import chain as chain_module
from chain_harvester_async.adapters import envio
from chain_harvester_async.chain import Chain

PROXY = Web3.to_checksum_address("0x" + "aa" * 20)
BEACON = Web3.to_checksum_address("0x" + "bb" * 20)
IMPLEMENTATION = Web3.to_checksum_address("0x" + "cc" * 20)
BEACON_SLOT = 0xA3F0AD74E5423AEBFD80D3EF4346578335A9A72AEAEE59FF6CB3582B35133D50
UPGRADE_EVENTS = ["Upgraded(address)", "BeaconUpgraded(address)"]


def event(name, indexed=False, abi_type="uint256"):
    return {
        "type": "event",
        "name": name,
        "anonymous": False,
        "inputs": [{"name": "value", "type": abi_type, "indexed": indexed}],
    }


NEW, OLD, OLDEST = event("New"), event("Old"), event("Oldest")


def raw_log(signature, block, topics=(), data=None):
    return {
        "logIndex": 0,
        "transactionIndex": 0,
        "transactionHash": HexBytes(b"\x01" * 32),
        "blockHash": HexBytes(b"\x02" * 32),
        "blockNumber": block,
        "address": PROXY,
        "topics": [HexBytes(Web3.keccak(text=signature)), *topics],
        "data": HexBytes(encode(["uint256"], [block]) if data is None else data),
    }


def upgrade_log(signature):
    return raw_log(signature, 5, topics=[HexBytes(encode(["address"], [IMPLEMENTATION]))], data=b"")


@pytest.fixture
def chain(tmp_path):
    chain = Chain(chain="ethereum", network="mainnet", rpc="http://rpc", abis_path=str(tmp_path))
    chain._w3 = SimpleNamespace(eth=SimpleNamespace(contract=Web3().eth.contract))
    chain._abis[PROXY.lower()] = [NEW]
    return chain


def serve_historical_abis(monkeypatch, chain, abi_at):
    blocks = []

    async def fetch(address, block=None):
        blocks.append(block)
        return abi_at(block)

    monkeypatch.setattr(chain, "_fetch_abi_from_web", fetch)
    return blocks


async def from_rpc(chain, logs):
    chain._w3.eth.get_logs = AsyncMock(return_value=logs)
    return [event async for event in chain._fetch_events_from_rpc([PROXY], 0, 100)]


async def from_rpc_legacy(chain, logs):
    chain._w3.eth.get_logs = AsyncMock(return_value=logs)
    return [event async for event in chain.get_events_for_contracts([PROXY], 0, 100)]


async def from_hypersync(chain, logs):
    block = {"hash": "0x" + "02" * 32, "timestamp": hex(1_700_000_000)}
    response = SimpleNamespace(
        next_block=101,
        archive_height=1_000,
        data=SimpleNamespace(
            blocks=[
                SimpleNamespace(number=number, **block)
                for number in {log["blockNumber"] for log in logs}
            ],
            logs=[
                SimpleNamespace(
                    log_index=log["logIndex"],
                    transaction_index=log["transactionIndex"],
                    transaction_hash=log["transactionHash"].to_0x_hex(),
                    block_number=log["blockNumber"],
                    block_hash=log["blockHash"].to_0x_hex(),
                    address=log["address"],
                    data=log["data"].to_0x_hex(),
                    topics=[topic.to_0x_hex() for topic in log["topics"]],
                )
                for log in logs
            ],
        ),
    )
    chain.hypersync_client = SimpleNamespace(get=AsyncMock(return_value=response))
    return [event async for event in envio.fetch_enriched_events(chain, [PROXY], 0, 100)]


SOURCES = [from_rpc, from_rpc_legacy, from_hypersync]


@pytest.mark.parametrize("fetch", SOURCES)
async def test_an_old_abi_does_not_replace_the_current_one(monkeypatch, chain, fetch):
    blocks = serve_historical_abis(
        monkeypatch, chain, lambda block: [OLDEST] if block < 20 else [OLD]
    )
    logs = [
        raw_log("Oldest(uint256)", 10),
        raw_log("Oldest(uint256)", 11),
        raw_log("New(uint256)", 12),
        raw_log("Old(uint256)", 20),
        raw_log("Oldest(uint256)", 21),
        raw_log("New(uint256)", 22),
    ]

    events = await fetch(chain, logs)

    assert [(e["event"], e["args"]["value"]) for e in events] == [
        ("Oldest", 10),
        ("Oldest", 11),
        ("New", 12),
        ("Old", 20),
        ("Oldest", 21),
        ("New", 22),
    ]
    assert blocks == [10, 20]
    assert await chain.load_abi(PROXY) == [NEW]
    assert (await chain.get_contract(PROXY)).abi == [NEW]


def two_values(first_indexed):
    return {
        "type": "event",
        "name": "Pair",
        "anonymous": False,
        "inputs": [
            {"name": "a", "type": "uint256", "indexed": first_indexed},
            {"name": "b", "type": "uint256", "indexed": not first_indexed},
        ],
    }


def pair_log(block, topic, data):
    return raw_log(
        "Pair(uint256,uint256)",
        block,
        topics=[HexBytes(encode(["uint256"], [topic]))],
        data=encode(["uint256"], [data]),
    )


@pytest.mark.parametrize("fetch", SOURCES)
async def test_the_newest_old_abi_decodes_first(monkeypatch, chain, fetch):
    serve_historical_abis(
        monkeypatch,
        chain,
        lambda block: [two_values(True)] if block < 15 else [two_values(False), OLD],
    )

    events = await fetch(
        chain, [pair_log(10, 1, 2), raw_log("Old(uint256)", 15), pair_log(20, 2, 1)]
    )

    assert [events[0]["args"], events[2]["args"]] == [{"a": 1, "b": 2}, {"a": 1, "b": 2}]


@pytest.mark.parametrize("fetch", SOURCES)
async def test_the_current_abi_decodes_before_an_old_one(monkeypatch, chain, fetch):
    renamed = event("New")
    renamed["inputs"][0]["name"] = "old_name"
    serve_historical_abis(monkeypatch, chain, lambda block: [OLD, renamed])

    events = await fetch(chain, [raw_log("Old(uint256)", 10), raw_log("New(uint256)", 11)])

    assert events[1]["args"] == {"value": 11}


@pytest.mark.parametrize("fetch", SOURCES)
async def test_an_event_no_abi_has_still_raises(monkeypatch, chain, fetch):
    serve_historical_abis(monkeypatch, chain, lambda block: [OLD])

    with pytest.raises(MissingABIEventDecoderError):
        await fetch(chain, [raw_log("Unknown(uint256)", 10)])


@pytest.mark.parametrize("signature", UPGRADE_EVENTS)
@pytest.mark.parametrize("fetch", SOURCES)
async def test_proxy_upgrade_missing_from_the_abi_is_skipped(monkeypatch, chain, fetch, signature):
    blocks = serve_historical_abis(monkeypatch, chain, lambda block: [NEW])

    events = await fetch(chain, [upgrade_log(signature), raw_log("New(uint256)", 6)])

    assert [e["event"] for e in events] == ["New"]
    assert blocks == []


async def test_hypersync_keeps_a_proxy_upgrade_the_abi_has(chain):
    chain._abis[PROXY.lower()] = [event("Upgraded", indexed=True, abi_type="address")]

    events = await from_hypersync(chain, [upgrade_log("Upgraded(address)")])

    assert [e["args"] for e in events] == [{"value": IMPLEMENTATION}]


def serve_storage(monkeypatch, chain, slots, code=b""):
    async def get_storage_at(address, position, block_identifier=None):
        value = slots.get((address, position), NULL_ADDRESS)
        return value[2:].lower().rjust(64, "0")

    monkeypatch.setattr(chain, "get_storage_at", get_storage_at)
    chain._w3.eth.get_code = AsyncMock(return_value=code)


async def test_beacon_proxy_resolves_through_the_beacon_slot(monkeypatch, chain):
    serve_storage(monkeypatch, chain, {(PROXY, BEACON_SLOT): BEACON})
    multicall = AsyncMock(return_value={"address": IMPLEMENTATION.lower()})
    monkeypatch.setattr(chain, "multicall", multicall)

    assert await chain.get_implementation_address(PROXY, 123) == IMPLEMENTATION

    multicall.assert_awaited_once()
    ((target, function, _),) = multicall.await_args.args[0]
    assert (target, function) == (BEACON, "implementation()(address)")
    assert multicall.await_args.kwargs["block_identifier"] == 123


@pytest.mark.parametrize(
    "beacon_answer",
    [{"address": None}, {"address": NULL_ADDRESS}, ContractLogicError("reverted")],
    ids=["empty", "zero", "reverts"],
)
@pytest.mark.parametrize("proxy_answers", [True, False])
async def test_a_beacon_without_an_implementation_falls_back_to_the_proxy(
    monkeypatch, chain, beacon_answer, proxy_answers
):
    serve_storage(monkeypatch, chain, {(PROXY, BEACON_SLOT): BEACON})

    async def multicall(calls, block_identifier=None):
        assert block_identifier == 123
        if calls[0][0] == PROXY and proxy_answers:
            return {"address": IMPLEMENTATION}
        if isinstance(beacon_answer, Exception):
            raise beacon_answer
        return beacon_answer

    monkeypatch.setattr(chain, "multicall", multicall)

    expected = IMPLEMENTATION if proxy_answers else NULL_ADDRESS
    assert await chain.get_implementation_address(PROXY, 123) == expected


METAPROXY_PREFIX = "363d3d373d3d3d3d60368038038091363936013d73"
METAPROXY_SUFFIX = "5af43d3d93803e603457fd5bf3"


@pytest.mark.parametrize("metadata", ["", "00000000" + "dd" * 60])
async def test_metaproxy_resolves_to_the_address_in_its_bytecode(monkeypatch, chain, metadata):
    code = bytes.fromhex(METAPROXY_PREFIX + IMPLEMENTATION[2:] + METAPROXY_SUFFIX + metadata)
    serve_storage(monkeypatch, chain, {}, code=code)

    assert await chain.get_implementation_address(PROXY) == IMPLEMENTATION


async def test_code_that_only_starts_like_a_metaproxy_is_not_one(monkeypatch, chain):
    code = bytes.fromhex(METAPROXY_PREFIX + IMPLEMENTATION[2:] + "00" * 13)
    serve_storage(monkeypatch, chain, {}, code=code)
    monkeypatch.setattr(chain, "multicall", AsyncMock(return_value={"address": None}))

    assert await chain.get_implementation_address(PROXY) == NULL_ADDRESS


async def test_one_s3_session_serves_every_abi_of_a_chain(monkeypatch, tmp_path):
    sessions = []

    class Body:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def read(self):
            return b"[]"

    class Session:
        def __init__(self):
            sessions.append(self)

        def create_client(self, *_, **__):
            return self

        async def __aenter__(self):
            return SimpleNamespace(
                get_object=AsyncMock(return_value={"Body": Body()}), put_object=AsyncMock()
            )

        async def __aexit__(self, *_):
            pass

    monkeypatch.setattr(chain_module, "get_session", Session)
    config = {"bucket_name": "bucket", "dir": "app"}
    chain = Chain(
        chain="ethereum", network="mainnet", rpc="http://rpc", abis_path=str(tmp_path), s3=config
    )

    assert await chain.load_abi(PROXY) == []
    assert await chain.load_abi(BEACON) == []
    await chain.register_abi(IMPLEMENTATION, [NEW])
    assert len(sessions) == 1
