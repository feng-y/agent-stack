# 四台常驻设备 Relay-only 升级结果（2026-12-13）

本文件记录 R2/L13 的最小发布验收：只升级 Relay，保留旧 Runtime、原命令参数、配置、
认证、Runtime epoch 和现有进程。生产切换由主控通过现有授权通路执行；本会话不直接重启
设备，也不新建部署系统。

## 1. 当前基线

- 用户核实：四台常驻设备 `lemon_32t`、`lemon_hnsw`、`yhn`、`yhn2` 和 Mac 共 5/5 Ready，
  四台常驻设备的 Runtime 均为 `10ab85e`。
- 本会话只读核对 `yhn`：
  - `rdr-fleet-runtime.service` PID `915798`，启动时间 `2026-12-11 19:22:23 PST`，
    `ExecStart` 为 `/opt/rdr-fleet/venv-main-10ab85e/bin/rdr-server ...`；
  - `rdr-fleet-relay.service` PID `915801`，同一启动时间，`ExecStart` 为
    `/opt/rdr-fleet/venv-main-10ab85e/bin/rdr-relay --gateway ... --device yhn ...`；
  - `rdr doctor 127.0.0.1:19091 --access-config /etc/rdr-fleet/runtime-access.json`
    返回 epoch `0b44861bdd4c458d8be5fe40df8c30c5`，capabilities 含
    `fs.v1`、`process.v1`、`terminal.control.v1`、`terminal.query.v1`；
  - `/opt/rdr-fleet/venv-main-10ab85e` 和 `venv-main-24f64ec` 存在，当前 unit 使用
    `10ab85e`。
### 1.1 四台 Relay-only 切换结果（主控执行，2026-12-13）

四台均切换到 `334e96b`；`rdr/src/rdr/relay.py` SHA256 为
`57d88f06d4d57bc64044057a6012ada8fd3f8fbaee55c15d01871e5481ab26db`，与本地 `334e96b`
源码一致。wheel SHA256 为
`ca9ef80576268aaf557b31a696710450ddeac90f3ee14cedcab948fa02bbca86`。四台均完成源码
SHA 核对、`pip check` 和 CLI preflight；原 Runtime 保持 `10ab85e`，epoch 未变。

| 设备 | Relay PID | Runtime PID | epoch（前 8 位） | 真实 RDR start/read | 备注 |
|---|---:|---:|---|---|---|
| `yhn2` | 458239 | 425300 | `1124d9f8` | 退出码 0 | `tool_total_ms` 96 |
| `yhn` | 958375 | 915798 | `0b44861b` | 首段 117 ms，read EOF，exit 0 | |
| `lemon_hnsw` | 219333 | 4193466 | `b4233df4` | 6948 ms | `connect_ms` 5278，首连耗时样本 |
| `lemon_32t` | 27323 | 26437 | `1c288556` | 首段 2430 ms，read EOF，exit 0 | |

- 只改 Relay 的启动命令路径；Runtime unit/进程、原命令参数、配置、认证和 epoch 不变。
- 最终 5/5 Ready；Mac 未重启；HC `t26d` 仍在工作，不计入本次发布结果。
- 回滚备份：两台 systemd 设备为
  `/var/backups/rdr-fleet/before-relay-main-334e96b/rdr-fleet-relay.service`；两台
  supervisor 设备为
  `/var/backups/rdr-relay/before-relay-main-334e96b/supervisord.conf`。
- RDC 只作为切换 Relay 自身的独立恢复通路；本次验收全部使用 RDR。
- 这是切换后的即时验收。`lemon_hnsw` 的 6948 ms 包含首连 5278 ms，不作为稳态延迟；
  没有长空闲、长期 SLO 或业务完成证明。
- Gateway 已有含 #214/#215/#218 的 `334e96b` 制品（用户核实）。本会话没有 Gateway 的
  直接 SSH，需主控用当前实际 PID 再确认：

```bash
systemctl show -p MainPID -p ExecMainStartTimestamp -p ActiveState rdr-account-gateway.service
tr '\0' ' ' < /proc/$(systemctl show -p MainPID --value rdr-account-gateway.service)/cmdline
grep -oE '/opt/rdr-account-gateway/venv-[A-Za-z0-9._-]+' /etc/systemd/system/rdr-account-gateway.service
cat /opt/rdr-account-gateway/artifacts/main-334e96b/COMMIT
sha256sum /opt/rdr-account-gateway/artifacts/main-334e96b/rdr_runtime-*.whl
```

## 2. 只升级 Relay 的兼容性核实

`git diff 10ab85e..334e96b -- rdr/src/rdr/` 只有四个文件：

```text
gateway.py +21/-2
mcp_tools.py +45/-3
relay.py +71/-7
icon.svg 新增
```

