import pytest
from eth_abi import encode
from eth_abi.exceptions import InsufficientDataBytes, NonEmptyPaddingBytes
from eth_utils import event_abi_to_log_topic
from hexbytes import HexBytes
from web3 import Web3
from web3._utils.events import get_event_data
from web3.datastructures import AttributeDict
from web3.exceptions import LogTopicError, MismatchedABI

from chain_harvester import decoders
from chain_harvester.decoders import EventLogDecoder, _to_serializable

CONTRACT = "0x6B175474E89094C44Da98b954EedeAC495271d0F"
OWNER = "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48"
CODEC = Web3().codec


def event(*inputs, name="Something", anonymous=False):
    return {
        "type": "event",
        "name": name,
        "anonymous": anonymous,
        "inputs": [
            {"name": name, "type": abi_type, "indexed": indexed}
            for name, abi_type, indexed in inputs
        ],
    }


def log_for(event_abi, topics=(), data_types=(), data=()):
    return {
        "logIndex": 3,
        "transactionIndex": 2,
        "transactionHash": HexBytes(b"\x01" * 32),
        "address": CONTRACT,
        "blockHash": HexBytes(b"\x02" * 32),
        "blockNumber": 9,
        "topics": [
            HexBytes(event_abi_to_log_topic(event_abi)),
            *(HexBytes(encode([abi_type], [value])) for abi_type, value in topics),
        ],
        "data": HexBytes(encode(data_types, data)),
    }


def decode(event_abi, log):
    return EventLogDecoder(Web3().eth.contract(abi=[event_abi])).decode_log(log)


def web3_decode(event_abi, log):
    decoded = dict(get_event_data(CODEC, event_abi, log))
    return {**decoded, "args": _to_serializable(dict(decoded["args"]))}


TRANSFER = event(
    ("src", "address", True), ("wad", "uint256", False), ("dst", "address", True), name="Transfer"
)
TRANSFER_LOG = log_for(TRANSFER, [("address", OWNER), ("address", CONTRACT)], ["uint256"], [5])


@pytest.fixture
def web3_calls(monkeypatch):
    calls = []

    def spy(codec, event_abi, log):
        calls.append(event_abi["name"])
        return get_event_data(codec, event_abi, log)

    monkeypatch.setattr(decoders, "get_event_data", spy)
    return calls


@pytest.mark.parametrize("log", [TRANSFER_LOG, AttributeDict(TRANSFER_LOG)])
def test_flat_event_is_decoded_without_web3(web3_calls, log):
    decoded = decode(TRANSFER, log)

    assert decoded == {
        "args": {"src": OWNER, "dst": CONTRACT, "wad": 5},
        "event": "Transfer",
        "logIndex": 3,
        "transactionIndex": 2,
        "transactionHash": HexBytes(b"\x01" * 32),
        "address": CONTRACT,
        "blockHash": HexBytes(b"\x02" * 32),
        "blockNumber": 9,
    }
    assert list(decoded["args"]) == ["src", "dst", "wad"]
    assert web3_calls == []


def test_flat_types_match_web3(web3_calls):
    abi = event(
        ("id", "bytes32", True),
        ("delta", "int256", True),
        ("on", "bool", False),
        ("sig", "bytes4", False),
        ("payload", "bytes", False),
        ("note", "string", False),
        ("tick", "int24", False),
        ("ilk", "bytes32", False),
    )
    log = log_for(
        abi,
        [("bytes32", b"\xff" * 32), ("int256", -7)],
        ["bool", "bytes4", "bytes", "string", "int24", "bytes32"],
        [True, b"\x01\x02\x03\x04", b"\xab\xcd", "čšž", -5, b"ETH-A".ljust(32, b"\0")],
    )

    assert decode(abi, log)["args"] == {
        "id": "ff" * 32,
        "delta": -7,
        "on": True,
        "sig": "01020304",
        "payload": "abcd",
        "note": "čšž",
        "tick": -5,
        "ilk": "eth-a",
    }
    assert web3_calls == []
    assert decode(abi, log) == web3_decode(abi, log)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(b"ETH-A", "eth-a", id="name"),
        pytest.param("čšž".encode(), "čšž", id="non-ASCII name"),
        pytest.param(b"", "", id="empty"),
        pytest.param(b"ETH\x00A", (b"ETH\x00A".ljust(32, b"\0")).hex(), id="inner NUL"),
        pytest.param(bytes(31) + b"\x01", "00" * 31 + "01", id="small number"),
        pytest.param(b"ETH\nA", (b"ETH\nA".ljust(32, b"\0")).hex(), id="control character"),
        pytest.param(b"\xff" * 32, "ff" * 32, id="not UTF-8"),
    ],
)
def test_bytes32_is_text_only_when_it_reads_as_a_name(value, expected):
    abi = event(("ilk", "bytes32", False))
    log = log_for(abi, data_types=["bytes32"], data=[value.ljust(32, b"\0")])

    assert decode(abi, log)["args"] == {"ilk": expected}


