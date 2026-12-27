from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from chain_harvester.networks.plasma.mainnet import PlasmaMainnetChain
from chain_harvester_async.networks import PlasmaMainnetChain as AsyncPlasmaMainnetChain

IMPLEMENTATION = "0x2fFB265D591809FB1c4bAbA84996507E3C168406"
RESPONSE = {"status": "1", "result": '[{"type":"event","name":"Mint","inputs":[]}]'}


def assert_plasma_request(url):
    request = urlsplit(url)
    assert request.netloc == "api.etherscan.io"
    assert request.path == "/v2/api"
    assert parse_qs(request.query) == {
        "chainid": ["9745"],
        "module": ["contract"],
        "action": ["getabi"],
        "address": [IMPLEMENTATION],
        "apikey": ["test-key"],
    }


def test_plasma_fetches_abi_from_etherscan(tmp_path):
    chain = PlasmaMainnetChain(
        rpc="http://localhost:8545", abis_path=tmp_path, etherscan_api_key="test-key"
    )
    with patch("chain_harvester.mixins.retry_get_json", return_value=RESPONSE) as fetch:
        abi = chain.get_abi_from_source(IMPLEMENTATION)

    assert_plasma_request(fetch.call_args.args[0])
    assert abi[0]["name"] == "Mint"


async def test_async_plasma_fetches_abi_from_etherscan(tmp_path, monkeypatch):
    monkeypatch.setenv("ETHERSCAN_API_KEY", "test-key")
    chain = AsyncPlasmaMainnetChain(rpc="http://localhost:8545", abis_path=tmp_path)
    with patch(
        "chain_harvester_async.mixins.etherscan.retry_get_json", return_value=RESPONSE
    ) as fetch:
        abi = await chain.get_abi_from_source(IMPLEMENTATION)

    assert_plasma_request(fetch.call_args.args[0])
    assert abi[0]["name"] == "Mint"
