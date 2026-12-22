import asyncio
import json
import logging

from aiohttp import (
    ClientConnectionResetError,
    ClientConnectorError,
    ClientOSError,
    ClientResponseError,
    ServerDisconnectedError,
)
from web3 import AsyncHTTPProvider
from web3._utils.http_session_manager import HTTPSessionManager
from web3.providers.rpc.utils import (
    REQUEST_RETRY_ALLOWLIST,
    ExceptionRetryConfiguration,
    check_if_retry_on_failure,
)

log = logging.getLogger(__name__)

# A node, or the proxy in front of it, answers these while it is briefly down or rate
# limiting. Alchemy's 503 outages last up to about a minute.
UNAVAILABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
UNAVAILABLE_RETRY_DELAYS = (1, 2, 4, 8, 16, 32)
DISCONNECT_RETRY_DELAYS = (0.5, 1)


class NodeUnavailableError(ClientResponseError):
    """The RPC answered 429, or another `UNAVAILABLE_STATUSES` status without a JSON-RPC
    body."""


def _is_json(body):
    try:
        json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return False
    return True


class CustomHTTPSessionManager(HTTPSessionManager):
    # Closing a session fails its calls in flight with ServerDisconnectedError. Resending one
    # would make web3 open a new session that nobody closes.
    closed = False

    async def async_get_response_from_post_request(self, endpoint_uri, *args, **kwargs):
        # A node can close a kept-alive connection just as we send on it, and aiohttp never
        # resends a POST. Retried here and not in the provider, because web3's provider retry
        # skips batches and methods outside its allowlist, such as debug_traceTransaction.
        for delay in (*DISCONNECT_RETRY_DELAYS, None):
            try:
                return await super().async_get_response_from_post_request(
                    endpoint_uri, *args, **kwargs
                )
            except ClientConnectorError:
                raise
            except (ServerDisconnectedError, ClientConnectionResetError, ClientOSError) as e:
                if delay is None or self.closed:
                    raise
                log.info("RPC connection dropped (%s); retrying in %ss", type(e).__name__, delay)
                await asyncio.sleep(delay)
                if self.closed:
                    raise

    async def async_make_post_request(self, endpoint_uri, data, **kwargs):
        # Web3's stock session manager calls `response.raise_for_status()`, which
        # discards the body — but some RPCs return JSON-RPC error payloads with a
        # non-200 status, and those must reach web3's decoder so the caller sees the
        # RPC's actual error. An error status WITHOUT a JSON body (a bare 429/5xx
        # from a rate limiter or proxy) is different: passed through, it surfaces as
        # JSONDecodeError('') in the decoder, so raise it as the ClientResponseError
        # it really is. A 429 raises whatever its body, because Alchemy sends its
        # compute-unit limit as JSON. `raise_for_status=False` per request: the session
        # web3 builds itself when none is cached raises on every error status before we
        # see it.
        response = await self.async_get_response_from_post_request(
            endpoint_uri, data=data, raise_for_status=False, **kwargs
        )
        body = await response.read()
        if response.status == 429 or (response.status >= 400 and not _is_json(body)):
            snippet = body[:200].decode(errors="replace")
            error = (
                NodeUnavailableError
                if response.status in UNAVAILABLE_STATUSES
                else ClientResponseError
            )
            raise error(
                response.request_info,
                response.history,
                status=response.status,
                message=f"{response.reason}; body={snippet!r}",
                headers=response.headers,
            )
        return body


class CustomAsyncHTTPProvider(AsyncHTTPProvider):
    """Retries a node that is down for up to a minute (`UNAVAILABLE_RETRY_DELAYS`).
    Timeouts and refused connections keep web3's short retry: multicall shrinks a batch
    only after a timeout reaches it, so a long wait there would stall the shrinking."""

    def __init__(self, *args, request_kwargs=None, **kwargs):
        kwargs.setdefault(
            "exception_retry_configuration",
            ExceptionRetryConfiguration(
                errors=(ClientConnectorError, asyncio.TimeoutError),
                retries=3,
                backoff_factor=0.5,
                method_allowlist=REQUEST_RETRY_ALLOWLIST,
            ),
        )
        super().__init__(*args, request_kwargs=request_kwargs, **kwargs)
        self._request_session_manager = CustomHTTPSessionManager()

    async def _make_request(self, method, request_data):
        config = self.exception_retry_configuration
        if config is not None and check_if_retry_on_failure(method, config.method_allowlist):
            for attempt, delay in enumerate(UNAVAILABLE_RETRY_DELAYS, start=1):
                try:
                    return await super()._make_request(method, request_data)
                except NodeUnavailableError as e:
                    # INFO, not WARNING: callers' Sentry logging turns a WARNING into
                    # an event, and a retry that later succeeds is not one.
                    log.info(
                        "%s failed with %s %s; retrying in %ss (%s/%s)",
                        method,
                        e.status,
                        e.message,
                        delay,
                        attempt,
                        len(UNAVAILABLE_RETRY_DELAYS),
                    )
                    await asyncio.sleep(delay)
        return await super()._make_request(method, request_data)

    async def disconnect(self):
        self._request_session_manager.closed = True
        await super().disconnect()
