import pytest

from chain_harvester.exceptions import ChainException
from chain_harvester.utils.explorer import parse_block_number


@pytest.mark.parametrize(
    "data",
    [
        {"status": "1", "message": "OK", "result": "21000000"},
        {"status": "1", "message": "OK", "result": {"blockNumber": "21000000"}},
    ],
)
def test_parse_block_number(data):
    assert parse_block_number("explorer", data) == 21_000_000


@pytest.mark.parametrize(
    "data",
    [
        {
            "status": "0",
            "message": "NOTOK",
            "result": "Free API access is not supported for this chain.",
        },
        {"status": "1", "message": "OK", "result": "Error! No closest block found"},
        {"status": "0", "message": "NOTOK", "result": None},
        {"status": "1", "message": "OK", "result": {"blockNumber": None}},
        {"status": "0", "message": "No closest block found", "result": "21000000"},
    ],
)
def test_parse_block_number_rejects_failed_lookups(data):
    with pytest.raises(ChainException, match="Request to explorer failed"):
        parse_block_number("explorer", data)


def test_parse_block_number_reports_the_message_when_the_result_is_null():
    data = {"status": "0", "message": "chain not supported", "result": None}

    with pytest.raises(ChainException, match="Request to explorer failed: chain not supported"):
        parse_block_number("explorer", data)
