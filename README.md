# 刻舟求剑 · BTCUSDT 历史走势检索

在币安 BTCUSDT 现货和 U 本位永续市场中，查找与指定时段走势相似的历史片段。选择市场、截止日和最后一根小时线的开盘时间，在表格中点击某个样本，查看它随后 6、24 和 72 小时的表现。所有时间均为 UTC。

## 离线使用

下载源码并解压，直接在浏览器中打开 `BTC.html`。页面内置 2024 年两个市场各 8,784 根小时线的收盘价，不需要服务器、币安账户或 API 密钥。计算在浏览器本地完成。导入 CSV 后，切换市场或刷新页面会恢复内置行情。

仓库中的 `btc.sqlite3` 保存同期完整 K 线，是安装时使用的初始数据库。表名为 `klines`，主键为市场、交易对、周期和开盘时间。时间戳单位为毫秒，价格和数量按原始文本精度保存。运行脚本需要 Python 3.9 或更高版本及标准库中的 SQLite 支持。

### 在本地更新行情

建议在独立目录中运行下面的命令，保留仓库中的初始数据库。以下命令从源码目录执行，适用于 Linux 和 macOS。首次运行时使用尚不存在的工作目录。

```sh
mkdir "$HOME/btc-pattern-local" &&
cp BTC.html fetch.py refresh.py btc.sqlite3 "$HOME/btc-pattern-local/" &&
cd "$HOME/btc-pattern-local" &&
python3 refresh.py --offline
```

打开工作目录下的 `public/index.html`。以后在同一工作目录中运行 `python3 refresh.py`，从币安公开行情接口补齐自 2024 年起的已收盘小时线并重新生成页面。刷新浏览器即可查看新的行情时间。加上 `--offline` 只读取本机数据。若接口不可用或出现缺口，脚本会报告异常并尽量保留可用的历史快照。两个市场的末根时间可能不同。

也可以在工作目录下单独运行下载脚本。以下示例依次执行离线自测、导出所有现货数据、补充 2023 年永续数据并导出。结束日期不包含在内。

```sh
python3 fetch.py --self-test
python3 fetch.py --market spot --csv
python3 fetch.py --market um --start 2023-01-01 --end 2024-01-01 --csv
```

`--csv` 会覆盖对应市场的 `spot.csv` 或 `um.csv`。文件包含该市场数据库中所有已保存的小时线。检查缺失数为零，再在网页中选择相同市场导入。查看 2024 年以前的数据请使用 CSV 导入。在线更新取决于当地网络和币安服务的可用性。

## 匹配算法

1. 从选定市场取连续的 3、7 或 14 天小时收盘价，默认 7 天，共 168 根。
2. 用同样长度的窗口遍历历史数据，分别计算对数价格路径的相关系数 `r` 和逐小时对数收益的标准差 `σ`。按距离 `1 − r + 0.2 × |ln(σ历史 / σ查询)|` 从小到大排序，跳过波动接近零的窗口。
3. 只保留后续 72 小时也早于查询起点的历史窗口。按排名依次选取互不重叠的样本，检查范围包含各自后续 72 小时。后续收益不参与排序。
4. 把匹配终点的收盘价设为基准，展示后续涨跌幅中位数、上涨次数及第 10 至第 90 百分位区间。图中虚线右侧为历史样本后续路径。

相似度反映形态接近程度，历史上涨频率不能直接解释为未来概率。结果未计入手续费、滑点、杠杆和资金费，也未通过样本外盈利验证。项目不涉及账户和下单操作。

## 部署到 VPS

需要 Linux、`/usr/bin/python3` 3.9 或更高版本、用户主目录和可用的用户级 systemd 会话。安装脚本只监听本机回环地址，不改防火墙，不覆盖已有安装。源码目录和运行目录需分开。

### 首次安装

仅在目标数据机上执行。先检查 `~/btc-pattern` 和同名用户服务是否已有安装。克隆到 `~/btc-pattern-src` 后核对 `install.sh` 和服务配置。

```sh
git clone https://github.com/YeHbtc/btc-pattern.git "$HOME/btc-pattern-src"
cd "$HOME/btc-pattern-src"
sh install.sh
```

使用独立部署包时，将 `btc-web.tar.gz` 上传至 VPS，并在压缩包所在目录执行以下命令。克隆源码和解压部署包任选一种方式。

```sh
tar -xzf btc-web.tar.gz
cd btc-vps
sh install.sh
```

脚本将运行文件复制到 `~/btc-pattern`，安装用户级服务，并在 `127.0.0.1:18741` 提供 `public/` 中的页面。不要把源码目录或数据库目录设置为站点根目录。定时器启用约 30 秒后及每小时第 2 分钟尝试同步行情。源码仓库后续的变动不会自动同步到运行目录。

确认用户服务是否可在退出 SSH 后继续运行。

```sh
loginctl show-user "$(id -un)" -p Linger
```

如果是 `Linger=no` 且希望无人登录时持续运行，可由管理员为目标服务用户启用 linger。以下命令在目标服务用户会话中执行。

```sh
sudo loginctl enable-linger "$(id -un)"
```

### 访问与维护

从个人电脑建立 SSH 隧道，按实际情况替换端口、用户名和主机名。保持终端打开，在浏览器访问 <http://127.0.0.1:18741/>。

```sh
ssh -N -L 18741:127.0.0.1:18741 -p 22 user@host
```

在 VPS 上检查服务和更新日志。若同步失败，请核对页面中各自的末根开盘时间。

```sh
systemctl --user status btc-pattern.service btc-pattern-refresh.timer
journalctl --user -u btc-pattern-refresh.service -n 30 --no-pager
```

停用服务并保留历史数据。

```sh
systemctl --user disable --now btc-pattern-refresh.timer btc-pattern.service
systemctl --user stop btc-pattern-refresh.service
```

## 接入 yeh-eth.duckdns.org

本节适用于指定的现有站点。仅在数据机上按上文安装。若已安装，先查看现有服务。不要修改交易机、DNS、安全组或公网监听端口。

先验证回环地址上的后端。

```sh
curl -fsS http://127.0.0.1:18741/ | grep -q BTCUSDT
```

检查现有 HTTPS 站点及路由，确认 `/btc` 和 `/btc/` 未被占用，备份站点配置。页面仅包含公开行情。若需私用，请保留或添加站点鉴权。未设置访问控制时，知道地址的人均可访问。

根据现有反向代理选择以下一种配置。配置片段适用于代理和服务在同一主机的情形。若代理运行在容器内，容器内的 `127.0.0.1` 通常指向容器自身，请按现有网络配置调整上游。

### Nginx

将 `btc.nginx.conf` 内的 `location` 段加入现有域名对应的 HTTPS `server` 块。保留原有路由和安全头，特别注意 `location` 内的 `add_header` 可能影响上层安全头继承。检查配置通过后重载。

```sh
sudo nginx -t && sudo systemctl reload nginx
```

### Caddy

将 `btc.caddy` 中的规则合并进已有域名块。若已有兜底响应，确保 `/btc/` 命中时优先处理专用路由。使用默认配置路径时执行下列检查及重载命令。

```sh
sudo caddy validate --config /etc/caddy/Caddyfile && sudo systemctl reload caddy
```

### 验证与回滚

访问 <https://yeh-eth.duckdns.org/btc/>，验证现货与永续切换和原有首页，检查定时器和同步日志，记录两个市场的末根 UTC 时间。若原站点异常，恢复备份、重新检查配置并重载。请勿分享私钥、令牌或完整服务器配置。
