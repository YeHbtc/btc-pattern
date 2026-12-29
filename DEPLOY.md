# BTCUSDT 现货版部署手册

仅在数据机上用普通用户运行。沿用已有 HTTPS 反代，旧页面和旧数据库保持不变。新版只监听 `127.0.0.1:18742`，无需开放公网端口。首页只用币安 BTCUSDT 现货数据，不需要账户、交易密钥或其他密钥。

## 1. 安装或升级

需要 Linux、用户级 systemd、Bash、curl、flock、Python 3.10+ 和 venv，建议 Python 3.12。用 Git 源码构建时另需 Node.js 22+ 和 npm。包含 `web/dist/index.html` 的发布包会直接使用预编译网页。为行情、依赖和备份预留足够空间，建议至少有 8 GiB 空闲磁盘和 4 GiB 可用内存。先确认其它业务负载。

先在云控制台核对实例与 IP。进入已校验的独立发布包目录，或仓库中对应正式提交的干净工作树。发布包需要提供含完整 Git 提交 SHA 的 `REVISION`、`snapshot.npz` 和 `web/dist/`。不要在旧版运行目录中解压、拉取或执行首次安装旧版用的 `install.sh`。先确认旧站点路径、旧服务及反向代理类型。以下示例假设旧站点位于 `~/btc-pattern`，如有差异请改成实际路径。

```bash
df -h "$HOME"
free -h
systemctl --user status btc-pattern.service btc-pattern-refresh.timer --no-pager
systemctl is-active nginx caddy
ss -lnt | grep -E ':(80|443|18741|18742) '
ls -lh "$HOME/btc-pattern/btc.sqlite3"
```

公开代码不包含 V2 行情文件。首次从 Git 安装时，先按 [DATA.md](DATA.md) 在独立目录生成快照，或使用另行取得的快照，在执行部署前设置 `export BTC_SNAPSHOT="$HOME/spot-six.npz"`。预编译发布包内已有 snapshot.npz，直接执行即可。升级时如未指定文件且源码目录没有快照，自动复用上一版的快照。

确认服务、备份空间和 V1 数据库位置后执行升级。若已取得本版独立分钟底库，可先执行 `export BTC_MINUTES="$HOME/BTCUSDT-spot-1m.npz"`。脚本会逐月校验导入，保留现有行情并跳过已导入的相同文件。没有该文件时按 DATA.md 分月回填，再启用每日补缺。在另一安装环境中如果从未运行 V1，省略 `V1_SOURCE` 即可。

V2.2 与 V2.3 沿用现有服务、端口及数据目录。发布包须包含 `preview.py`，并同步更新采集器、API 和已构建的前端。升级已有分钟库时先查覆盖率和内部缺口，无需为启用预览重新全量导入。仅有六周期快照时，闭线匹配仍可核对，实时预览须另查分钟来源。

```bash
V1_SOURCE="$HOME/btc-pattern/btc.sqlite3" bash scripts/deploy.sh
cat "$HOME/btc-pattern-v2/current/REVISION"
bash scripts/deploy.sh verify
```

* 安装目录为 `~/btc-pattern-v2`。每次安装创建独立发布目录和虚拟环境。若从 Git 工作树安装，每次都重新构建前端。预编译包安装无需 Node.js。安装脚本不调整反向代理、防火墙、SSH、证书或 DNS。
* 首次及升级时，脚本先将指定的 V1 数据库通过 SQLite 在线备份完整保存在 `~/btc-pattern-v2/pre-deploy/<发布目录名>/v1.sqlite3`，校验通过后才更新 V2。若显式指定的路径不存在，脚本中止。V1 保持运行。V2 已有的行情目录也会在该位置生成一致快照，详见第 4 节。升级前快照独立于每日备份，定期核对剩余空间。
* V2 从 `snapshot.npz` 导入币安现货六周期已收盘 K 线，独立存入 `runtime/`。只补缺失时间戳，保留已存各周期数据。相同文件按 SHA-256 跳过重复导入。V2 不使用 V1 备份或仓库旧库作行情输入。分钟数据由单独采集及回填服务维护。
* 切换时短暂重启，随后核验回环地址的首页、接口 SHA 和六周期覆盖情况。升级健康检查失败自动尝试切回上个发布目录。手动 `verify` 还会对比六周期实际查询窗口、后续路径与自动扫描结果。冷启动扫描可能需要几分钟，若失败先检查日志并保留 V1 路由。
* 首次安装后确认 `loginctl show-user "$(id -un)" -p Linger` 输出为 yes。若需要在退出登录后保持服务，由系统管理员执行 `sudo loginctl enable-linger "$(id -un)"`（在目标服务用户会话下）。项目使用一份 API 计算队列，保留一个 Uvicorn worker。用户级资源上限依赖系统启用的 cgroup 控制器。

## 2. 核对数据与后台任务

```bash
curl -fsS http://127.0.0.1:18742/api/v2/data-status | python3 -m json.tool
systemctl --user status btc-v2.service btc-v2-collector.service --no-pager
systemctl --user list-timers 'btc-v2-*' --all
journalctl --user -u btc-v2-backfill.service -n 40 --no-pager
```

