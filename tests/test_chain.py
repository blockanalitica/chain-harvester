import json
import logging
import os
import tempfile
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws
from web3 import Web3

from chain_harvester.chain import Chain
from chain_harvester.exceptions import ChainException
from chain_harvester.networks.base.mainnet import BaseMainnetChain
from chain_harvester.networks.ethereum.mainnet import EthereumMainnetChain
from chain_harvester.networks.filecoin.mainnet import FilecoinMainnetChain
from chain_harvester.networks.gnosis.mainnet import GnosisMainnetChain
from chain_harvester.networks.linea.mainnet import LineaMainnetChain
from chain_harvester.networks.optimism.mainnet import OptimismMainnetChain
from chain_harvester.networks.plasma.mainnet import PlasmaMainnetChain
from chain_harvester.networks.tempo.mainnet import TempoMainnetChain
from chain_harvester.networks.tenderly.testnet import TenderlyTestNetChain
from chain_harvester.networks.xlayer.mainnet import XLayerMainnetChain

RPC_NODES = {"ethereum": {"mainnet": "http://localhost:8545"}}


def test_chain():
    chain = Chain(chain="ethereum", network="mainnet", rpc="http://localhost:8545")
    assert chain.rpc == "http://localhost:8545"
    assert chain.step == 10_000


def test__rpc():
    chain = EthereumMainnetChain(rpc="http://localhost:8545", etherscan_api_key="1234")
    assert chain.rpc == "http://localhost:8545"


def test__rpc_nodes():
    chain = EthereumMainnetChain(rpc_nodes=RPC_NODES, etherscan_api_key="1234")
    assert chain.rpc == RPC_NODES["ethereum"]["mainnet"]


@pytest.mark.parametrize("timestamp", [1_719_999_999, 1_720_000_000])
def test_base_get_block_for_timestamp_uses_defillama(tmp_path, timestamp):
    chain = BaseMainnetChain(rpc="http://localhost:8545", abis_path=tmp_path)
    with patch(
        "chain_harvester.adapters.defillama.retry_get_json",
        return_value={"height": 16_605_326, "timestamp": 1_719_999_999},
    ) as lookup:
        assert chain.get_block_for_timestamp(timestamp) == 16_605_326

    lookup.assert_called_once_with(f"https://coins.llama.fi/block/base/{timestamp}", timeout=5)


def test_base_get_block_for_timestamp_corrects_a_later_block(tmp_path):
    chain = BaseMainnetChain(rpc="http://localhost:8545", abis_path=tmp_path)
    with (
        patch(
            "chain_harvester.adapters.defillama.retry_get_json",
            return_value={"height": 16_605_327, "timestamp": 1_720_000_001},
        ),
        patch.object(chain, "get_timestamp_for_block", return_value=1_719_999_999) as lookup,
    ):
        assert chain.get_block_for_timestamp(1_720_000_000) == 16_605_326

    lookup.assert_called_once_with(16_605_326)


def test_base_get_block_for_timestamp_before_genesis(tmp_path):
    chain = BaseMainnetChain(rpc="http://localhost:8545", abis_path=tmp_path)
    with (
        patch(
            "chain_harvester.adapters.defillama.retry_get_json",
            return_value={"height": 0, "timestamp": 1_686_789_347},
        ),
        pytest.raises(ChainException, match="No base block at or before 1686789346"),
    ):
        chain.get_block_for_timestamp(1_686_789_346)


@pytest.mark.parametrize(
    "response",
    [
        {
            "status": "0",
            "message": "NOTOK",
            "result": "Free API access is not supported for this chain.",
        },
        {"status": "1", "message": "OK", "result": "Error! No closest block found"},
        {"status": "0", "message": "NOTOK", "result": "Max calls per sec rate limit reached"},
    ],
)
def test_get_block_for_timestamp_falls_back_to_defillama_when_explorer_fails(tmp_path, response):
    chain = EthereumMainnetChain(
        rpc="http://localhost:8545", etherscan_api_key="1234", abis_path=tmp_path
    )
    with (
        patch("chain_harvester.mixins.retry_get_json", return_value=response),
        patch(
            "chain_harvester.adapters.defillama.retry_get_json",
            return_value={"height": 21_000_000, "timestamp": 1_796_774_399},
        ) as lookup,
    ):
        assert chain.get_block_for_timestamp(1_796_774_399) == 21_000_000

    lookup.assert_called_once_with("https://coins.llama.fi/block/ethereum/1796774399", timeout=5)


