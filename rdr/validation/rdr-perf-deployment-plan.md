# RDR 性能候选：构建与隔离验证方案（不切现网）

本方案只准备可审查的构建和隔离验证，不切换生产入口、不改 Gateway/Auth0、不读取或提交
真实凭据。

## 1. 版本与构建

- base：`main` `af62fde1`（#204/#205 已合入）。
- candidate：性能分支 `feat/rdr-perf-reliability-20261211` 同步 `main` 后的提交。
- 在干净 venv 中构建并安装 wheel：

```sh
python -m pip wheel --no-deps . --wheel-dir dist
sha256sum dist/rdr_runtime-*.whl
python -m pip install "dist/rdr_runtime-*.whl[mcp,system]"
RDR_EXPECT_INSTALLED=1 python -m pytest -q --ignore=tests/test_conpty_contract.py
rdr account pair --help
```

- 记录 wheel SHA256、commit、依赖版本。CI 必须 4/4（Linux/macOS × 3.10/3.12）通过。

## 2. 隔离环境

- 使用独立端口/状态目录的 Gateway + Relay + Runtime，或一个隔离的 staging Gateway；
  不复用生产 `rdr-account-gateway.service` 的端口、状态目录或入口。
- 认证二选一：
  - 独立的 OAuth/OIDC 测试 client，权限仍为 `rdr:connect`；或
  - 本地 direct-token 模式，用一次性测试 token，不输出 token。
- 至少一台测试设备（真实主机或隔离 VM）注册为独立 device name；不覆盖现有设备绑定。
- 验证期间保留当前 rc3 wheel/service，作为回退；因为不切现网，回退只是停止隔离实例。

## 3. 验证项

1. **构建/接口**：wheel 安装后 `rdr account pair --help`、`python -m pytest` 全量通过；
   不新增 MCP 工具（仍是既有 34/48 工具集），`start_process` 入参不变。
2. **基本链路**：隔离 Gateway 下 `list_devices`、`doctor`、`start_process` +
   `read_process_output`，确认 `start_confirmed`、`next`/`eof`、`exit_code`。
3. **RTT 对照**：用 `validation/e2e/rdr_perf.py --scenario first/short --delay-ms 0/150/250`
   对隔离 runtime 跑 baseline/candidate（50 samples），确认 150/250ms 下 start 路径约省
   1 个 RTT，0ms 无差异；p99 样本不足不报。
4. **HC workload**：用 `validation/e2e/hc_bench.py` 在隔离 runtime 跑 N=1/5（5 reps）和
   N=20（3 reps），分别 baseline、candidate、`--cache`、native；记录样本量、wall p50/p95、
   MCP tool 调用数、start/read 次数和失败数。
5. **登录 cache**：`RDR_LOGIN_SHELL_CACHE=1` 只作为 opt-in 打开；验证 profile exported
   env/PATH、per-command env 覆盖、未 export 变量不保留、首次 probe 失败回退。默认保持
   `bash -lc`。
6. **故障边界**：运行 `tests/test_data_channel_fault.py`、`tests/test_rpc_deadline.py`：
   data-only FIN/blackhole、并发 in-flight、停止读取后的 8MiB `_send`、`close` 的
   `wait_closed`、大文件 `write_file`；确认 `[timeout]`/`[offline]` 有界、控制链健康、
   redial 后恢复、marker 只写一次、不重放有副作用命令。
7. **确认启动不被关闭改写**：output read 失败时仍返回 `start_confirmed` 和 process record；
   drop/close 失败不改变结果；原 execution_id/epoch 可查询。
8. **认证边界**：隔离 OAuth 测试 client 的 issuer/audience/subject/scope 校验、owner/
   `rdr:connect` 不变；不输出 token/headers/body。

## 4. 通过标准与停止条件

- 通过：上述测试与隔离验证全部有记录；RTT/HC 数字与 `rdr-perf-results.md` 一致；没有
  新增工具/协议/入口。
- 停止并回退：任何认证/owner/scope 回归、start 误报、重复副作用、close 失败改变确认结果、
  或隔离验证需要改生产入口。此时停止隔离实例，保留 rc3，不切现网。

## 5. 未验证/不在本轮

- 真实公网 RTT、真实 ChatGPT 性能、生产设备上的 HC 1/5/20、Gateway/Relay journal 关联、
  长命令运行时长边界（`exec` 仍不设 RPC timeout）。
- 不在本轮合并、部署、切 Gateway 或修改 Auth0。

## 6. 本轮构建记录（2026-12-11）

- base：`main` `af62fde1`（#204/#205）；candidate 分支已合入 main 的提交 `aef51de`。
- wheel：`rdr_runtime-1.1.0rc3-py3-none-any.whl`，构建于 `aef51de`（其后仅有本记录的
  docs 提交），SHA256
  `7f6cc88c764b6cc7d31435b715dbf97ff7d52c0bca7f667aadedef0f014f180d`。
- 在测试 venv 中安装该 wheel；`rdr account pair --help` 正常；`RDR_EXPECT_INSTALLED=1`
  全量测试 184 passed、7 skipped、9 subtests（113s）。未部署到任何 Gateway/runtime。
