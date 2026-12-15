# Fleet 版本/启动/恢复对齐结果（2026-12-12）

本文件只记录 fleet 侧的五机制品指纹、监督进程、启动/重连契约和版本漂移处理方案。
RDC 公开契约、同设备 A/B 与 canary 空闲阶梯见
[`rdr-start-confirmation-results.md`](rdr-start-confirmation-results.md) 和
`rdr-first-delivery-plan.md` 的 RDC 行为对照一节；本文件不重复。真实主机名、地址、
token、Auth0 标识和私有拓扑不进入本文件；设备以 D1–D5 表示。

## 1. 生产基线与已通过

- 生产 Gateway 为 #208 delta：`main` `f0518e1`，`rdr/` 树与 #208 merge `10ab85e`
  一致；wheel SHA-256 `a8231e00…`。安装 wheel 测试 192 passed / 7 skipped；core-only
  wheel 144 passed / 55 skipped。main 后续 docs-only #209（`3e3ec08`）不改变 `rdr/src`
  或 `rdr/tests`，无需重建/重新部署。
- Gateway 2026-12-12 03:22:47 UTC 重启后 5/5 设备 `online` + `ready`；至本文件记录时
  0 个 `device_offline`。未认证 `POST /mcp` 仍为 401，PRM 仍返回 Auth0 issuer 与
  `rdr:connect`；registry、证书、owner 绑定未改。
- D1/D2 设备本地 100/100，文件精确，断连恢复 exact-once；D1 本地 90/120/300 s idle
  均正常启动。真实 ChatGPT 五台设备逐台 start/read marker/hostname/exit 0/EOF 通过
  （用户报告）；RDC 契约 A/B 见上一节。
- 这些都是小样本，不是 99.9% 可靠性结论。

## 2. 制品指纹方法（不依赖版本字符串）

RDR 的包版本长期保持 `1.1.0rc3`，不能据此判断制品。使用 **source digest**，精确序列化为：

```python
import hashlib, pathlib, rdr
site = pathlib.Path(rdr.__file__).parent
h = hashlib.sha256()
for p in sorted(site.glob("*.py")):      # Path string order; all files are in one dir
    h.update(p.name.encode("utf-8"))     # file name, UTF-8, no separator
    h.update(p.read_bytes())             # raw file bytes, no separator
print(h.hexdigest())
```

即：按 `Path` 字符串排序（同一目录，等价于文件名顺序），对每个文件依次 update
`filename.encode("utf-8")` 和 `read_bytes()`，两者之间及文件之间都**不加任何分隔符**。
已知制品的 digest：

| 制品 | 版本字符串 | source digest（前 16 位） |
|---|---|---|
| 1.0.0 legacy | 1.0.0 | `251b31d676b6ce04` |
| rc1 (account-staging) | 1.1.0rc1 | `26be8916606487b7` |
| rc1 (auth0-staging) | 1.1.0rc1 | `a341d38e96cc922d` |
| rc2 | 1.1.0rc2 | `347358f3950f9e8d` |
| rc3 (`4aadf59`) | 1.1.0rc3 | `3777118cc76e934c` |
| main `af62fde`（#204/#205） | 1.1.0rc3 | `192adaaf4a3008a7` |
| main `24f64ec`（#207） | 1.1.0rc3 | `ca9fb01c85da849d` |
| main `10ab85e`（#208） | 1.1.0rc3 | `152a5e202a38efcb` |

指纹脚本读取运行中的 relay/runtime 进程的第一个 argv（venv python），用该解释器计算
digest；即使设备上有多个 venv，也能识别当前实际运行的制品。脚本只读，不输出 token。

## 3. #210 部署期指纹

| 项 | D1 | D2 |
|---|---|---|
| source digest | `152a5e202a38efcb`（#208） | 同左 |
| supervisor | systemd `rdr-fleet-relay/runtime`，`enabled` | 同左 |
| Restart | `on-failure`，`RestartSec=3s/2s` | 同左 |
| 受管进程 / terminal | `running=[]` / `terminals=[]` | 同左 |

此表记录 #210 的历史取证。D2 的当前策略见 §5。

## 4. 启动/重连契约与监督进程

### 4.1 Relay 自身重连

`RelayAgent.run()` 在网络中断时不退出进程：`_session()` 失败后按 1→2→…→30 s 退避
重连；控制心跳 5 s，Gateway 连续 3 次心跳未收到才标记 offline；数据通道按请求重新
dial。因此 RDC “临时网络中断通常数分钟内自动重连”的契约由 relay 进程内生实现，不需要
手工 Restart。D1/D2 在 Gateway 重启后均自动重连。

### 4.2 Relay 退出后的 supervisor

`run_agent` 在 Gateway 返回 `relay.denied`（revoked/denied）时返回 `DENIED_EXIT = 3`。
#210 在 transient systemd unit 上复现了 `Restart=on-failure` 对退出 3 的重启循环。
以下是已发布的隔离实验结果。

