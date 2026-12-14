import asyncio
import json
import logging
import random
import urllib.parse

from environs import env

from chain_harvester.exceptions import ChainException
from chain_harvester.utils.explorer import parse_block_number
from chain_harvester_async.mixins.base import BaseExplorerMixin
from chain_harvester_async.utils.http import retry_get_json

log = logging.getLogger(__name__)

RATE_LIMIT_RETRIES = 4
RATE_LIMIT_BACKOFF = 1


def is_rate_limited(data):
    return data.get("status") == "0" and "rate limit" in str(data.get("result")).lower()


class EtherscanMixin(BaseExplorerMixin):
    def __init__(
        self,
        etherscan_api_key=None,
        *args,
        **kwargs,
    ):
        self.etherscan_api_key = etherscan_api_key or env("ETHERSCAN_API_KEY", None)
        self.etherscan_url = "https://api.etherscan.io/v2"
        super().__init__(*args, **kwargs)

    async def _get_etherscan_json(self, url, **kwargs):
        for attempt in range(RATE_LIMIT_RETRIES):
            data = await retry_get_json(url, **kwargs)
            if not is_rate_limited(data):
                return data
            delay = RATE_LIMIT_BACKOFF * 2**attempt + random.uniform(0, RATE_LIMIT_BACKOFF)  # noqa: S311
            log.info(
                "Etherscan rate limit reached (%s). Retrying in %.1f seconds (attempt %s/%s)",
                data.get("result"),
                delay,
                attempt + 1,
                RATE_LIMIT_RETRIES,
            )
            await asyncio.sleep(delay)
        return await retry_get_json(url, **kwargs)

    async def get_abi_from_source(self, contract_address):
        query_params = {
            "chainid": self.chain_id,
            "module": "contract",
            "action": "getabi",
            "address": contract_address,
            "apikey": self.etherscan_api_key,
        }
        url = f"{self.etherscan_url}/api?{urllib.parse.urlencode(query_params)}"

        try:
            data = await self._get_etherscan_json(url, timeout=5)
        except TimeoutError:
            log.exception(
                "Timeout when getting abi from %s",
                self.etherscan_url,
                extra={"contract_address": contract_address},
            )
            raise

        if data["status"] != "1":
            raise ChainException(f"Request to {self.etherscan_url} failed: {data['result']}")

        abi = json.loads(data["result"])
        return abi

    async def get_explorer_block_before_timestamp(self, timestamp):
        query_params = {
            "chainid": self.chain_id,
            "module": "block",
            "action": "getblocknobytime",
            "timestamp": timestamp,
            "closest": "before",
            "apikey": self.etherscan_api_key,
        }
        url = f"{self.etherscan_url}/api?{urllib.parse.urlencode(query_params)}"
        data = await self._get_etherscan_json(url)
        return parse_block_number(self.etherscan_url, data)
