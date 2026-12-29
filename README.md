# 刻舟求剑 V2.1 · 币安 BTCUSDT 现货

打开「总览」即可查看六个周期的独立扫描结果。点击卡片进入「周期分析」，按价格走势比较最近已收盘的 K 线与全部可用历史。每个周期有一个固定回看窗口。样本按本周期内的相似度排序，默认展示第一名。

| 周期 | 回看根数 | 覆盖时长 | 观察历史后续 |
|---|---:|---|---:|
| 月 K | 12 | 1 年 | 5 根 |
| 周 K | 24 | 24 周 | 10 根 |
| 日 K | 90 | 90 天 | 39 根 |
| 4H | 180 | 30 天 | 72 根 |
| 1H | 336 | 14 天 | 72 根 |
| 15m | 288 | 3 天 | 72 根 |

## 使用

- 网页显示、日期输入及筛选统一使用北京时间。保留币安原始 K 线分界，日、周、月线分别在每天、周一、每月 1 日的 08:00 开盘。接口和行情 CSV 保留原始毫秒时间戳。
- 查询、历史对照及后续默认使用蜡烛图。金色蜡烛展示历史片段及当时真实发生的后续。可切换双图、映射方式或历史折线。图形切换不改变匹配算法。
- 「周期分析」支持价格走势、蜡烛形态、量价关系、时间弹性、综合匹配和实验性向量检索。选择模式后点击「开始匹配」。框选时以选区右端作为截止开盘时间，按该周期固定根数回看。时间弹性可对齐不同长度的历史片段。
- 点击候选切换历史路径，选择「回到最新」可恢复跟随。切换周期时，当前页面会分别保留各周期的设置和选择。总览的周期共振仅提示历史时段重合。
- 「历史验证」可逐根揭晓当时的实际后续。滚动验证保留最后 20% 时间段，默认最多使用最近 25 万根，和日常匹配的全历史范围不同。
- 「数据中心」显示各周期覆盖率、内部缺口、未覆盖总数及采集和备份状态。可下载六个分析周期的 CSV。1m 底库仅用于聚合、回补和校验。收藏保存在本机浏览器，可导出 JSON。
- 候选及其完整后续必须早于查询起点，跨缺口的片段不参与匹配。每次最多保留 20 个互不重叠的样本。月线和周线可用样本较少，页面会提示样本不足。相似分和样本上涨比例均不能当作未来概率。本项目不执行交易。

## 本地运行

Linux，建议 Python 3.12 和 Node.js 22.6+。在项目根目录执行下列命令。首次启动使用独立空数据目录，确保不与旧版共用数据库。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
(cd web && npm ci && npm run build)
export BTC_DATA_DIR="$PWD/runtime/spot"
# 独立部署包已带行情快照。纯源码从币安回填。
if [ -s snapshot.npz ]; then
  python snapshot.py
else
  python snapshot.py --init-only
  python ingest.py backfill --market spot
fi
python -m uvicorn server:app --host 127.0.0.1 --port 18742 --workers 1
```

打开 <http://127.0.0.1:18742/>。公开源码不附带 V2 行情文件。首次回填需要网络和时间，若报告缺口请核对数据中心与日志。持续更新需在另一终端使用相同的环境和目录运行 `python ingest.py daemon`。已有已校验的分钟快照时可用 `python snapshot.py --minutes /path/to/BTCUSDT-spot-1m.npz` 导入。详情见 [V2.1 运维与验收](docs/v2.1.md)、[采集与备份](DATA.md) 和[历史快照核验记录](docs/coverage.md)。

## 上线与测试

[V2 部署和回滚](DEPLOY.md) 使用 `bash scripts/deploy.sh`，会在 V1 旁边独立运行。保留旧站、反代配置备份和线上历史数据库。旧版 `install.sh` 只用于首次安装 V1。[旧版手册](docs/legacy-v1.md) 仅供维护旧安装时使用。

```sh
python -m pip install pytest httpx
python -m pytest -q
(cd web && node --experimental-strip-types --test tests/chartModel.test.mjs)
```

浏览器验收使用本机回环地址。准备包含足够六周期历史的测试实例，安装 Python Playwright 和 Chromium。先等待初次扫描完成，再运行 `BTC_BASE_URL=http://127.0.0.1:18742/ python scripts/browser_check.py`。全量覆盖 6 周期 × 6 模式 × 2 种屏幕，共 72 组。默认将截图保存到 `runtime/checks`。脚本会实际请求匹配，完成接口验收后请间隔一分钟再运行，避免触发服务限流。

## 来源与许可

行情取自[币安 BTCUSDT 现货公开归档](https://data.binance.vision/)、REST 和 WebSocket。无需 API 密钥。旧版离线示例及其初始库沿用币安公开现货与 U 本位合约数据。上市首笔所在分钟为 2017-08-17 04:00 UTC。自然月从每月 1 日开始，周线从周一开始。未上市时段没有补造价格。原生合格记录缺失时，只使用完整的低周期组补齐。公开数据的使用须遵守来源方条款。

项目代码采用 [MIT](LICENSE) 许可。图表使用 [TradingView Lightweight Charts™](https://www.tradingview.com/lightweight-charts/) 和 Apache ECharts。历史重演仅供研究。