| 策略 | 退出码 | 1.2 s 内启动次数 |
|---|---:|---:|
| `Restart=on-failure` | 0 | 1（不重启） |
| `Restart=always` | 0 | 5（持续重启，验证回收路径） |
| `Restart=on-failure` | 3 | 5（重启循环） |
| `Restart=on-failure` + `RestartPreventExitStatus=3` | 3 | 1（不重启） |
| `Restart=always` + `RestartPreventExitStatus=3` | 3 | 1（不重启；**提议组合**） |

#210 通过隔离实验核对了 Relay 的以下 drop-in。

```ini
[Service]
Restart=always
RestartPreventExitStatus=3
```

`Restart=always` 覆盖 clean exit 的 supervisor 恢复；`RestartPreventExitStatus=3` 让
撤销/拒绝按终止处理，不进入重启循环。Runtime unit 保持 `Restart=on-failure`；其正常
`systemctl stop` 不应被重启。

### 4.3 Mac 启动/休眠/keep-awake

RDC Launcher beta 支持登录后自动启动、复用配对身份，不保证 pre-login，Mac runtime 保持
唤醒。RDR 的 Mac supervisor、登录项、sleep/wake 行为尚未取得指纹，不能用 D1/D2 的
systemd 结论替代。若 Mac 没有 launchd/supervisor，最小改动是 `RunAtLoad`/`KeepAlive`
的 launchd 配置；keep-awake（如 `caffeinate`）涉及电源策略，只在有证据且用户批准后
作为可选项，不擅自更改系统电源策略，也不对真实工作设备强制断网/重启。

## 5. 2026-12-12 稳定性收敛

### 用户 ChatGPT 验收

用户通过真实 ChatGPT 在五台设备完成 `doctor`、`start_process`、`read_process_output`
和 `get_process`。五台均读到完整双标记，`cursor=26`、EOF、退出码 `0`。本轮沿用 Chief
记录的验收。该验收覆盖当前交付的正常调用路径，制品指纹仍以运行进程取证为准。

### 四台 Linux 当前运行制品

用户通过现有 RDR 读取 D1–D4 的运行中 Relay 和实际执行命令的 Runtime，并核对执行进程的
祖先链。四台的 Relay 和 Runtime 均使用 `10ab85e` 的版本化解释器，源码 SHA-256 均为
`152a5e202a38efcb10540572784d160c7e3a1fc16d1511568358957d2a803d37`。
Chief 按 §2 算法从 `10ab85e` 和远端 main `24340e9` 各自重算 25 个 Git 源文件，得到
同一摘要。四台均匹配 #208 制品。此次读回确认这批 Linux 无版本漂移。

2026-12-12 09:36 UTC，Chief 另通过已有 SSH 读取了 D2 两个 active unit 的 `MainPID`，用
argv 中的解释器路径与 `/proc/<pid>/exe` 核对后计算摘要。两个进程均匹配 #208，取证前后
`MainPID` 和启动时间一致。此独立读回作为补充证据保留。

### Linux supervisor 读回

| 设备 | Relay | Runtime | 证据 |
|---|---|---|---|
| D1 | systemd active，`Restart=always`，`RestartPreventExitStatus=3` | systemd active，`Restart=on-failure` | 用户通过现有 RDR 读取 systemd 属性 |
| D2 | systemd active，`Restart=always`，`RestartPreventExitStatus=3` | systemd active，`Restart=on-failure` | 用户通过现有 RDR 读取 systemd 属性。此前独立 SSH 读回同一策略，两个 unit 当时均 `NRestarts=0` |
| D3 | 未复核 | 未复核 | 本轮尚未取得 systemd 属性读回 |
| D4 | 未复核 | 未复核 | 本轮尚未取得 systemd 属性读回 |

D1/D2 已应用退出 3 的停止重启策略。进程解释器路径、原始回执和设备映射留在私有证据。

### 已发布的隔离回归

- [#208](https://github.com/feng-y/skill/pull/208) 已覆盖 idle data channel probe/redial、
  start 前后断连、同一 id/epoch 的有界查询与不重放、borrowed client 和单次 close。
  复用 [start-confirmation 结果](rdr-start-confirmation-results.md) 的 canary 和安装
  wheel 证据。#208 与 #210 的 Linux/macOS installed-wheel CI 各四项通过。
- [#210](https://github.com/feng-y/skill/pull/210) 的隔离结果显示旧策略在 1.2 秒内启动
  5 次。`Restart=always` 与 `RestartPreventExitStatus=3` 同时设置时启动 1 次。
  D1/D2 的现场策略与隔离实验一致。本轮交付为文档候选。

### 剩余真实验证

D3/D4 的 supervisor 与退出 3 后的策略仍需授权只读通路。生产 Gateway idle/disconnect
和 `tools/list=48` 仍需真实客户端证据。Mac 专项、账号与性能优化延期。生产 unit、设备
升级、Gateway 切换和发布另行授权。