def test_get_block_for_timestamp_uses_explorer(tmp_path):
    chain = EthereumMainnetChain(
        rpc="http://localhost:8545", etherscan_api_key="1234", abis_path=tmp_path
    )
    with (
        patch(
            "chain_harvester.mixins.retry_get_json",
            return_value={"status": "1", "message": "OK", "result": "21000000"},
        ),
        patch("chain_harvester.adapters.defillama.retry_get_json") as lookup,
    ):
        assert chain.get_block_for_timestamp(1_796_774_399) == 21_000_000

    lookup.assert_not_called()


@pytest.mark.parametrize(
    ("chain_class", "name"),
    [
        (FilecoinMainnetChain, "filecoin"),
        (GnosisMainnetChain, "gnosis"),
        (TempoMainnetChain, "tempo"),
        (XLayerMainnetChain, "xlayer"),
    ],
)
def test_get_block_for_timestamp_uses_defillama(tmp_path, chain_class, name):
    chain = chain_class(rpc="http://localhost:8545", abis_path=tmp_path)
    with patch(
        "chain_harvester.adapters.defillama.retry_get_json",
        return_value={"height": 49_690_896, "timestamp": 1_796_774_395},
    ) as lookup:
        assert chain.get_block_for_timestamp(1_796_774_399) == 49_690_896

    lookup.assert_called_once_with(f"https://coins.llama.fi/block/{name}/1796774399", timeout=5)


@pytest.mark.parametrize(
    ("chain_class", "name", "kwargs"),
    [
        (LineaMainnetChain, "linea", {"etherscan_api_key": "1234"}),
        (OptimismMainnetChain, "optimism", {"etherscan_api_key": "1234"}),
        (PlasmaMainnetChain, "plasma", {}),
    ],
)
def test_get_block_for_timestamp_skips_the_explorer(tmp_path, chain_class, name, kwargs):
    chain = chain_class(rpc="http://localhost:8545", abis_path=tmp_path, **kwargs)
    with (
        patch("chain_harvester.mixins.retry_get_json") as explorer,
        patch(
            "chain_harvester.adapters.defillama.retry_get_json",
            return_value={"height": 49_690_896, "timestamp": 1_796_774_395},
        ) as lookup,
    ):
        assert chain.get_block_for_timestamp(1_796_774_399) == 49_690_896

    explorer.assert_not_called()
    lookup.assert_called_once_with(f"https://coins.llama.fi/block/{name}/1796774399", timeout=5)


def test_get_block_for_timestamp_logs_the_fallback_at_info(tmp_path, caplog):
    chain = EthereumMainnetChain(
        rpc="http://localhost:8545", etherscan_api_key="1234", abis_path=tmp_path
    )
    with (
        caplog.at_level(logging.INFO, logger="chain_harvester.chain"),
        patch(
            "chain_harvester.mixins.retry_get_json",
            return_value={"status": "0", "message": "NOTOK", "result": "Invalid API Key"},
        ),
        patch(
            "chain_harvester.adapters.defillama.retry_get_json",
            return_value={"height": 21_000_000, "timestamp": 1_796_774_399},
        ),
    ):
        chain.get_block_for_timestamp(1_796_774_399)

    assert [(r.levelname, "Invalid API Key" in r.message) for r in caplog.records] == [
        ("INFO", True)
    ]


def test_get_block_for_timestamp_fails_without_a_lookup(tmp_path):
    chain = TenderlyTestNetChain(
        rpc="http://localhost:8545",
        abis_path=tmp_path,
        account="a",
        project="p",
        testnet_id="t",
        api_key="k",
    )
    with (
        patch("chain_harvester.adapters.defillama.retry_get_json") as lookup,
        pytest.raises(NotImplementedError),
    ):
        chain.get_block_for_timestamp(1_796_774_399)

    lookup.assert_not_called()


def test_defillama_walk_back_is_capped(tmp_path):
    chain = BaseMainnetChain(rpc="http://localhost:8545", abis_path=tmp_path)
    with (
        patch(
            "chain_harvester.adapters.defillama.retry_get_json",
            return_value={"height": 16_605_400, "timestamp": 1_720_000_100},
        ),
        patch.object(chain, "get_timestamp_for_block", return_value=1_720_000_050) as lookup,
    ):
        assert chain.get_block_for_timestamp(1_720_000_000) == 16_605_394

    assert lookup.call_count == 6


