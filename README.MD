# Trend Detection Bot v1.2

基于 Python 和 CCXT 的多币种趋势与市场阶段检测机器人。

该项目旨在通过量化指标自动识别加密货币市场的趋势方向（上升/下跌/盘整）以及关键的市场阶段（如冲顶、筑底、破位等），并通过企业微信实时推送告警。

## 核心功能

### 1. 趋势监控
系统默认监控 **BTC, ETH, SOL, BNB**（可配置）的趋势状态：
- **判断逻辑**：基于 100-EMA、MACD、ADX 及 DMI 指标的组合判定。
- **快慢周期结合**：引入 4H 周期作为"快周期"进行二次确认，有效过滤假信号。主周期和快周期均有未收盘 K 线保护，避免未完成数据污染信号。
- **状态分类**：
  - 🟢 **上升 (Uptrend)**：价格强力站上均线，动能向上。
  - 🔴 **下跌 (Downtrend)**：价格跌破均线，动能向下。
  - ⚪ **盘整 (Sideways)**：趋势不明确或动能不足。

### 2. 市场阶段识别 (Advanced)
除基础趋势外，系统内置了对特定市场微结构的识别算法：
- **顶部信号**：冲顶 (Blow-off Top)、圆弧顶 (Exhaustion)、破位 (Breakdown)。
- **底部信号**：恐慌抛售 (Panic Sell)、探底 (Capitulation)、底部反转 (Bottom Reversal)。
- **识别因子**：结合 RSI 超买超卖、K 线影线长度、波动率及乖离率等多维因子。
- **告警策略**：同类信号消失后可再次触发，并受默认 6 小时冷却限制。定时报告内首次出现的阶段信号随报告一并送达，不再单独重复推送。

### 3. 智能告警
- **定时报告**：每日 08:01、16:01、00:01（Asia/Shanghai）开始检查并发送全市场趋势报告。最新已收盘的主周期和快周期 K 线齐备后发送。数据缺失、分析失败或 Webhook 发送失败时，在宽限窗口内重试。成功送达的时段会写入市场阶段状态文件，供重启时去重。
- **BTC 顶部与底部指标日报** 默认北京时间每日 10:15 开始检查，每 10 分钟重试至当日结束，时段在 `config.py` 设置。Binance 已收盘的日线和周线、Alternative.me 当天恐慌指数、Coin Metrics 对应 UTC 日的链上日结齐备后，当天通过企业微信推送一条日报。明确未发送时重试，回执不明时保留当天发送记录，避免重复投递。
  - **展示规则** 每天保留基础行情快照，有信号时只展开分数更高的一侧。两侧同分且非零时，MVRV < 1.8 展示底部，MVRV ≥ 1.8 展示顶部。两侧均为 0/5 时，照常发送快照和一行中性说明。
  - **底部评分** 极度恐慌、AHR999 < 0.45、现价 ≤ 200WMA、链上 MVRV ≤ 1、Pi Cycle Bottom 快线不高于慢线各计 1 分。
  - **顶部评分** 恐慌贪婪指数 ≥ 76、AHR999 ≥ 4、现价 ≥ 3.5 × 200WMA、链上 MVRV ≥ 3.0、Pi Cycle Top 的 111 日 SMA 上穿 2 × 350 日 SMA，各计 1 分。Pi Cycle Top 仅在最新已收盘日线发生上穿时计分。
  - **操作提醒** 每段连续底部 5/5 的首条日报附上「买入 1000 U」。连续性按相邻的送达记录判断，漏发期间延续上一条日报的状态。顶部恰好 4/5 的日报附上「全部卖出」。提醒随日报通过企业微信发送。
- **实时告警**：当检测到趋势发生实质性反转（需满足确认次数）时，立即触发 Webhook 告警。
- **趋势状态持久化**：趋势状态自动保存到 `trend_states.json`，重启后不丢失基线。
- **通知渠道**：默认支持企业微信 (WeChat Work)。

### 4. 回测系统
内置 `backtest.py` 回测脚本，可对过去 365 天的历史数据进行验证：
- 评估趋势信号的准确率（是否捕捉到 >2% 的波幅）。
- 评估市场阶段信号的有效性（是否在窗口期内达到 >10% 的涨跌幅）。
- 回测已消除前视偏差（每个检测点只使用历史数据）。