Runtime 侧文件 `server.py`、`client.py`、`protocol.py`、`process.py`、`execution.py`、
`filesystem.py`、`history.py` 在该区间全部未变。`relay.py` 的改动只涉及心跳与 readiness
probe 的调度、会话结束/心跳缺口/慢 probe 日志；`probe()`、`_channel()` 的本地 auth
握手、`relay.hello`/`relay.dial`/`relay.status` 协议和 `RDRClient` 调用未改。
Gateway 的 `gateway.py` / `mcp_tools.py` 改动只影响 Gateway 侧，不随设备 Relay 生效。

结论：新 Relay 与旧 Runtime 的线协议和本地认证不变，只升级 Relay 不需要重启 Runtime。
本地 `tests/test_relay_heartbeat.py` 与 `tests/test_gateway.py` 使用同一份未变的 Runtime
代码与新的 Gateway/Relay，12 passed；这是新 Relay + 旧 Runtime 的等价组合，不是新 Runtime。

## 3. 制品

- wheel：`.scratch/rdr-fleet-relay-20261213/dist/rdr_runtime-1.1.0rc3-py3-none-any.whl`
- SHA256：`ca9ef80576268aaf557b31a696710450ddeac90f3ee14cedcab948fa02bbca86`
- 来源：`334e96b`（含 #214、#215、#218）。
- 已核对 wheel 内 `relay.py` 含 `relay.session_closed`、`relay.heartbeat_gap`、
  `relay.probe_slow` 和 `probe_loop`；`rdr-relay` 入口存在。
- 新 venv 创建后先执行 `venv/bin/python -c "import rdr"` 和
  `venv/bin/rdr-relay --help`，确认服务账号可导入、入口可用，再改 unit。

## 4. 逐台步骤（四台均已完成）

四台已按“一台验收通过再开下一台”的顺序完成。下面是可复用的步骤，供回滚、复测或后续
设备升级参考；不要与本会话并发修改生产服务。两台 systemd 设备使用 unit 路径切换，两台
supervisor 设备使用 `supervisord.conf` 的 Relay command 路径切换。

### 4.1 部署前只读记录

```bash
systemctl show -p MainPID -p ExecMainStartTimestamp -p ActiveState rdr-fleet-runtime.service
systemctl show -p MainPID -p ExecMainStartTimestamp -p ActiveState rdr-fleet-relay.service
grep -oE '/opt/rdr-fleet/venv-[A-Za-z0-9._-]+' /etc/systemd/system/rdr-fleet-relay.service
/opt/rdr-fleet/venv-main-10ab85e/bin/rdr doctor 127.0.0.1:19091 \
  --access-config /etc/rdr-fleet/runtime-access.json
cat /opt/rdr-fleet/artifacts/main-10ab85e/COMMIT
```

记录 Runtime PID、启动时间、epoch 和 Relay unit 的旧 venv 路径。

### 4.2 Relay-only 升级

使用现有部署脚本的同一契约，只改 Relay unit：

```bash
bash deploy_relay_only.sh <wheel> ca9ef80576268aaf557b31a696710450ddeac90f3ee14cedcab948fa02bbca86 334e96b
```

脚本行为：

1. 校验 wheel SHA256，写入 `/opt/rdr-fleet/artifacts/main-334e96b/`；
2. 若 `venv-main-334e96b` 不存在则创建并安装 wheel；
3. 备份 `rdr-fleet-relay.service` 到 `/var/backups/rdr-fleet/relay-before-main-334e96b/`；
4. 只把 Relay unit 的 venv 路径改为新 venv；
5. `daemon-reload`，只 `restart rdr-fleet-relay.service`；
6. 断言 Runtime PID 和启动时间未变。

原 `ExecStart` 的 `--gateway`、`--server-name`、`--ca`、`--device`、`--runtime`、
`--access-config`、`--device-token-file` 全部保留，只替换解释器/入口所在 venv。

### 4.3 验收

通过主控 RDR / ChatGPT MCP：

1. `list_devices` 中该设备 `online=true`、`ready=true`，`relay_sessions` 较升级前 +1；
2. `doctor` 返回的 epoch 与 4.1 相同；Runtime PID 与启动时间与 4.1 相同；
3. 无副作用短命令：
   `start_process` 执行 `printf RDR_RELAY_OK; hostname; exit 0`，`read_process_output`
   读到完整标记、`eof=true`、`exit_code=0`；
4. 设备 Relay 日志出现 `relay.connected`；下一次重连出现 `relay.session_closed`，
   带 `beats`、`session_seconds`、`max_gap_seconds`；
5. 记录升级前后 `get_recent_tool_calls`/`get_usage_stats` 的请求数，不把工具成功当作
   业务完成。

四台实测见 1.1 表：全部 online/ready、`start_process`/`read_process_output` 退出码 0，
Runtime PID 与 epoch 未变。`lemon_hnsw` 的 6948 ms 含首连 5278 ms；`lemon_32t` 首段
2430 ms。这些是切换后的即时样本，不当作稳态或端到端 SLO。