def test__load_abi__abi():
    with tempfile.TemporaryDirectory() as temp_dir:
        contract_address = "0xExampleAddress"
        sample_abi = {"example": "abi"}
        abi_path = os.path.join(temp_dir, f"{contract_address}.json")

        with open(abi_path, "w") as f:
            json.dump(sample_abi, f)

        chain = EthereumMainnetChain(
            rpc_nodes=RPC_NODES, abis_path=temp_dir, etherscan_api_key="1234"
        )

        with patch.object(chain, "_fetch_abi_from_chain", return_value=sample_abi):
            loaded_abi = chain.load_abi(contract_address)
            assert loaded_abi == sample_abi

        assert os.path.exists(abi_path)


def test__load_abi__contract():
    with tempfile.TemporaryDirectory() as temp_dir:
        contract_address = "0x6b175474e89094c44da98b954eedeac495271d0f"
        sample_abi = {"example": "abi"}
        abi_path = os.path.join(temp_dir, f"{contract_address}.json")

        with open(abi_path, "w") as f:
            json.dump(sample_abi, f)

        chain = EthereumMainnetChain(
            rpc_nodes=RPC_NODES, abis_path=temp_dir, etherscan_api_key="1234"
        )

        with patch.object(chain, "_fetch_abi_from_chain", return_value=sample_abi):
            loaded_abi = chain.load_abi(contract_address)
            assert loaded_abi == sample_abi

        assert os.path.exists(abi_path)


def test__to_hex_topic():
    chain = EthereumMainnetChain(rpc_nodes=RPC_NODES, etherscan_api_key="1234")
    assert (
        chain.to_hex_topic("File(bytes32,bytes32,uint256)")
        == "0x851aa1caf4888170ad8875449d18f0f512fd6deb2a6571ea1a41fb9f95acbcd1"
    )


def test__multicall_address():
    chain = EthereumMainnetChain(rpc_nodes=RPC_NODES, etherscan_api_key="1234")
    assert chain.get_multicall_address() == "0xcA11bde05977b3631167028862bE2a173976CA11"


def test__chainlink_price_feed_for_asset_symbol():
    chain = EthereumMainnetChain(rpc_nodes=RPC_NODES, etherscan_api_key="1234")
    feed = chain.chainlink_price_feed_for_asset_symbol("DAI")
    assert feed == "0xAed0c38402a5d19df6E4c03F4E2DceD6e29c1ee9"


def test__chainlink_price_feed_for_asset_symbol_mapping():
    chain = EthereumMainnetChain(rpc_nodes=RPC_NODES, etherscan_api_key="1234")
    feed = chain.chainlink_price_feed_for_asset_symbol("WETH")
    assert feed == "0x5f4eC3Df9cbd43714FE2740f5E3616155c5b8419"


@pytest.fixture
def chain_with_s3(tmp_path):
    with mock_aws():
        # Set up fake S3
        s3 = boto3.client("s3", region_name="eu-west-1")
        bucket = "test-bucket"
        s3.create_bucket(
            Bucket=bucket, CreateBucketConfiguration={"LocationConstraint": "eu-west-1"}
        )

        # Build chain with fake S3
        chain = Chain(
            chain="ethereum",
            network="mainnet",
            rpc="http://fake-rpc",
            rpc_nodes={"ethereum": {"mainnet": "http://fake-rpc"}},
            abis_path=str(tmp_path),
            chain_id=1,
            s3={
                "bucket_name": bucket,
                "dir": "abis",
                "region": "eu-west-1",
            },
        )
        chain.s3 = s3

        yield chain, s3, bucket


def test_upload_and_fetch_abi(chain_with_s3):
    chain, s3, bucket = chain_with_s3
    fake_abi = [{"type": "function", "name": "transfer"}]
    address = "0x1234567890abcdef1234567890abcdef12345678"

    # load abi and mock return_value for fetching abi from chainb
    with patch.object(chain, "_fetch_abi_from_chain", return_value=fake_abi):
        chain.load_abi(address)

    # Check object really exists in fake S3
    key = f"abis/ethereum/mainnet/{address}.json"
    obj = s3.get_object(Bucket=bucket, Key=key)
    stored = json.loads(obj["Body"].read())
    assert stored == fake_abi

    assert chain._abis[address] == fake_abi

    # Fetch again and make sure we only fetch from s3 and that _fetch_abi_from_chain is not called
    chain._abis.clear()  # clear cached abis
    with patch.object(chain, "_fetch_abi_from_chain") as mock_fetch:
        chain.load_abi(address)
        assert not mock_fetch.called
    assert chain._abis[address] == fake_abi