采集进程执行 `ingest.py daemon --market spot`，维护已收盘增量和断线补缺。V2.1 的补缺计时器在北京时间每日 10:40 执行 `ingest.py repair --market spot`，只向 REST 查询缺失时间桶，不重新导入归档。初次加载请单独按 [DATA.md](DATA.md) 初始化并分月回填。磁盘剩余小于 2 GiB 时暂停本次检查。历史接口限流或中断时保留缺口并检查日志。备份在北京时间 10:15 左右运行。

实时验收需采集器持续运行，反代允许 SSE 长连接并及时转发事件。待六周期扫描完成后，在当前发布目录执行以下命令。默认检查回环地址，外部验收时把实际 HTTPS 地址作为位置参数传入。

```bash
cd ~/btc-pattern-v2/current
.venv/bin/python scripts/verify.py --live
```

`--live` 在闭线与版本核验后检查两个不同时间戳的报价、24 小时字段、六根形成中的蜡烛，逐周期请求预览并核对窗口连续性和后续边界。若值班时遇到换分钟或闭线尚未同步，先查看脚本的重试原因。持续失败时核对 `btc-v2-collector.service` 日志、1m 历史覆盖和系统时钟。只有健康检查通过不能说明行情持续更新。

手动重新检查完整历史可执行以下命令。

```bash
systemctl --user start --no-block btc-v2-backfill.service
journalctl --user -u btc-v2-backfill.service -f
```

资源紧张时执行 `systemctl --user stop btc-v2-backfill.timer btc-v2-backfill.service` 暂停回填，恢复用 `systemctl --user start btc-v2-backfill.timer`。安装时可用 `BTC_BACKFILL=0 bash scripts/deploy.sh` 关闭自动回填，之后通过 `systemctl --user enable --now btc-v2-backfill.timer` 启用。手动指定日期时建议先暂停全量回填。以下示例采用 UTC，结束日不包含在内。

```bash
cd ~/btc-pattern-v2/current
export BTC_DATA_DIR="$HOME/btc-pattern-v2/runtime"
.venv/bin/python ingest.py backfill --market spot --start 2024-01-01 --end 2024-02-01
```

## 3. 灰度上线与回退

下文的 example.org 需替换为现有站点域名。先将实际生效的站点配置用 `sudo cp -a` 备份至配置加载目录之外并记录路径。不要将源码、虚拟环境或行情目录作为站点根目录。仅在反代和应用位于同一主机网络时使用下面的回环地址配置。容器内反代需按实际网络调整上游。保留已有 TLS、访问控制、安全响应头、限流和其他路由。若原站点有根级通配符，确保新路径先匹配。

1. 确认 `/btc-v2/` 未占用。Nginx 在 HTTPS server 内合并 `deploy/stage.nginx.conf`，或对 Caddy 合并 `deploy/stage.caddy`。两者都剥离路径前缀。使用 Nginx 时执行 `sudo nginx -t && sudo systemctl reload nginx`，使用默认路径的 Caddy 时执行 `sudo caddy validate --config /etc/caddy/Caddyfile && sudo systemctl reload caddy`。
2. 打开 https://example.org/btc-v2/ ，检查页面、静态资源、数据中心、匹配、回放和 SSE。运行 `bash scripts/deploy.sh verify https://example.org/btc-v2/`，校验线上 SHA 及各周期 K 线与匹配结果。核对最早现货数据、缺口、更新时间和各周期完整性，同时检查原根路径仍可用。
3. 验收后仅替换应用原有根路由，参考 `deploy/root.nginx.conf` 或 `deploy/root.caddy`。避免重复的 location 或兜底 handler。重新验证、重载，在源码目录运行 `bash scripts/deploy.sh verify https://example.org/ --live`。在网页切换已收盘与实时预览，检查首名对比、匹配截止时刻和历史回放隐藏实时报价。等待至少一次收盘后自动刷新，对比两次 `/api/v2/data-status` 的 1m 末根开盘时间，并在下一个 15 分钟边界确认 15m 更新。旧版持续运行至少 7 天。
4. 需要回到 V1 时，先检查旧站点回环地址仍正常，恢复备份的代理配置并验证、重载，再确认 HTTPS 根路径回到旧版。需要回到上一个 V2 版本时在源码目录执行 `bash scripts/deploy.sh rollback`，再运行 `bash scripts/deploy.sh verify` 和相应的 HTTPS 校验，确认 SHA 与旧版本一致。此命令保留现有新版行情，要求两个版本的数据格式兼容。手工停止新版可执行下面的命令，原有 V1 不受影响。

```bash
systemctl --user disable --now btc-v2.service btc-v2-collector.service btc-v2-backup.timer btc-v2-backfill.timer
systemctl --user stop btc-v2-backfill.service btc-v2-backup.service
```

## 4. 备份

每天 UTC 02:15 附近，在 `~/btc-pattern-v2/runtime/backups/` 生成行情目录快照，保留最近七个成功备份日。SQLite 使用在线备份，Parquet 使用不可变文件硬链接。它们用于恢复误操作，不防磁盘损坏。可定期另存整份日期目录到独立存储。恢复时先停新版全部服务并保留故障现场，再把目标日期的 `catalog.sqlite3` 、`bars/` 和备份中的 `quarantine/` 复制到空的新 runtime 目录，旧库的 WAL、临时文件和扫描缓存不要混入。重新启用服务并检查数据中心后再恢复外部访问。
