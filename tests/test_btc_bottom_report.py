import datetime
import tempfile
import unittest
from math import exp, log, log10
from pathlib import Path
from ssl import SSLCertVerificationError
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import requests
from urllib3.exceptions import MaxRetryError, NewConnectionError, ProtocolError, SSLError

import trend_detector as td
from btc_bottom_report import BtcBottomReport


BEIJING = ZoneInfo("Asia/Shanghai")
REPORT_DATE = datetime.date(2026, 11, 30)
DAY_MS = 86_400_000


def candles(boundary_ms, period_ms, count):
    return [
        [opened, "70000", "70000", "70000", "70000", "1", opened + period_ms - 1]
        for opened in range(boundary_ms - count * period_ms, boundary_ms + 1, period_ms)
    ]


class BottomReportDataTests(unittest.TestCase):
    def setUp(self):
        self.report_date = REPORT_DATE
        self.market_date = self.report_date - datetime.timedelta(days=1)
        self.boundary_ms = int(datetime.datetime.combine(
            self.report_date, datetime.time(), datetime.timezone.utc
        ).timestamp() * 1000)
        self.chain = {
            "time": f"{self.market_date}T00:00:00.000000000Z",
            "AssetEODCompletionTime": str(self.boundary_ms // 1000 + 3600),
            "CapMVRVCur": "1.12",
            "CapMrktCurUSD": "1120000000000",
            "SplyCur": "20000000",
        }
        self.fear = {
            "timestamp": str(self.boundary_ms // 1000),
            "value": "11",
            "value_classification": "Extreme Fear",
        }
        self.daily = candles(self.boundary_ms, DAY_MS, 471)
        self.weekly = candles(self.boundary_ms, 7 * DAY_MS, 200)
        self.ticker = {"lastPrice": "59348", "priceChangePercent": "-0.69"}
        self.http_calls = []

    def build_report(self, invalid_json_from=None, *, bottom_five_yesterday=False):
        from btc_bottom_report import build_btc_bottom_report

        partial_bar = self.daily[-1]
        partial_bar[4] = "900000"
        responses = {
            "asset-metrics": {"data": [self.chain]},
            "fng": {"data": [self.fear]},
            "1d": self.daily,
            "1w": self.weekly,
            "24hr": self.ticker,
        }

        def request(session, method, url, *, params, timeout, **kwargs):
            key = params["interval"] if url.endswith("/klines") else url.rstrip("/").rsplit("/", 1)[-1]
            self.http_calls.append((session, key, params))
            if key == invalid_json_from:
                return Mock(json=Mock(side_effect=ValueError("HTML instead of JSON")))
            return Mock(json=Mock(return_value=responses[key]))

        with patch("btc_bottom_report.requests.Session.request", autospec=True, side_effect=request):
            return build_btc_bottom_report(self.report_date, bottom_five_yesterday=bottom_five_yesterday)

    def test_formats_complete_report_with_closed_candles_and_consistent_chain_snapshot(self):
        report = self.build_report()
        for value in (
            "BTC 底部指标日报 2026-11-30", "2026-11-29", "59,348.00", "-0.69%", "11 (Extreme Fear)",
            "AHR999", "Pi Cycle Bottom", "52,150.00", "70,000.00", "200WMA",
            "50,000.00", "MVRV 1.12", "+12.00%", "底部评分 3/5",
        ):
            with self.subTest(value=value):
                self.assertIn(value, report)
        self.assertNotIn("顶部", report)
        self.assertNotIn("Pi Cycle Top", report)

    def test_waits_for_target_chain_date_and_completion_marker(self):
        from btc_bottom_report import BottomDataUnavailable

        for fields in (
            {"time": "2026-11-28T00:00:00Z"},
            {"AssetEODCompletionTime": None},
            {"AssetEODCompletionTime": str(self.boundary_ms // 1000 - 1)},
            {"CapMVRVCur": None},
        ):
            with self.subTest(fields=fields), patch.dict(self.chain, fields):
                with self.assertRaises(BottomDataUnavailable):
                    self.build_report()

    def test_waits_for_current_fear_index(self):
        from btc_bottom_report import BottomDataUnavailable

        self.fear["timestamp"] = str((self.boundary_ms - DAY_MS) // 1000)
        with self.assertRaises(BottomDataUnavailable):
            self.build_report()

    def test_retries_plain_value_error_from_non_json_source(self):
        from btc_bottom_report import BottomDataUnavailable

        with self.assertRaisesRegex(BottomDataUnavailable, "JSON"):
            self.build_report(invalid_json_from="asset-metrics")

    def test_requests_closed_bars_with_a_single_http_session(self):
        self.build_report()
        self.assertEqual(len({session for session, _, _ in self.http_calls}), 1)
        for _, key, params in self.http_calls:
            if key in {"1d", "1w"}:
                with self.subTest(interval=key):
                    self.assertEqual(params["endTime"], self.boundary_ms - 1)

    def test_midweek_alignment_and_variable_price_calculations(self):
        self.report_date += datetime.timedelta(days=2)
        self.market_date += datetime.timedelta(days=2)
        weekly_boundary = self.boundary_ms
        self.boundary_ms += 2 * DAY_MS
        self.chain["time"] = f"{self.market_date}T00:00:00Z"
        self.chain["AssetEODCompletionTime"] = str(self.boundary_ms // 1000 + 3600)
        self.fear["timestamp"] = str(self.boundary_ms // 1000)
        daily_prices = [20_000 + index * 137 for index in range(510)]
        weekly_prices = [35_000 + index * 203 for index in range(205)]
        self.daily = candles(self.boundary_ms, DAY_MS, len(daily_prices))
        self.weekly = candles(weekly_boundary, 7 * DAY_MS, len(weekly_prices))
        for row, close in zip(self.daily, daily_prices):
            row[4] = str(close)
        for row, close in zip(self.weekly, weekly_prices):
            row[4] = str(close)
        self.weekly[-1][4] = "900000"

        report = self.build_report()
        dca = exp(sum(log(price) for price in daily_prices[-200:]) / 200)
        age = (self.market_date - datetime.date(2009, 1, 3)).days
        ahr999 = daily_prices[-1] ** 2 / (dca * 10 ** (5.84 * log10(age) - 17.01))
        sma = 0.745 * sum(daily_prices[-471:]) / 471
        weight = 2 / 151
        ema = daily_prices[0] * (1 - weight) ** (len(daily_prices) - 1)
        ema += sum(price * weight * (1 - weight) ** offset
                   for offset, price in enumerate(reversed(daily_prices[1:])))
        wma = sum(weekly_prices[-200:]) / 200
        self.assertIn(f"AHR999（本地估算）{ahr999:.4f}", report)
        self.assertIn(f"慢线 {sma:,.2f} / 快线 {ema:,.2f} / gap {1 - sma / ema:.1%}", report)
        self.assertIn(f"200WMA {wma:,.2f} USDT", report)

    def test_each_score_condition_at_and_around_its_boundary(self):
        from btc_bottom_report import _bottom_signal_flags

        values = ("Fear", 0.45, 100.0001, 100, 1.0001, 100.0001, 100)
        for index, label_index, value, matched in (
            (0, 0, "Fear", False),
            (0, 0, "Extreme Fear", True),
            (1, 1, 0.4499, True),
            (1, 1, 0.45, False),
            (1, 1, 0.4501, False),
            (2, 2, 99.9999, True),
            (2, 2, 100, True),
            (2, 2, 100.0001, False),
            (4, 3, 0.9999, True),
            (4, 3, 1, True),
            (4, 3, 1.0001, False),
            (5, 4, 99.9999, True),
            (5, 4, 100, True),
            (5, 4, 100.0001, False),
        ):
            with self.subTest(index=index, value=value):
                args = (*values[:index], value, *values[index + 1:])
                flags = _bottom_signal_flags(*args)
                self.assertEqual([flag for _, flag in flags], [i == label_index and matched for i in range(5)])

    def test_top_signals_score_each_configured_threshold_once(self):
        from btc_bottom_report import _top_signal_flags

        below = (75, 3.9999, 349.99, 100, 2.9999, False)
        self.assertFalse(any(matched for _, matched in _top_signal_flags(*below)))
        for index, signal, value in (
            (0, 0, 76),
            (1, 1, 4),
            (2, 2, 350),
            (4, 3, 3),
            (5, 4, True),
        ):
            with self.subTest(index=index):
                args = (*below[:index], value, *below[index + 1:])
                flags = _top_signal_flags(*args)
                self.assertEqual([matched for _, matched in flags], [i == signal for i in range(5)])

    def test_pi_cycle_top_scores_only_on_the_closed_day_of_the_upward_cross(self):
        for row in self.daily:
            row[4] = "128"
        self.fear.update(value="76", value_classification="Extreme Greed")
        self.ticker["lastPrice"] = "245000"
        self.chain["CapMVRVCur"] = "3.0"
        # With the other closes at 128, an isolated close of 38978 gives both lines at 478.
        for previous, latest, crossed in (
            (128, 128, False),
            (128, 38978, False),
            (128, 38979, True),
            (38978, 129, True),
            (38979, 38979, False),
        ):
            with self.subTest(previous=previous, latest=latest):
                self.daily[-3][4] = str(previous)
                self.daily[-2][4] = str(latest)
                report = self.build_report()
                signal = "✅" if crossed else "❌"
                self.assertIn(f"{signal} Pi Cycle Top 上穿", report)
                if previous == 38979 and latest == 38979:
                    self.assertIn("快线已高于慢线", report)
                    self.assertIn("顶部评分 4/5", report)
                    self.assertTrue(report.endswith("操作提醒 全部卖出"))

    def test_shows_only_top_when_only_top_scores(self):
        for row in self.daily:
            row[4] = "128"
        self.daily[-2][4] = "38979"
        self.fear.update(value="76", value_classification="Extreme Greed")
        self.ticker["lastPrice"] = "245000"
        self.chain["CapMVRVCur"] = "3.0"

        report = self.build_report()
        self.assertIn("BTC 顶部指标日报 2026-11-30", report)
        self.assertIn("顶部评分 5/5", report)
        self.assertNotIn("底部", report)
        self.assertNotIn("Pi Cycle Bottom", report)
        self.assertNotIn("全部卖出", report)
        self.assertEqual([key for _, key, _ in self.http_calls], ["asset-metrics", "fng", "1d", "1w", "24hr"])

    def test_bottom_five_report_includes_buy_reminder_on_first_day(self):
        for index, row in enumerate(self.daily[:-1]):
            row[4] = "100000" if index < 321 else "20000"
        self.chain["CapMVRVCur"] = "0.99"

        first_report = self.build_report()
        self.assertIn("底部评分 5/5", first_report)
        self.assertTrue(first_report.endswith("操作提醒 买入 1000 U"))

        next_report = self.build_report(bottom_five_yesterday=True)
        self.assertIn("底部评分 5/5", next_report)
        self.assertNotIn("买入 1000 U", next_report)

        self.chain["CapMVRVCur"] = "1.01"
        four_report = self.build_report()
        self.assertIn("底部评分 4/5", four_report)
        self.assertNotIn("操作提醒", four_report)

    def test_shows_only_higher_scoring_side_when_both_score(self):
        self.fear.update(value="76", value_classification="Extreme Greed")
        for spot, mvrv, expected, hidden in (
            ("59348", "1.8", "底部", "顶部"),
            ("245000", "1.7", "顶部", "底部"),
        ):
            with self.subTest(spot=spot, mvrv=mvrv):
                self.ticker["lastPrice"] = spot
                self.chain["CapMVRVCur"] = mvrv
                report = self.build_report()
                self.assertIn(f"BTC {expected}指标日报", report)
                self.assertIn(f"{expected}评分 2/5", report)
                self.assertNotIn(hidden, report)

    def test_tied_nonzero_scores_use_the_unrounded_mvrv_boundary(self):
        self.fear.update(value="76", value_classification="Extreme Greed")
        self.ticker["lastPrice"] = "80000"
        for mvrv, expected, hidden in (
            ("1.7999", "底部", "顶部"),
            ("1.8", "顶部", "底部"),
            ("1.8001", "顶部", "底部"),
        ):
            with self.subTest(mvrv=mvrv):
                self.chain["CapMVRVCur"] = mvrv
                report = self.build_report()
                self.assertIn(f"BTC {expected}指标日报", report)
                self.assertIn(f"{expected}评分 1/5", report)
                self.assertNotIn(hidden, report)

    def test_neutral_report_contains_snapshot_and_one_summary_line(self):
        for row in self.daily:
            row[4] = "100000"
        self.fear.update(value="50", value_classification="Neutral")
        self.ticker["lastPrice"] = "80000"
        self.chain["CapMVRVCur"] = "1.8"

        report = self.build_report()
        for value in (
            "BTC 指标日报 2026-11-30", "80,000.00", "50 (Neutral)", "AHR999",
            "200WMA", "Realized Price", "当前处于中性区间（底部 0/5｜顶部 0/5），暂未触发顶底信号",
        ):
            with self.subTest(value=value):
                self.assertIn(value, report)
        self.assertNotIn("Pi Cycle", report)
        self.assertNotIn("✅", report)
        self.assertNotIn("❌", report)

    def test_waits_for_previous_utc_day_and_latest_closed_week(self):
        from btc_bottom_report import BottomDataUnavailable

        daily_close = self.daily.pop(-2)
        with self.assertRaises(BottomDataUnavailable):
            self.build_report()
        self.daily.insert(-1, daily_close)

        self.weekly.pop(-2)
        with self.assertRaises(BottomDataUnavailable):
            self.build_report()


class BottomReportScheduleTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(self.directory.cleanup)
        self.state_file = Path(self.directory.name) / "market_phase_states.json"
        for key, value in (
            ("MARKET_PHASE_STATE_FILE", self.state_file),
            ("market_phase_states", {}),
            ("_btc_bottom_report_attempt", None),
            ("_report_delivery_pending_write", False),
            ("WECHAT_WEBHOOK", "https://example.invalid/webhook"),
        ):
            patcher = patch.object(td, key, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_check(self, hour, minute, day=REPORT_DATE):
        now = datetime.datetime.combine(day, datetime.time(hour, minute), BEIJING)
        return td._run_due_btc_bottom_report(now)

    def test_bottom_five_reminder_survives_restart_and_resets_after_four(self):
        five = BtcBottomReport("底部评分 5/5", bottom_score=5, top_score=0)
        four = BtcBottomReport("底部评分 4/5", bottom_score=4, top_score=0)
        buy_report = "底部评分 5/5\n操作提醒 买入 1000 U"
        response = Mock(json=Mock(return_value={"errcode": 0}))
        with (
            patch.object(td, "prepare_btc_bottom_report", side_effect=[five, five, four, five]),
            patch.object(td.requests, "post", return_value=response) as post,
        ):
            self.assertTrue(self.run_check(10, 15))
            td.market_phase_states = td.load_market_phase_states()
            td._btc_bottom_report_attempt = None
            with patch.object(td, "save_market_phase_states", return_value=True):
                for offset in (1, 2, 3):
                    self.assertTrue(self.run_check(10, 15, REPORT_DATE + datetime.timedelta(days=offset)))
            messages = [call.kwargs["json"]["text"]["content"] for call in post.call_args_list]
            self.assertEqual(messages, [buy_report, "底部评分 5/5", "底部评分 4/5", buy_report])

    def test_bottom_five_reminder_does_not_repeat_after_a_missed_report_and_restart(self):
        from btc_bottom_report import BottomDataUnavailable

        five = BtcBottomReport("底部评分 5/5", bottom_score=5, top_score=0)
        missed = REPORT_DATE + datetime.timedelta(days=1)
        resumed = REPORT_DATE + datetime.timedelta(days=2)
        response = Mock(json=Mock(return_value={"errcode": 0}))
        with (
            patch.object(td, "prepare_btc_bottom_report", side_effect=[
                five, BottomDataUnavailable("链上日结未完成"), five,
            ]),
            patch.object(td.requests, "post", return_value=response) as post,
        ):
            self.assertTrue(self.run_check(10, 15))
            self.assertFalse(self.run_check(23, 55, missed))
            td.market_phase_states = td.load_market_phase_states()
            td._btc_bottom_report_attempt = None
            with patch.object(td, "save_market_phase_states", return_value=True):
                self.assertTrue(self.run_check(10, 15, resumed))
            messages = [call.kwargs["json"]["text"]["content"] for call in post.call_args_list]
            self.assertEqual(messages, ["底部评分 5/5\n操作提醒 买入 1000 U", "底部评分 5/5"])

    def test_checks_from_1015_retries_in_ten_minute_slots_and_survives_restart(self):
        from btc_bottom_report import BottomDataUnavailable

        report = "BTC 底部指标日报\n底部评分 3/5"
        with (
            patch.object(td, "prepare_btc_bottom_report", side_effect=[
                BottomDataUnavailable("链上数据待更新"), BtcBottomReport(report, bottom_score=3, top_score=0),
            ]) as build,
            patch.object(td.requests, "post", return_value=Mock(json=Mock(return_value={"errcode": 0}))) as post,
        ):
            self.assertFalse(self.run_check(10, 14))
            self.assertFalse(self.run_check(10, 15))
            self.assertFalse(self.run_check(10, 24))
            self.assertTrue(self.run_check(10, 25))
            self.assertFalse(self.run_check(12, 15))
            td.market_phase_states = td.load_market_phase_states()
            td._btc_bottom_report_attempt = None
            self.assertFalse(self.run_check(17, 35))
            self.assertEqual(build.call_count, 2)
            post.assert_called_once()
            self.assertEqual(post.call_args.kwargs["json"]["text"]["content"], report)

    def test_next_beijing_day_can_send_a_new_report(self):
        response = Mock(json=Mock(return_value={"errcode": 0}))
        with (
            patch.object(td, "prepare_btc_bottom_report", side_effect=[
                BtcBottomReport("第一天日报", bottom_score=0, top_score=0),
                BtcBottomReport("第二天日报", bottom_score=0, top_score=4),
            ]) as build,
            patch.object(td.requests, "post", return_value=response) as post,
        ):
            self.assertTrue(self.run_check(10, 15))
            next_day = REPORT_DATE + datetime.timedelta(days=1)
            self.assertFalse(self.run_check(10, 14, next_day))
            self.assertTrue(self.run_check(10, 15, next_day))
            self.assertEqual([call.args[0] for call in build.call_args_list], [REPORT_DATE, next_day])
            self.assertEqual(post.call_count, 2)
            self.assertEqual(post.call_args.kwargs["json"]["text"]["content"], "第二天日报\n操作提醒 全部卖出")

    def test_bot_startup_checks_a_due_bottom_report(self):
        now = datetime.datetime.combine(REPORT_DATE, datetime.time(10, 15), BEIJING)
        response = Mock(json=Mock(return_value={"errcode": 0}))
        with (
            patch.object(td, "_report_now", return_value=now),
            patch.object(td, "run_once"),
            patch.object(td, "prepare_btc_bottom_report", return_value=BtcBottomReport(
                "BTC 底部指标日报", bottom_score=3, top_score=0,
            )),
            patch.object(td.requests, "post", return_value=response) as post,
            patch.object(td.schedule, "every"),
            patch.object(td.schedule, "run_pending", side_effect=KeyboardInterrupt),
        ):
            td.main()
            messages = [call.kwargs["json"]["text"]["content"] for call in post.call_args_list]
            self.assertEqual(messages, ["趋势判断机器人已启动", "BTC 底部指标日报"])

    def test_scheduler_keeps_both_jobs_and_main_loop_running_if_a_job_raises(self):
        now = datetime.datetime.combine(REPORT_DATE, datetime.time(10, 15), BEIJING)
        with (
            patch.object(td, "_report_now", return_value=now),
            patch.object(td, "run_once"),
            patch.object(td, "send_wechat_notification"),
            patch.object(td, "_run_due_report", side_effect=[RuntimeError("趋势报告异常"), False]) as trend,
            patch.object(td, "_run_due_btc_bottom_report", side_effect=[False, RuntimeError("BTC 日报异常")]) as bottom,
            patch.object(td.schedule, "every") as every,
            patch.object(td.time, "sleep"),
            self.assertLogs(td.logger, level="ERROR") as logs,
        ):
            def run_pending():
                if pending.call_count > 1:
                    raise KeyboardInterrupt
                every.return_value.minutes.do.call_args_list[0].args[0]()

            with patch.object(td.schedule, "run_pending", side_effect=run_pending) as pending:
                self.assertEqual(td.main(), 0)
        self.assertEqual(trend.call_count, 2)
        self.assertEqual(bottom.call_count, 2)
        self.assertIn("趋势报告异常", "\n".join(logs.output))
        self.assertIn("BTC 日报异常", "\n".join(logs.output))

    def test_corrupted_delivery_ledger_stays_locked_without_stopping_monitor(self):
        now = datetime.datetime.combine(REPORT_DATE, datetime.time(16, 5), BEIJING)
        td.market_phase_states[td._REPORT_DELIVERIES_KEY] = "corrupted"
        with (
            patch.object(td, "_report_now", return_value=now),
            patch.object(td, "run_once"),
            patch.object(td, "send_wechat_notification"),
            patch.object(td, "send_second_report") as trend,
            patch.object(td, "prepare_btc_bottom_report") as bottom,
            patch.object(td.schedule, "every"),
            patch.object(td.schedule, "run_pending", side_effect=KeyboardInterrupt) as pending,
            self.assertLogs(td.logger, level="ERROR") as logs,
        ):
            self.assertEqual(td.main(), 0)
        pending.assert_called_once()
        trend.assert_not_called()
        bottom.assert_not_called()
        self.assertIn(td._REPORT_DELIVERIES_KEY, "\n".join(logs.output))

    def test_retries_confirmed_wechat_rejection_in_next_slot(self):
        rejected = Mock(json=Mock(return_value={"errcode": 93000}))
        delivered = Mock(json=Mock(return_value={"errcode": 0}))
        with (
            patch.object(td, "prepare_btc_bottom_report", return_value=BtcBottomReport("日报", 0, 0)),
            patch.object(td, "save_market_phase_states", return_value=True),
            patch.object(td.requests, "post", side_effect=[rejected, delivered]) as post,
        ):
            self.assertFalse(self.run_check(10, 15))
            self.assertFalse(self.run_check(10, 16))
            self.assertTrue(self.run_check(10, 25))
            self.assertEqual(post.call_count, 2)

    def test_keeps_deduplication_after_ambiguous_webhook_result(self):
        with (
            patch.object(td, "prepare_btc_bottom_report", return_value=BtcBottomReport("日报", 5, 0)),
            patch.object(td.requests, "post", side_effect=requests.ReadTimeout) as post,
        ):
            self.assertFalse(self.run_check(10, 15))
            td.market_phase_states = td.load_market_phase_states()
            self.assertEqual(td.market_phase_states[td._REPORT_DELIVERIES_KEY]["btc_bottom_five"], REPORT_DATE.isoformat())
            td._btc_bottom_report_attempt = None
            self.assertFalse(self.run_check(10, 25))
            post.assert_called_once()

    def test_retries_definite_pre_send_failures_but_keeps_ambiguous_failures(self):
        from requests import exceptions

        rejected_before_send = (
            exceptions.InvalidURL("invalid URL"),
            exceptions.MissingSchema("missing scheme"),
            exceptions.ProxyError("proxy connect failed"),
            exceptions.ConnectionError(MaxRetryError(None, "/", NewConnectionError(None, "DNS or TCP failure"))),
            exceptions.SSLError(MaxRetryError(None, "/", SSLError(SSLCertVerificationError(1, "bad cert")))),
        )
        for failure in rejected_before_send:
            with self.subTest(failure=type(failure).__name__), patch.object(td.requests, "post", side_effect=failure):
                self.assertIs(td._post_wechat_notification("日报"), False)

        uncertain = (
            exceptions.ConnectionError(ProtocolError("response connection dropped")),
            exceptions.ReadTimeout("read timeout"),
            exceptions.SSLError("TLS read interrupted"),
            exceptions.HTTPError(response=Mock(status_code=503)),
        )
        for failure in uncertain:
            with self.subTest(failure=type(failure).__name__), patch.object(td.requests, "post", side_effect=failure):
                self.assertIsNone(td._post_wechat_notification("日报"))

    def test_plain_json_decode_value_error_keeps_delivery_record(self):
        response = Mock(json=Mock(side_effect=ValueError("non-JSON response")))
        with (
            patch.object(td, "prepare_btc_bottom_report", return_value=BtcBottomReport("日报", 0, 0)),
            patch.object(td.requests, "post", return_value=response) as post,
        ):
            self.assertFalse(self.run_check(10, 15))
            td.market_phase_states = td.load_market_phase_states()
            td._btc_bottom_report_attempt = None
            self.assertFalse(self.run_check(10, 25))
            post.assert_called_once()

    def test_failed_rollback_restores_previous_date_and_rewrites_on_next_check(self):
        previous_day = (REPORT_DATE - datetime.timedelta(days=1)).isoformat()
        previous_deliveries = {"btc_bottom": previous_day, "btc_bottom_five": previous_day, "16": previous_day}
        td.market_phase_states[td._REPORT_DELIVERIES_KEY] = previous_deliveries.copy()
        actual_save = td.save_market_phase_states
        self.assertTrue(actual_save(td.market_phase_states))
        rejected = Mock(json=Mock(return_value={"errcode": 93000}))
        writes = 0

        def save(states):
            nonlocal writes
            writes += 1
            return False if writes == 2 else actual_save(states)

        with (
            patch.object(td, "prepare_btc_bottom_report", return_value=BtcBottomReport("日报", 5, 0)),
            patch.object(td.requests, "post", return_value=rejected) as post,
            patch.object(td, "save_market_phase_states", side_effect=save),
        ):
            self.assertFalse(self.run_check(10, 15))
            self.assertEqual(td.market_phase_states[td._REPORT_DELIVERIES_KEY], previous_deliveries)
            self.assertEqual(td.load_market_phase_states()[td._REPORT_DELIVERIES_KEY], {
                "btc_bottom": REPORT_DATE.isoformat(), "btc_bottom_five": REPORT_DATE.isoformat(), "16": previous_day,
            })
            now = datetime.datetime.combine(REPORT_DATE, datetime.time(10, 16), BEIJING)
            self.assertFalse(td._run_due_report(now, {}, 10))
            self.assertEqual(td.load_market_phase_states()[td._REPORT_DELIVERIES_KEY], previous_deliveries)
            post.assert_called_once()

    def test_does_not_send_before_deduplication_is_saved(self):
        with (
            patch.object(td, "prepare_btc_bottom_report", return_value=BtcBottomReport("日报", 5, 0)),
            patch.object(td, "save_market_phase_states", return_value=False),
            patch.object(td.requests, "post") as post,
        ):
            self.assertFalse(self.run_check(10, 15))
            post.assert_not_called()
            self.assertEqual(td.market_phase_states[td._REPORT_DELIVERIES_KEY], {})


if __name__ == "__main__":
    unittest.main()
