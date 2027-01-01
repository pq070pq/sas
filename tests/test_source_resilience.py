import asyncio
import time
import unittest
from unittest.mock import patch

from app import globenewswire, market, scanner
from app.key_pool import KeyPool


class FakeResponse:
    def __init__(self, status=200, text="", data=None, headers=None):
        self.status_code = status
        self.text = text
        self._data = data
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("status")

    def json(self):
        return self._data


def fake_client(handler, calls):
    class Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, **kwargs):
            calls.append((url, kwargs))
            result = handler(url, kwargs)
            if asyncio.iscoroutine(result):
                result = await result
            if isinstance(result, Exception):
                raise result
            return result
    return Client


async def no_sleep(*_args):
    return None


class GlobeNewswireFeedTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for target, value in (
            ("_FEED_CACHE", {}), ("_FEED_LOCK", asyncio.Lock()),
            ("_FEED_STATE", {"paused_until": 0.0, "refusals": 0}),
        ):
            patcher = patch.object(globenewswire, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def _read(self, handler, times=1):
        calls = []
        with patch.object(globenewswire.httpx, "AsyncClient", fake_client(handler, calls)), \
                patch.object(globenewswire.asyncio, "sleep", no_sleep), \
                patch.object(globenewswire, "_parse_feed", lambda text, name: [{"title": name}]):
            for _ in range(times):
                items = await globenewswire.read_feeds()
        return items, calls

    async def test_callers_share_one_copy_of_each_feed(self):
        items, calls = await self._read(lambda *_: FakeResponse(text="x"), times=3)
        self.assertEqual(len(calls), len(globenewswire._FEEDS))
        self.assertEqual(len(items), len(globenewswire._FEEDS))

    async def test_refusal_stops_requests_instead_of_repeating_them(self):
        items, calls = await self._read(lambda *_: FakeResponse(status=403), times=3)
        self.assertEqual((items, len(calls)), ([], 1))

    async def test_unreachable_site_costs_one_timeout_only(self):
        _items, calls = await self._read(lambda *_: TimeoutError(), times=2)
        self.assertEqual(len(calls), 1)


class NasdaqListingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        patcher = patch.object(
            scanner, "_nasdaq_state", {"rows": {}, "task": None, "retry_at": 0.0, "error": None})
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def _rows(*_args):
        return FakeResponse(data={"data": {"rows": [{"symbol": "ABCD"}]}})

    async def test_lists_are_reused_between_scans(self):
        calls = []
        with patch.object(scanner.httpx, "AsyncClient", fake_client(self._rows, calls)):
            first = await scanner._nasdaq_listing()
            await scanner._nasdaq_listing()
        self.assertEqual(set(first), {"NASDAQ", "NYSE", "AMEX"})
        self.assertEqual(len(calls), 3)

    async def test_failure_is_reported_and_not_retried_immediately(self):
        calls = []
        with patch.object(scanner.httpx, "AsyncClient", fake_client(lambda *_: TimeoutError(), calls)):
            for _ in range(2):
                with self.assertRaises(scanner.NasdaqListingUnavailable):
                    await scanner._nasdaq_listing()
        self.assertEqual(len(calls), 1)

    async def test_slow_list_does_not_hold_the_scan_and_serves_the_next_one(self):
        gate = asyncio.Event()

        async def slow():
            await gate.wait()
            return self._rows()

        with patch.object(scanner.httpx, "AsyncClient", fake_client(lambda *_: slow(), [])), \
                patch.object(scanner, "_NASDAQ_WAIT_SECONDS", 0.01):
            with self.assertRaises(scanner.NasdaqListingUnavailable):
                await scanner._nasdaq_listing()
            gate.set()
            await scanner._nasdaq_state["task"]
            self.assertEqual(len(await scanner._nasdaq_listing()), 3)

    async def test_old_prices_never_reach_a_scan(self):
        old = time.monotonic() - scanner._NASDAQ_MAX_AGE_SECONDS - 1
        scanner._nasdaq_state["rows"] = {"NYSE": (old, [{"symbol": "OLD"}])}
        scanner._nasdaq_state["retry_at"] = time.monotonic() + 60
        with self.assertRaises(scanner.NasdaqListingUnavailable):
            await scanner._nasdaq_listing()


class QuoteKeyTests(unittest.IsolatedAsyncioTestCase):
    async def test_symbol_without_price_does_not_block_the_finnhub_key(self):
        pool = KeyPool(["test-key"])
        calls = []
        with patch.object(market.settings, "finnhub_api_key", "test-key"), \
                patch.object(market._finnhub_quote, "_pool", pool, create=True), \
                patch.object(market.httpx, "AsyncClient", fake_client(lambda *_: FakeResponse(data={"c": 0}), calls)):
            self.assertIsNone(await market._finnhub_quote("NOPE"))
        self.assertEqual((await pool.snapshot())["available"], 1)

    async def test_symbol_outside_plan_does_not_block_the_fmp_key(self):
        pool = KeyPool(["test-key"])
        with patch.object(market.settings, "fmp_api_key", "test-key"), \
                patch.object(market.settings, "fmp_api_keys", ""), \
                patch.object(market._fmp_quote, "_pool", pool, create=True), \
                patch.object(market._fmp_quote, "_pool_keys", ("test-key",), create=True), \
                patch.object(market.httpx, "AsyncClient", fake_client(lambda *_: FakeResponse(status=402), [])):
            self.assertIsNone(await market._fmp_quote("NOPE"))
        self.assertEqual((await pool.snapshot())["available"], 1)


class FinvizTests(unittest.IsolatedAsyncioTestCase):
    async def test_paid_export_is_not_requested_again_on_every_scan(self):
        calls = []
        client = fake_client(lambda *_: FakeResponse(text="<!DOCTYPE html><html></html>"), calls)()
        with patch.object(scanner, "_finviz_retry", {"at": 0.0}), \
                patch.object(scanner._finviz_speculative_cache, "get", lambda *_: None):
            for _ in range(3):
                try:
                    await scanner._discover_finviz_speculative(client)
                except ValueError:
                    pass
        self.assertEqual(len(calls), 1)
        self.assertEqual(scanner._finviz_speculative_diagnostics["status"], "requires_subscription")


if __name__ == "__main__":
    unittest.main()
