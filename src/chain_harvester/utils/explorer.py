from chain_harvester.exceptions import ChainException


def parse_block_number(source, data):
    result = data.get("result")
    if isinstance(result, dict):
        result = result.get("blockNumber")

    if data.get("status") != "1" or not str(result).isdigit():
        raise ChainException(f"Request to {source} failed: {data.get('result')}")

    return int(result)
