"""Real transport with synthetic HTTP replies. Never submit to a provider."""
import dataclasses
import json
import os
import time
import unittest
from unittest.mock import Mock, patch

from decision_router import providers as p, router


QUESTION = {"q": {"type": "noul", "instructions": "Check this"}}


class RateLimitTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.response = Mock(status=429)
        self.response.getheader.return_value = "60"
        conn = Mock(sock=None)
        conn.request.side_effect = lambda method, path, body, headers: self.calls.append(
            (path, json.loads(body)["model"]))
        conn.getresponse.return_value = self.response
        for stub in (patch.object(p.http.client, "HTTPSConnection", return_value=conn),
                     patch.object(router.cache, "circuit_is_open", return_value=False),
                     patch.dict(os.environ, BIZROUTER_API_KEY="offline-test-key")):
            stub.start()
            self.addCleanup(stub.stop)
        self.client = p.Client(time.monotonic() + 3)
        self.client.send_guard = Mock()

    def submit(self, policy=None):
        meta = {}
        with self.assertRaises(p.ProviderError) as exc:
            router._decide_with_fallback(self.client, p.JEV, "synthetic", QUESTION,
                                         policy or router.Policy(), meta)
        self.response.read.assert_not_called()
        self.response.read1.assert_not_called()
        return exc.exception, meta

    def test_retry_wait_applies_to_every_decision_model_without_sleeping(self):
        policy = dataclasses.replace(router.Policy(), fallback_models=(p.GEMINI, p.PPLX))
        with patch.object(p.time, "sleep", side_effect=AssertionError):
            error, meta = self.submit(policy)
        self.assertEqual(self.calls, [("/v1/decisions", p.JEV)])
        self.client.send_guard.reserve.assert_called_once_with(p.JEV)
        self.assertEqual((error.code, error.stage, error.retry_after), ("rate_limit", "after_send", 60))
        self.assertEqual(meta["_skipped"], {p.GEMINI: "retry_after", p.PPLX: "retry_after"})
        self.assertIn("60s", meta["_failures"][0])

    def test_default_and_budget_preserve_stop_reason(self):
        err, info = self.submit()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(info["_skipped"][p.GEMINI], "retry_after")
        policy = router.Policy()
        self.client = p.Client(time.monotonic() + 3)
        err, info = self.submit(dataclasses.replace(
            policy, calibration=dataclasses.replace(policy.calibration, cost_budget=1.0)))
        self.assertEqual(info["budget_stop"], "unknown_retry_cost")
        self.assertEqual(len(self.calls), 2)

    def test_bad_or_absent_header_keeps_legacy_fallback_and_no_raw_text(self):
        for value in (None, "", "bogus-private-data", "-1", "1.5", "2, 4", "0",
                      "Sun, 06 Nov 1994 08:49:37 GMT", "12\r\nInjected: text"):
            with self.subTest(value=value):
                self.response.getheader.return_value = value
                self.calls.clear()
                err, meta = self.submit()
                self.assertEqual([model for _, model in self.calls], [p.JEV, p.GEMINI])
                self.assertIsNone(err.retry_after)
                self.assertNotIn("bogus", repr(meta))

    def test_extreme_and_http_date(self):
        self.assertEqual(p._retry_seconds(" Sun, 06 Nov 1994 08:49:37 GMT ", now=784111776.4), 1)
        self.assertEqual(p._retry_seconds("005", now=12), 5)
        self.assertIsNone(p._retry_seconds("Sun, 39 Nov 1994 08:49:37 GMT", now=0))
        self.response.getheader.return_value = "9" * 5000
        err, meta = self.submit()
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn("9999999", repr(meta))
        self.assertEqual(err.code, "rate_limit")

    def test_scoped_to_client_credential_and_path_before_reserving(self):
        self.submit()
        with self.assertRaises(p.ProviderError) as ctx:
            self.client.decide(p.GEMINI, "test", QUESTION)
        self.assertEqual(ctx.exception.stage, "before_send")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.client.send_guard.reserve.call_count, 1)
        with self.assertRaises(p.ProviderError):
            self.client.embed(["example"])
        self.assertNotEqual(self.calls[-1][0], "/v1/decisions")
        with patch.dict(os.environ, BIZROUTER_API_KEY="a-different-fake-key"):
            self.submit()
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.client.send_guard.reserve.call_count, 3)
        self.assertNotIn("offline-test-key", repr(vars(self.client)))

    def test_expiry_uses_monotonic_time(self):
        now = time.monotonic()
        self.client = p.Client(now + 100)
        with patch.object(p.time, "monotonic", return_value=now):
            self.submit()
        with patch.object(p.time, "monotonic", return_value=now + 60):
            self.submit()
        self.assertEqual(len(self.calls), 2)

    def test_authentication_is_not_a_retryable_response(self):
        self.response.status = 401
        err, _ = self.submit()
        self.assertEqual((err.code, err.retry_after), ("authentication", None))
        self.assertEqual(len(self.calls), 1)
        self.response.getheader.assert_not_called()

    def test_imf_obsolete_formats_and_invalid_header_getter(self):
        for header in ("Sunday, 06-Nov-94 08:49:37 GMT", "Sun Nov  6 08:49:37 1994"):
            self.assertEqual(p._retry_seconds(header, now=784111776), 1)
        for header in ("Bad, 06 Nov 1994 08:49:37 GMT", "Sun, 06 Nov 1994 08:49:37 PST",
                       "Sun, 06 Nov 1994 28:49:37 GMT"):
            self.assertIsNone(p._retry_seconds(header, now=0))
        self.response.getheader.side_effect = ValueError("private")
        err, info = self.submit()
        self.assertEqual(err.code, "rate_limit")
        self.assertNotIn("private", repr(info))

    def test_suppressed_calls_reach_telemetry_without_biasing_circuit_state(self):
        policy = dataclasses.replace(router.Policy(), circuit_failure_threshold=2)
        with patch.object(router.cache, "circuit_record_failure") as failure:
            _, info = self.submit(policy)
            stages = router.cache._clean_stages(router._stage_entries(self.client, info))
            self.assertEqual(stages["gemini"]["status"], "skipped:retry_after")
            self.assertEqual(stages["gemini"]["calls"], 0)
            with self.assertRaises(p.ProviderError):
                router._decide_with_fallback(self.client, p.GEMINI, "synthetic", QUESTION, policy, {})
            self.assertEqual(failure.call_count, 1)
            self.assertEqual(self.client.stage_stats[p.GEMINI]["status"], "skipped:retry_after")
            self.assertEqual(self.client.stage_stats[p.JEV]["status"], "failed:rate_limit")

    def test_rfc850_fifty_year_boundary_includes_month_and_day(self):
        now = p.datetime(2026, 1, 1, tzinfo=p.timezone.utc).timestamp()
        self.assertIsNone(p._retry_seconds("Friday, 31-Dec-76 23:59:59 GMT", now=now))
        self.assertGreater(p._retry_seconds("Wednesday, 01-Jan-76 00:00:00 GMT", now=now), 0)

    def test_real_success_replaces_a_prior_local_skip(self):
        now = time.monotonic()
        self.client = p.Client(now + 100)
        with patch.object(p.time, "monotonic", return_value=now):
            self.submit()
            with self.assertRaises(p.ProviderError):
                self.client.decide(p.GEMINI, "synthetic", QUESTION)
        with patch.object(p.time, "monotonic", return_value=now + 61):
            with patch.object(p, "_exchange", return_value={}):
                with self.client._timed(p.GEMINI):
                    self.client._post(p.GEMINI, "/v1/decisions", {})
        self.assertEqual(self.client.stage_stats[p.GEMINI]["status"], "ok")
        self.assertEqual(self.client.stage_stats[p.GEMINI]["calls"], 1)