FORK_ABI = [
    event(
        ("sig", "bytes4", True),
        ("arg1", "bytes32", True),
        ("data", "bytes", False),
        name="LogNote",
        anonymous=True,
    ),
    {"type": "function", "name": "fork", "inputs": [{"name": "ilk", "type": "bytes32"}]},
]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(b"ETH-A", "ETH-A", id="name"),
        pytest.param(b"ETH\x00A", int.from_bytes(b"ETH\x00A".ljust(32, b"\0")), id="inner NUL"),
        pytest.param(b"\xff" * 32, 2**256 - 1, id="not UTF-8"),
    ],
)
def test_anonymous_bytes32_is_text_only_when_it_reads_as_a_name(value, expected):
    selector = Web3.keccak(text="fork(bytes32)")[:4]
    ilk = value.ljust(32, b"\0")
    log = {
        "topics": [HexBytes(selector.ljust(32, b"\0")), HexBytes(ilk)],
        "data": HexBytes(encode(["bytes"], [selector + ilk])),
    }

    contract = Web3().eth.contract(abi=FORK_ABI)
    decoded = decoders.AnonymousEventLogDecoder(contract).decode_log(log)

    assert decoded["args"]["event_layout"]["ilk"] == expected


@pytest.mark.parametrize(
    ("abi", "log"),
    [
        pytest.param(
            abi := event(("ids", "uint256[]", False)),
            log_for(abi, data_types=["uint256[]"], data=[[1, 2]]),
            id="array",
        ),
        pytest.param(
            abi := event(("name", "string", True)),
            log_for(abi, [("bytes32", b"\xee" * 32)]),
            id="indexed string",
        ),
        pytest.param(
            abi := event(("", "uint256", False)),
            log_for(abi, data_types=["uint256"], data=[1]),
            id="unnamed input",
        ),
        pytest.param(
            abi := event(("amount", "uint", False)),
            log_for(abi, data_types=["uint256"], data=[1]),
            id="type alias",
        ),
        pytest.param(
            abi := event(("payload", "bytes", True)),
            log_for(abi, [("bytes32", b"\xee" * 32)]),
            id="indexed bytes",
        ),
    ],
)
def test_other_events_are_left_to_web3(web3_calls, abi, log):
    assert decode(abi, log) == web3_decode(abi, log)
    assert web3_calls == ["Something"]


TOPIC0, SRC, DST = TRANSFER_LOG["topics"]


@pytest.mark.parametrize(
    ("broken", "error"),
    [
        pytest.param({"topics": [TOPIC0, SRC]}, LogTopicError, id="missing topic"),
        pytest.param({"topics": [TOPIC0, SRC, DST, DST]}, LogTopicError, id="extra topic"),
        pytest.param({"topics": [TOPIC0 + b"x", SRC, DST]}, MismatchedABI, id="long topic0"),
        pytest.param({"data": HexBytes("0x")}, InsufficientDataBytes, id="no data"),
        pytest.param(
            {"topics": [TOPIC0, HexBytes(b"\xff" * 32), DST]},
            NonEmptyPaddingBytes,
            id="dirty address",
        ),
    ],
)
def test_broken_logs_raise_the_same_error_as_web3(broken, error):
    log = {**TRANSFER_LOG, **broken}
    with pytest.raises(error) as expected:
        web3_decode(TRANSFER, log)

    with pytest.raises(error) as raised:
        decode(TRANSFER, log)

    assert str(raised.value) == str(expected.value)


def test_one_decoder_handles_several_events(web3_calls):
    paid = event(
        ("to", "address", False), ("id", "uint256", True), ("n", "uint8", True), name="Paid"
    )
    paid_log = log_for(paid, [("uint256", 7), ("uint8", 1)], ["address"], [OWNER])
    ids = event(("ids", "uint256[]", False), name="Ids")
    ids_log = log_for(ids, data_types=["uint256[]"], data=[[1, 2]])
    decoder = EventLogDecoder(Web3().eth.contract(abi=[TRANSFER, paid, ids]))

    decoded = [
        decoder.decode_log(log)["args"] for log in (TRANSFER_LOG, paid_log, ids_log, TRANSFER_LOG)
    ]

    transfer = {"src": OWNER, "dst": CONTRACT, "wad": 5}
    assert decoded[0] == decoded[3] == transfer
    assert decoded[1] == {"id": 7, "n": 1, "to": OWNER}
    assert list(decoded[2]["ids"]) == [1, 2]
    assert web3_calls == ["Ids"]
