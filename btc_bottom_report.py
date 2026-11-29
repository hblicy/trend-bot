from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from math import exp, isfinite, log, log10
from statistics import fmean

import requests


_BINANCE = "https://data-api.binance.vision/api/v3"
_FEAR_GREED = "https://api.alternative.me/fng/"
_COIN_METRICS = "https://community-api.coinmetrics.io/v4/timeseries/asset-metrics"
_DAY_MS = 86_400_000


class BottomDataUnavailable(ValueError):
    """A required source is stale or has incomplete data for the report."""


@dataclass(frozen=True)
class BtcBottomReport:
    text: str
    bottom_score: int
    top_score: int

    def notification_text(self, *, bottom_five_yesterday=False):
        if self.bottom_score == 5 and not bottom_five_yesterday:
            return f"{self.text}\n操作提醒 买入 1000 U"
        if self.top_score == 4:
            return f"{self.text}\n操作提醒 全部卖出"
        return self.text


def _get_json(session, url, params):
    response = session.get(url, params=params, timeout=8)
    response.raise_for_status()
    try:
        return response.json()
    except ValueError as exc:
        raise BottomDataUnavailable(f"{url} 未返回有效 JSON") from exc


def _single_record(payload, source):
    records = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(records, list) or len(records) != 1 or not isinstance(records[0], dict):
        raise BottomDataUnavailable(f"{source} 未返回目标日期的数据")
    return records[0]


def _number(raw, field, *, positive=False):
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise BottomDataUnavailable(f"{field} 缺失或无效") from exc
    if not isfinite(value) or (positive and value <= 0):
        raise BottomDataUnavailable(f"{field} 无效")
    return value


def _closed_prices(session, interval, period_ms, latest_open_ms, cutoff_ms, *, limit, minimum):
    rows = _get_json(session, f"{_BINANCE}/klines", {
        "symbol": "BTCUSDT", "interval": interval, "limit": limit, "endTime": cutoff_ms - 1,
    })
    if not isinstance(rows, list):
        raise BottomDataUnavailable(f"Binance {interval} K 线响应无效")
    closed = []
    for row in rows:
        if not isinstance(row, list) or len(row) < 7 or type(row[0]) is not int or type(row[6]) is not int:
            raise BottomDataUnavailable(f"Binance {interval} K 线格式无效")
        if row[6] < cutoff_ms:
            if row[6] != row[0] + period_ms - 1:
                raise BottomDataUnavailable(f"Binance {interval} K 线周期无效")
            closed.append(row)

    if len(closed) < minimum or closed[-1][0] != latest_open_ms:
        raise BottomDataUnavailable(f"Binance {interval} K 线未更新到预期收盘")

    for previous, current in zip(closed, closed[1:]):
        if current[0] - previous[0] != period_ms:
            raise BottomDataUnavailable(f"Binance {interval} K 线历史不连续")
    return [_number(row[4], f"Binance {interval} 收盘价", positive=True) for row in closed]


def build_btc_bottom_report(report_date, *, bottom_five_yesterday=False):
    """Build the BTC indicator report for a Beijing date."""
    report = prepare_btc_bottom_report(report_date)
    return report.notification_text(bottom_five_yesterday=bottom_five_yesterday)


def prepare_btc_bottom_report(report_date):
    with requests.Session() as session:
        return _build_btc_bottom_report(session, report_date)


def _bottom_signal_flags(fear_label, ahr999, spot, weekly_ma, mvrv, pi_fast, pi_slow):
    return (
        ("极度恐慌", fear_label == "Extreme Fear"),
        ("AHR999 低于 0.45", ahr999 < 0.45),
        ("现价不高于 200WMA", spot <= weekly_ma),
        ("链上日收价不高于 Realized Price", mvrv <= 1),
        ("Pi Cycle 快线不高于慢线", pi_fast <= pi_slow),
    )


def _top_signal_flags(fear_value, ahr999, spot, weekly_ma, mvrv, pi_top_crossed):
    return (
        ("恐慌贪婪指数 ≥ 76", fear_value >= 76),
        ("AHR999 ≥ 4", ahr999 >= 4),
        ("现价 ≥ 3.5 × 200WMA", spot >= 3.5 * weekly_ma),
        ("链上 MVRV ≥ 3.0", mvrv >= 3.0),
        ("Pi Cycle Top 上穿", pi_top_crossed),
    )


