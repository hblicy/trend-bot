import datetime
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import requests

import trend_detector as td


BEIJING = ZoneInfo("Asia/Shanghai")
REPORT_DATE = datetime.date(2026, 11, 30)
MARKET_DATE = datetime.date(2026, 11, 29)
DAY_MS = 86_400_000
BOUNDARY_MS = int(datetime.datetime.combine(
    REPORT_DATE, datetime.time(), datetime.timezone.utc
).timestamp() * 1000)


def candles(period_ms, count):
    return [
        [opened, "70000", "70000", "70000", "70000", "1", opened + period_ms - 1]
        for opened in range(BOUNDARY_MS - count * period_ms, BOUNDARY_MS + 1, period_ms)
    ]


class BottomReportDataTests(unittest.TestCase):
    def setUp(self):
        self.chain = {
            "time": f"{MARKET_DATE}T00:00:00.000000000Z",
            "AssetEODCompletionTime": str(BOUNDARY_MS // 1000 + 3600),
            "CapMVRVCur": "1.12",
            "CapMrktCurUSD": "1120000000000",
            "SplyCur": "20000000",
        }
        self.fear = {
            "timestamp": str(BOUNDARY_MS // 1000),
            "value": "11",
            "value_classification": "Extreme Fear",
        }
        self.daily = candles(DAY_MS, 471)
        self.weekly = candles(7 * DAY_MS, 200)

    def build_report(self):
        from btc_bottom_report import build_btc_bottom_report

        partial_bar = self.daily[-1]
        partial_bar[4] = "900000"
        responses = {
            "asset-metrics": {"data": [self.chain]},
            "fng": {"data": [self.fear]},
            "1d": self.daily,
            "1w": self.weekly,
            "24hr": {"lastPrice": "59348", "priceChangePercent": "-0.69"},
        }

        def get(url, *, params, timeout):
            key = params["interval"] if url.endswith("/klines") else url.rstrip("/").rsplit("/", 1)[-1]
            return Mock(json=Mock(return_value=responses[key]))

        with patch("btc_bottom_report.requests.get", side_effect=get):
            return build_btc_bottom_report(REPORT_DATE)

    def test_formats_complete_report_with_closed_candles_and_consistent_chain_snapshot(self):
        report = self.build_report()
        for value in (
            "2026-11-30", "2026-11-29", "59,348.00", "-0.69%", "11 (Extreme Fear)",
            "AHR999", "Pi Cycle", "52,150.00", "70,000.00", "200WMA",
            "50,000.00", "MVRV 1.12", "+12.00%", "3/5",
        ):
            with self.subTest(value=value):
                self.assertIn(value, report)

    def test_waits_for_target_chain_date_and_completion_marker(self):
        from btc_bottom_report import BottomDataUnavailable

        for fields in (
            {"time": "2026-11-28T00:00:00Z"},
            {"AssetEODCompletionTime": None},
            {"AssetEODCompletionTime": str(BOUNDARY_MS // 1000 - 1)},
            {"CapMVRVCur": None},
        ):
            with self.subTest(fields=fields), patch.dict(self.chain, fields):
                with self.assertRaises(BottomDataUnavailable):
                    self.build_report()

    def test_waits_for_current_fear_index(self):
        from btc_bottom_report import BottomDataUnavailable

        self.fear["timestamp"] = str((BOUNDARY_MS - DAY_MS) // 1000)
        with self.assertRaises(BottomDataUnavailable):
            self.build_report()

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
            ("WECHAT_WEBHOOK", "https://example.invalid/webhook"),
        ):
            patcher = patch.object(td, key, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_check(self, hour, minute, day=REPORT_DATE):
        now = datetime.datetime.combine(day, datetime.time(hour, minute), BEIJING)
        return td._run_due_btc_bottom_report(now)

    def test_checks_from_1015_retries_in_ten_minute_slots_and_survives_restart(self):
        from btc_bottom_report import BottomDataUnavailable

        with (
            patch.object(td, "build_btc_bottom_report", side_effect=[
                BottomDataUnavailable("链上数据待更新"), "BTC 底部指标日报",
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
            self.assertEqual(post.call_args.kwargs["json"]["text"]["content"], "BTC 底部指标日报")

    def test_next_beijing_day_can_send_a_new_report(self):
        response = Mock(json=Mock(return_value={"errcode": 0}))
        with (
            patch.object(td, "build_btc_bottom_report", side_effect=["第一天日报", "第二天日报"]) as build,
            patch.object(td.requests, "post", return_value=response) as post,
        ):
            self.assertTrue(self.run_check(10, 15))
            next_day = REPORT_DATE + datetime.timedelta(days=1)
            self.assertFalse(self.run_check(10, 14, next_day))
            self.assertTrue(self.run_check(10, 15, next_day))
            self.assertEqual([call.args[0] for call in build.call_args_list], [REPORT_DATE, next_day])
            self.assertEqual(post.call_count, 2)

    def test_bot_startup_checks_a_due_bottom_report(self):
        now = datetime.datetime.combine(REPORT_DATE, datetime.time(10, 15), BEIJING)
        response = Mock(json=Mock(return_value={"errcode": 0}))
        with (
            patch.object(td, "_report_now", return_value=now),
            patch.object(td, "run_once"),
            patch.object(td, "build_btc_bottom_report", return_value="BTC 底部指标日报"),
            patch.object(td.requests, "post", return_value=response) as post,
            patch.object(td.schedule, "every"),
            patch.object(td.schedule, "run_pending", side_effect=KeyboardInterrupt),
        ):
            td.main()
            messages = [call.kwargs["json"]["text"]["content"] for call in post.call_args_list]
            self.assertEqual(messages, ["趋势判断机器人已启动", "BTC 底部指标日报"])

    def test_retries_confirmed_wechat_rejection_in_next_slot(self):
        rejected = Mock(json=Mock(return_value={"errcode": 93000}))
        delivered = Mock(json=Mock(return_value={"errcode": 0}))
        with (
            patch.object(td, "build_btc_bottom_report", return_value="日报"),
            patch.object(td.requests, "post", side_effect=[rejected, delivered]) as post,
        ):
            self.assertFalse(self.run_check(10, 15))
            self.assertFalse(self.run_check(10, 16))
            self.assertTrue(self.run_check(10, 25))
            self.assertEqual(post.call_count, 2)

    def test_keeps_deduplication_after_ambiguous_webhook_result(self):
        with (
            patch.object(td, "build_btc_bottom_report", return_value="日报"),
            patch.object(td.requests, "post", side_effect=requests.ReadTimeout) as post,
        ):
            self.assertFalse(self.run_check(10, 15))
            td.market_phase_states = td.load_market_phase_states()
            td._btc_bottom_report_attempt = None
            self.assertFalse(self.run_check(10, 25))
            post.assert_called_once()

    def test_does_not_send_before_deduplication_is_saved(self):
        with (
            patch.object(td, "build_btc_bottom_report", return_value="日报"),
            patch.object(td, "save_market_phase_states", return_value=False),
            patch.object(td.requests, "post") as post,
        ):
            self.assertFalse(self.run_check(10, 15))
            post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