def test__register_abi__skips_lookup(tmp_path):
    # A registered ABI must be served from the cache without touching local
    # storage, S3, or the explorer — the whole point is that the explorer may
    # not have matched the contract yet.
    contract_address = "0x19D55F7Fe2d3962796F5825cbdaE2dD493Be0986"
    sample_abi = [{"type": "event", "name": "Deposit", "inputs": [], "anonymous": False}]
    chain = EthereumMainnetChain(
        rpc_nodes=RPC_NODES, etherscan_api_key="1234", abis_path=str(tmp_path)
    )

    chain.register_abi(contract_address, sample_abi)

    with patch.object(chain, "_fetch_abi_from_chain") as fetch:
        assert chain.load_abi(contract_address) == sample_abi
        assert chain.load_abi(contract_address.lower()) == sample_abi
        fetch.assert_not_called()


def test__register_abi__persists_to_local_file(tmp_path):
    contract_address = "0x19D55F7Fe2d3962796F5825cbdaE2dD493Be0986"
    sample_abi = [{"type": "event", "name": "Deposit", "inputs": [], "anonymous": False}]
    chain = EthereumMainnetChain(
        rpc_nodes=RPC_NODES, etherscan_api_key="1234", abis_path=str(tmp_path)
    )

    chain.register_abi(contract_address, sample_abi)

    assert json.loads((tmp_path / f"{contract_address.lower()}.json").read_text()) == sample_abi
    fresh = EthereumMainnetChain(
        rpc_nodes=RPC_NODES, etherscan_api_key="1234", abis_path=str(tmp_path)
    )
    with patch.object(fresh, "_fetch_abi_from_chain") as fetch:
        assert fresh.load_abi(contract_address) == sample_abi
        fetch.assert_not_called()


def test__register_abi__persists_to_s3(tmp_path):
    contract_address = "0x19D55F7Fe2d3962796F5825cbdaE2dD493Be0986"
    sample_abi = [{"type": "event", "name": "Deposit", "inputs": [], "anonymous": False}]
    chain = EthereumMainnetChain(
        rpc_nodes=RPC_NODES, etherscan_api_key="1234", abis_path=str(tmp_path)
    )
    chain.s3 = MagicMock()
    chain.s3_bucket_name = "bucket"
    chain.s3_dir = "app"

    chain.register_abi(contract_address, sample_abi)

    chain.s3.put_object.assert_called_once_with(
        Bucket="bucket",
        Key=f"app/ethereum/mainnet/{contract_address.lower()}.json",
        Body=json.dumps(sample_abi),
        ContentType="application/json",
    )


def test__register_abi__evicts_cached_contract(tmp_path):
    contract_address = "0x19D55F7Fe2d3962796F5825cbdaE2dD493Be0986"
    chain = EthereumMainnetChain(
        rpc_nodes=RPC_NODES, etherscan_api_key="1234", abis_path=str(tmp_path)
    )
    chain._contracts[Web3.to_checksum_address(contract_address)] = "stale"

    chain.register_abi(contract_address, [])

    assert Web3.to_checksum_address(contract_address) not in chain._contracts


def test_rpc_timeout_defaults_to_60_seconds():
    chain = EthereumMainnetChain(rpc="http://localhost:8545", etherscan_api_key="1234")
    assert chain.w3.provider._request_kwargs["timeout"] == 60


def test_rpc_timeout_applies_to_web3_provider():
    chain = EthereumMainnetChain(
        rpc="http://localhost:8545", etherscan_api_key="1234", rpc_timeout=15
    )
    assert chain.w3.provider._request_kwargs["timeout"] == 15


def test_rpc_timeout_applies_to_batch_eth_calls():
    chain = EthereumMainnetChain(
        rpc="http://localhost:8545", etherscan_api_key="1234", rpc_timeout=15
    )
    with patch("chain_harvester.chain.requests.post") as post:
        post.return_value.json.return_value = []
        chain.batch_eth_calls([])
    assert post.call_args.kwargs["timeout"] == 15
