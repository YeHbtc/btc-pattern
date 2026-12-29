# 币安 BTCUSDT 现货数据

此采集器只处理币安 BTCUSDT 现货。历史范围从 2017-08-17 04:00 UTC 起，截止最近已收盘分钟。数据来自[公开归档](https://github.com/binance/binance-public-data)、[现货 REST 行情](https://developers.binance.com/docs/binance-spot-api-docs/rest-api/market-data-endpoints)和[现货 K 线流](https://developers.binance.com/docs/binance-spot-api-docs/web-socket-streams)。无需交易账户或 API Key。其他交易所、更早的 BTC 价格、合约均不在该范围。

## 在源码目录中运行

使用 Linux、Python 3.10+、支持文件锁和硬链接的本地磁盘。先按部署说明安装 requirements.txt 并激活虚拟环境。下列命令都使用同一个 BTC_DATA_DIR，默认值是源码目录下的 runtime/。服务化运行时，应使用部署说明中的绝对路径。

```sh
export BTC_DATA_DIR="$HOME/btc-pattern-data"
python snapshot.py --init-only
python ingest.py backfill --market spot
python ingest.py update --hours 24
python ingest.py daemon
```

- 公开源码不含 V2 行情快照。上述命令初始化独立目录，从币安现货公开接口获取历史。完成并核实六周期可用后，用 `python snapshot.py --export "$HOME/spot-six.npz"` 导出至尚不存在的文件。部署时指定 `export BTC_SNAPSHOT="$HOME/spot-six.npz"`。
- 已有独立部署包时，可用 `python snapshot.py` 直接导入随包的六周期快照，省去上述初始化。相同文件识别后跳过，升级时只写缺失时间桶。独立软件包不含旧版种子库。请勿将旧版目录作为本版数据目录。
- 回填按月保存进度。月文件未发布时按日请求，校验 ZIP 配套的 SHA-256。缺失分钟由 REST 分页补录。限定时段可使用 `python ingest.py backfill --start 2017-08-17 --end 2018-03-01`。日期为 UTC，包含开始日，不含结束日。
- `--archives-only` 跳过 REST，最多处理到昨天结束。若分钟数据有缺口，默认从原生 15m 及更大周期归档补齐确实存在且已收盘的对应大周期。加 `--no-native` 跳过这一步。上市首日、首周及首月可使用币安原生归档的日历周期起点，它们早于首次成交。高级别数据不会反向填充分钟线。
- 某月无法校验时跳过该批并记录，后续月份继续。未补齐分钟的月份不写完成标记，可重复执行。若最终仍有缺口，进程返回非零退出状态，已完成数据继续可读。核查日志及数据中心，避免用短间隔循环重试永久缺口。遇到访问限制或限流请按服务方规则处理。
- `update` 默认检查最近 24 小时，`--hours` 可指定 1 至 744 小时。守护进程仅对已收盘记录入库，定期通过 REST 检查并回补近期断线缺口。长时间停机后按缺失日期核查。实时服务需要目标主机能够访问币安现货接口和 WebSocket。

## 报价、闭线与预览

- 采集进程订阅 BTCUSDT 现货 24 小时行情、1m 和六个分析周期的 K 线流。页面从 `/api/v2/events` 接收最新成交、24 小时涨跌百分比、高低价、BTC 成交量和各周期正在形成的蜡烛。报价达到 15 秒未更新时失效。形成中的行情与历史库分开，不计入覆盖率或已收盘扫描。
- `POST /api/v2/matches` 默认按已收盘窗口检索。传 `preview: true` 后按固定根数查询，末根只包含当前周期内已完成的分钟。截止时间 `preview.cutoff` 是下一分钟起点的 UTC 毫秒值，该时刻的成交不计入。以北京时间 10:07:25 查询 15m 为例，末根只取 10:00 至 10:06 开盘的 7 根分钟线，截止 10:07。实时图层可以显示 10:07 后的成交。
- 历史末根按相同分钟进度重建。缺少必要分钟的片段排除，数量见 `preview.excluded`。历史后续从下一根完整 K 线开始，收益基准为同进度快照价。预览不写入正式行情库，不能与 `end` 或历史验证一起使用。首分钟尚未完成、上一根闭线缺失或当前分钟不连续时，检查时间边界和采集状态，不用大周期收盘价代替。

## 时间精度与数据质量

所有时间内部使用 UTC 毫秒。现货归档 2025 年起的微秒时间戳先核对精确边界再转换。每根分钟线必须从分钟整点开始，结束于下一分钟的前一个最小时间单位。早期归档可能存在时间偏移、短 K 线、非标准收盘时间或停牌缺口。异常行原样写入数据目录的 quarantine/*.jsonl，记录原因及源行，重复内容按摘要去重。不会对错位记录取整、插值或复制其他价格。

- 分钟归档按自然月分片。15 分钟线只从完整分钟组生成，小时线由 4 根完整的 15 分钟线生成。4 小时和日线使用完整小时组，周线和自然月线使用完整日线。周线从 UTC 周一开始。若旧版快照或原生大周期存在完整记录，即使基础分钟缺失，也保留该大周期。细周期聚合只补空缺，已闭合的大周期以同周期记录为准。同周期的原生订正可以显式更新已有记录。
- 数据中心分别列出内部缺口、含首尾在内的总缺口与覆盖率。系统时间应由 NTP 持续校准。网页使用北京时间，命令行归档日期仍为 UTC。
- `python ingest.py repair --market spot` 对已有行情按月检查，只补缺口，不重复导入归档。分钟库未初始化或缺失超过 10 万分钟时会停止，需先按月核查。详见 [V2.1 运维与验收](docs/v2.1.md)。
- 同一时间窗内数据以开盘时间为键。每个市场周期的 Parquet 分片保留 OHLC、成交量、成交额、交易笔数、主动买入量、开盘与收盘时间。主动卖出量可由成交量减主动买入量获得。SQLite WAL 目录事务原子更新分片引用。

## 备份、恢复和检查

在服务用户、同一 BTC_DATA_DIR 下运行 `python ingest.py backup`。同一 UTC 日仅生成一次，保留最近 7 个成功日期。备份包括 SQLite 一致性快照、不可变分片和已有 `quarantine/*.jsonl` 的硬链接，不包含实时价格、扫描缓存及日志。同盘硬链接无法防止整盘损坏，请按需把某日备份另行复制到隔离存储。

恢复时先停用该数据目录的采集和 API 服务。把所选日期备份中的 catalog.sqlite3、bars/ 和已有的 quarantine/ 完整复制到一个新的空数据目录，设置 BTC_DATA_DIR 指向该目录，核对后重启服务。保留原数据目录用于回滚。切勿用旧库 WAL 文件覆盖恢复的快照。

```sh
python -c 'import data; print([(s["interval"], s["count"], s["gaps"]) for s in data.status()])'
python -m pytest -q tests/test_data.py
```

测试需额外安装 pytest。测试只使用临时目录和本地模拟响应，不请求外网。