def _build_btc_bottom_report(session, report_date):
    market_date = report_date - timedelta(days=1)
    cutoff = datetime.combine(report_date, time(), tzinfo=timezone.utc)
    cutoff_ms = int(cutoff.timestamp()) * 1000
    market_day = market_date.isoformat()
    chain = _single_record(_get_json(session, _COIN_METRICS, {
        "assets": "btc",
        "metrics": "CapMVRVCur,CapMrktCurUSD,SplyCur,AssetEODCompletionTime",
        "frequency": "1d",
        "start_time": market_day,
        "end_time": market_day,
    }), "Coin Metrics")
    if str(chain.get("time", ""))[:10] != market_day:
        raise BottomDataUnavailable(f"Coin Metrics 链上日期尚未更新到 {market_day}")
    completion = _number(chain.get("AssetEODCompletionTime"), "Coin Metrics 日结时间", positive=True)
    if completion < cutoff.timestamp():
        raise BottomDataUnavailable(f"Coin Metrics {market_day} 日结尚未完成")
    mvrv = _number(chain.get("CapMVRVCur"), "Coin Metrics MVRV", positive=True)
    market_cap = _number(chain.get("CapMrktCurUSD"), "Coin Metrics 市值", positive=True)
    supply = _number(chain.get("SplyCur"), "Coin Metrics 流通量", positive=True)
    realized_price = market_cap / mvrv / supply

    fear = _single_record(_get_json(session, _FEAR_GREED, {"limit": 1}), "Alternative.me")
    fear_timestamp = _number(fear.get("timestamp"), "恐慌贪婪指数时间", positive=True)
    if not cutoff.timestamp() <= fear_timestamp < cutoff.timestamp() + 86_400:
        raise BottomDataUnavailable(f"恐慌贪婪指数尚未更新到 {report_date}")
    fear_value = _number(fear.get("value"), "恐慌贪婪指数")
    fear_label = fear.get("value_classification")
    if not 0 <= fear_value <= 100 or not fear_value.is_integer() or not isinstance(fear_label, str) or not fear_label.strip():
        raise BottomDataUnavailable("恐慌贪婪指数或分类无效")

    daily = _closed_prices(session, "1d", _DAY_MS, cutoff_ms - _DAY_MS, cutoff_ms, limit=1000, minimum=471)
    # Binance 周线在 UTC 周一开盘，取当前周之前最后一根已收盘周线。
    last_week_ms = cutoff_ms - (report_date.weekday() + 7) * _DAY_MS
    weekly = _closed_prices(session, "1w", 7 * _DAY_MS, last_week_ms, cutoff_ms, limit=201, minimum=200)

    coin_age = (market_date - datetime(2009, 1, 3).date()).days
    fitted_price = 10 ** (5.84 * log10(coin_age) - 17.01)
    dca_price = exp(fmean(map(log, daily[-200:])))
    ahr999 = (daily[-1] / dca_price) * (daily[-1] / fitted_price)
    pi_slow = 0.745 * fmean(daily[-471:])
    pi_fast = daily[0]
    weight = 2 / 151
    for close in daily[1:]:
        pi_fast += weight * (close - pi_fast)
    pi_top_fast = fmean(daily[-111:])
    pi_top_slow = 2 * fmean(daily[-350:])
    pi_top_crossed = (
        fmean(daily[-112:-1]) <= 2 * fmean(daily[-351:-1])
        and pi_top_fast > pi_top_slow
    )
    weekly_ma = fmean(weekly[-200:])

    ticker = _get_json(session, f"{_BINANCE}/ticker/24hr", {"symbol": "BTCUSDT"})
    if not isinstance(ticker, dict):
        raise BottomDataUnavailable("Binance BTC/USDT 行情响应无效")
    spot = _number(ticker.get("lastPrice"), "BTC/USDT 现价", positive=True)
    change = _number(ticker.get("priceChangePercent"), "BTC/USDT 24h 涨跌幅")
    weekly_deviation = spot / weekly_ma - 1
    bottom_flags = _bottom_signal_flags(fear_label, ahr999, spot, weekly_ma, mvrv, pi_fast, pi_slow)
    top_flags = _top_signal_flags(fear_value, ahr999, spot, weekly_ma, mvrv, pi_top_crossed)
    bottom_score = sum(matched for _, matched in bottom_flags)
    top_score = sum(matched for _, matched in top_flags)

    if bottom_score == top_score == 0:
        title = "BTC 指标日报"
        signal_lines = ["当前处于中性区间（底部 0/5｜顶部 0/5），暂未触发顶底信号"]
    else:
        if bottom_score > top_score or (bottom_score == top_score and mvrv < 1.8):
            side, flags, score = "底部", bottom_flags, bottom_score
            pi_gap = 1 - pi_slow / pi_fast
            pi_cycle = f"🔄 Pi Cycle Bottom 慢线 {pi_slow:,.2f} / 快线 {pi_fast:,.2f} / gap {pi_gap:.1%}"
        else:
            side, flags, score = "顶部", top_flags, top_score
            pi_cycle = (
                f"🔄 Pi Cycle Top 111 日 SMA {pi_top_fast:,.2f} / "
                f"2 × 350 日 SMA {pi_top_slow:,.2f}（比值 {pi_top_fast / pi_top_slow:.4f}）"
            )
            if pi_top_fast > pi_top_slow:
                pi_cycle += "，快线已高于慢线"

        title = f"BTC {side}指标日报"
        signal_lines = [
            pi_cycle,
            *(f"{'✅' if matched else '❌'} {label}" for label, matched in flags),
            f"{side}评分 {score}/5",
        ]

    text = "\n".join([
        f"📊 {title} {report_date}",
        f"日线与链上数据 {market_day} UTC",
        "",
        f"💰 现价 {spot:,.2f} USDT（24h {change:+.2f}%）",
        f"😱 恐慌贪婪 {fear_value:.0f} ({fear_label})｜Alternative.me",
        f"📈 AHR999（本地估算）{ahr999:.4f}",
        f"📉 200WMA {weekly_ma:,.2f} USDT（现价偏离 {weekly_deviation:+.2%}）",
        f"🏦 Realized Price ${realized_price:,.2f} / MVRV {mvrv:.2f} / 日收价偏离 {mvrv - 1:+.2%}",
        "",
        *signal_lines,
    ])
    return BtcBottomReport(text, bottom_score=bottom_score, top_score=top_score)