---

## 安装与使用

### 环境要求
- Python 3.9+

### 安装步骤
1. 克隆项目或下载源码。
2. 创建虚拟环境并安装依赖：
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   ```
   > **注意**：技术指标（EMA/RSI/MACD/ADX/BBands）已使用纯 pandas + numpy 实现，
   > 无需额外安装 `pandas-ta`，兼容 Python 3.9 及以上版本。

### 配置

复制 `.env` 文件并填入你的 Webhook 地址：

```bash
cp .env.example .env
# 编辑 .env，设置 TREND_BOT_WEBHOOK
```

`.env` 文件内容：
```
TREND_BOT_WEBHOOK=https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=你的key
```

> ⚠️ `.env` 文件已在 `.gitignore` 中排除，不会被提交到版本控制。

### 运行机器人
```bash
python trend_detector.py
```
程序启动后会立即执行一次分析，随后进入后台循环，按计划任务和监控间隔运行。

### 运行回测
```bash
python backtest.py
```
脚本将输出每个币种的趋势判断准确率及关键行情节点的统计数据。

---

## 配置说明 (`config.py`)

| 参数 | 说明 | 默认值 |
|------|------|--------|
| `EXCHANGE` | 交易所 (CCXT ID) | `binance` |
| `SYMBOLS` | 监控币种列表 | `['BTC/USDT', ...]` |
| `TIMEFRAME` | 主分析周期 | `1d` |
| `FAST_TIMEFRAME` | 快周期（二次确认） | `4h` |
| `MONITOR_INTERVAL` | 实时轮询间隔 (分钟) | `15` |
| `ENABLE_MARKET_PHASE_DETECTION` | 是否开启阶段检测 | `True` |

### 环境变量

| 变量 | 说明 | 必填 |
|------|------|------|
| `TREND_BOT_WEBHOOK` | 企业微信 Webhook 地址 | ✅ |

通过 `.env` 文件或系统环境变量设置。

---

## 策略逻辑详解

### 1. 进场条件 (Entry)
- **多头 (Long)**：
  - Price > EMA (100)
  - MACD Hist > 0
  - ADX 高于动态阈值：波动率 <2% 时为 20，<4% 时为 25，否则为 30
  - +DI > -DI
- **空头 (Short)**：
  - Price < EMA (100)
  - MACD Hist < 0
  - ADX 高于动态阈值：波动率 <2% 时为 20，<4% 时为 25，否则为 30
  - +DI < -DI

### 2. 出场/降级 (Exit)
- 主周期价格反向穿越 100-EMA、ADX 低于 20，或 MACD 柱反向且 DI 交叉时，趋势降级为“盘整”。
- 4H 快周期出现 MACD 柱反向且 DI 交叉时，会提前降级为“盘整”。

### 3. 特殊阶段
- **冲顶 (Blow-off)**：RSI > 80 + 长上影线 + MACD 柱走弱。
- **破位 (Breakdown)**：跌破 20EMA 且均线拐头 + (ADX 衰减 或 MACD 翻负)。
- **反弹修复**：日线反弹条件成立且周线收盘低于 MA50、MA50 较上周下降时，报告和独立告警都会说明周线仍偏空。周线数据不足时会标注。

---

## 目录结构

```
trend-bot_v1.2/
├── trend_detector.py     # 主程序，核心循环与状态管理
├── btc_bottom_report.py  # BTC 顶部与底部指标日报取数与计算
├── config.py             # 配置文件（从 .env 加载敏感信息）
├── indicators.py         # 技术指标计算库
├── signals.py            # 市场微结构信号检测
├── backtest.py           # 历史数据回测工具
├── .env                  # 环境变量（Webhook 等，不入版本控制）
├── .gitignore            # 排除 .env、日志、缓存
├── trend_states.json     # 趋势状态持久化
├── market_phase_states.json  # 市场阶段状态持久化
├── requirements.txt      # Python 依赖
├── start.sh / stop.sh / restart.sh / status.sh  # 运维脚本
└── README.MD             # 本文档
```
