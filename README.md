# 刻舟求剑 · 币安 BTCUSDT 现货

按 **月 K → 周 K → 日 K → 4h → 1h → 15m** 对照当前走势和历史片段。首页自动扫描 27 种长度，默认按价格路径展示一条最相似的完整历史。点击周期卡片换周期，点击下方的历史样本换路径。图中金线右侧展示过去真实发生的行情。相似分和样本上涨比例均不能当作未来概率。

## 使用

- 在「刻舟求剑」里调整起止时间、长度与后续根数。支持价格、蜡烛、量价、时间弹性、综合匹配和实验性向量检索。弹性模式先筛选再用动态时间规整细排。可查看各分量差异及样本不足提示。
- 「历史验证」可逐根揭晓当时的实际后续。滚动验证保留最后 20% 时间段，默认最多使用最近 25 万根，和日常匹配的全历史范围不同。
- 「数据中心」按六周期列出数据覆盖与缺口，可下载 CSV。分钟底库只参与聚合与校验。收藏保存在本机浏览器，可导出 JSON。
- 搜索仅用已收盘 K 线，跳过有间断的窗口。候选连同其后续都必须早于查询起点。对照结果不执行任何交易。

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

打开 <http://127.0.0.1:18742/>。公开源码不附带 V2 行情文件。首次回填需要网络和时间，若报告缺口请核对数据中心与日志。持续更新需在另一终端使用相同的环境和目录运行 `python ingest.py daemon`。分钟历史可用 `python ingest.py backfill --market spot` 补齐或用 `python snapshot.py --minutes /path/to/BTCUSDT-spot-1m.npz` 装载另行提供的已校验快照。详情见 [采集与备份](DATA.md) 和 [快照核验记录](docs/coverage.md)。

## 上线与测试

[V2 部署和回滚](DEPLOY.md) 使用 `bash scripts/deploy.sh`，会在 V1 旁边独立运行。保留旧站、反代配置备份和线上历史数据库。旧版 `install.sh` 只用于首次安装 V1。[旧版手册](docs/legacy-v1.md) 仅供维护旧安装时使用。

```sh
python -m pip install pytest httpx
python -m pytest -q
(cd web && node --experimental-strip-types --test tests/chartModel.test.mjs)
```

可选浏览器验收需要已启动的 V2 实例、已加载的本版完整六周期快照、Python Playwright 和 Chromium。先等待初次扫描完成，再运行 `BTC_BASE_URL=http://127.0.0.1:18742/ python scripts/browser_check.py`。默认将截图保存到 runtime/checks。此脚本执行真实的只读匹配请求。为避免同一 IP 每分钟 30 次请求的上限，完成接口验收后请间隔一分钟再运行浏览器验收。

## 来源与许可

行情取自[币安 BTCUSDT 现货公开归档](https://data.binance.vision/)、REST 和 WebSocket。无需 API 密钥。旧版离线示例及其初始库沿用币安公开现货与 U 本位合约数据。上市首笔所在分钟为 2017-08-17 04:00 UTC。自然月从每月 1 日开始，周线从周一开始。未上市时段没有补造价格。原生合格记录缺失时，只使用完整的低周期组补齐。公开数据的使用须遵守来源方条款。

项目代码采用 [MIT](LICENSE) 许可。图表使用 [TradingView Lightweight Charts™](https://www.tradingview.com/lightweight-charts/) 和 Apache ECharts。历史重演仅供研究。