任何一项失败：立即用 4.4 回滚该台，停止其余三台。

### 4.4 回滚

主控本次实际使用的备份路径：

```bash
cp -f /var/backups/rdr-fleet/before-relay-main-334e96b/rdr-fleet-relay.service \
  /etc/systemd/system/rdr-fleet-relay.service
systemctl daemon-reload
systemctl restart rdr-fleet-relay.service
```

supervisor 设备的回滚点：

```text
/var/backups/rdr-relay/before-relay-main-334e96b/supervisord.conf
```

恢复该文件后只重启对应的 Relay program，不改 Runtime 或 supervisor 的其他 program。

`rollback_relay_only.sh` 的默认备份目录是 `relay-before-main-334e96b`；执行时以实际
备份路径为准，不重新部署、不改 Runtime。

回滚只恢复 Relay unit 并重启 Relay；旧 venv `venv-main-10ab85e` 未删除，Runtime unit、
PID、启动时间和 epoch 不变。若 RDR 控制链本身不可用，主控可用独立 RDC 恢复通路执行同一
unit 恢复命令；不依赖新 Relay。

## 5. 结果与边界

- 主控完成：四台 Relay-only 切换（4/4），全部 `334e96b`，Runtime 保持 `10ab85e`，
  PID/epoch 未变；四台真实 RDR start/read 退出码 0；最终 5/5 Ready；systemd 与
  supervisor 的回滚备份均已保留。
- 本会话完成：兼容性核实、制品、Relay-only 脚本、`yhn` 只读基线、focused tests
  （12 passed）、切换后证据归档。
- 未完成：长空闲、长期 SLO、业务完成和 HC 端到端性能仍待后续真实样本；R3/R4 不重复
  无效测试，R7 后续推进。Gateway 的 R8 历史持久化发布另行准备。
- 不重启 Runtime，不修改 Runtime epoch，不覆盖旧 venv，不修改设备 token、access
  config、CA 或 Gateway 地址。
- 不新增 MCP 工具、协议或部署系统；`deploy_relay_only.sh` / `rollback_relay_only.sh`
  是现有 `deploy_fleet_device.sh` / `rollback_fleet_device.sh` 的最小 Relay-only 变体。

## 6. 发布窗口掉线与恢复样本（主控 2026-12-13）

Gateway 于 2026-12-13 06:45 UTC 启动。截至 11:14 UTC，journal 共有六条 offline：

| 时间 (UTC) | 设备 | reason | 分类 | Ready 恢复 |
|---|---|---|---|---|
| 07:25 | Mac | `TimeoutError` | 暂不归因，排除常驻指标 | - |
| 07:38 | `lemon_32t` | `TimeoutError` | Relay-only 发布前，非新 Relay | 2.125 s |
| 09:06:31 | `yhn2` | `IncompleteReadError` | Relay-only 维护窗口 | 0.202 s |
| 09:08:10 | `yhn` | `IncompleteReadError` | Relay-only 维护窗口 | 0.290 s |
| 09:09:35 | `lemon_hnsw` | `IncompleteReadError` | Relay-only 维护窗口 | 2.005 s |
| 09:10:59 | `lemon_32t` | `IncompleteReadError` | Relay-only 维护窗口 | 2.085 s |

- 四次 `IncompleteReadError` 与逐台 Relay 重启时间一一对应，按预期维护分类，不计入
  异常掉线率。
- 最后一次升级后到 11:14 UTC 没有新增 offline。窗口约 2 小时，只是短期观察，不构成
  长期 SLO 或可用性结论。
- 07:38 的 `lemon_32t` `TimeoutError` 早于 Relay-only 发布，不能归因于新 Relay。
- Mac 07:25 事件只排除在常驻指标外，不据此归因。
- Ready 恢复 0.202–2.085 s 是控制链重连样本；没有证明数据通道首次调用、长空闲或业务
  完成。

## 7. Supervisor 配置核验（4/4）

- `yhn`、`yhn2`：systemd 已生效 `Restart=always` 与 `RestartPreventExitStatus=3`。
- `lemon_32t`、`lemon_hnsw`：容器内实际 `[program:rdr-relay]` 为
  `autostart=true`、`autorestart=unexpected`、`exitcodes=0,3`、`startsecs=2`、
  `startretries=5`、`stopasgroup=true`、`killasgroup=true`；两台进程均 `RUNNING`。
  `lemon_32t` Relay PID 27323 / Runtime PID 26437；`lemon_hnsw` Relay PID 219333 /
  Runtime PID 4193466。
- 这是配置和行为状态的只读核验，不等于已在真实生产注入退出 3。实际重启/退出演练仍需
  单独的维护窗口和授权。
