# Chief 本机 Web 验收

Web 是 Thread 工作台。浏览器从 CLI 的 Goal catalog 选择 Thread，即 Goal
Profile。新建 Thread 用 `handoff.create`，消息用 `group.say`，待决事项
答复用 `Store.answer`。用户显式使用 CLI 选定原生 Chief Session。
Web 进程没有 hc 操作入口。浏览器读取和写入同一个 Goal Profile。

## 复跑

在 `hoopoe` 构建 Web wheel，并将 wheel 安装到新的 venv。

```sh
npm --prefix web ci
npm --prefix web run typecheck
npm --prefix web test
npm --prefix web run build
python -m pip wheel --no-deps .
python -m venv "$TEST_VENV"
"$TEST_VENV/bin/pip" install --no-deps ./chief_time-0.1.0rc8-py3-none-any.whl
python -m unittest discover -s tests -v
```

界面验收在固定的 fixture `chief-ui-fixture-v1` 上运行，覆盖设计锁的
V01–V07。fixture 由 `tests/ui_fixture.py` 生成，Agent 和 Chief 地址都是假的。
`CHIEF_HC` 指向不存在的 hc，所以不会启动真实终端。每个视口重新生成一份
fixture。从用户 shell 运行，不要在 hc 终端内运行。

```sh
for vp in desktop mobile; do
  npm --prefix web run e2e:ui -- --cli "$TEST_VENV/bin/chief-time" \
    --python "$TEST_VENV/bin/python" --out "$EVIDENCE_DIR" --viewport $vp
done
```

每个视口目录保存截图和 `scenes.json`。`scenes.json` 记录 commit、路由
（不含启动凭据）和每张截图的检查项。

V08 使用真实链路。先在隔离 catalog 上用真实 Chief 执行
`chief-time handoff`。重复同一请求，再追加一条请求。等 `thread-status`
显示 `replied` 后，用返回的链接核对浏览器：

```sh
node web/tests/handoff-link.ts --launch-file "$PRIVATE/serve.out" \
  --result first.out.json --result followup.out.json \
  --expect <Chief 回复应包含的标识> --out "$EVIDENCE_DIR/v08"
```

fixture 通过不能代替真实链路。真实 Chief 或登录受阻时，如实记录阻塞。

## Mac 验收

按 [Web 启停方式](../../hoopoe/README.md#本机-web) 在
lemon_32t 使用独立 venv 启动候选。Mac 主会话已用授权 SSH 入口
打开单 Goal 预览并写入一条可由同一 Profile 读回的消息。候选使用
同一 SSH 入口，转发目标改为候选的 loopback 端口。Mac 浏览器在同一个受控 Goal 核对页面、会话、刷新、Goal
切换、发消息和决策读回。真实部署时的候选服务与原有 Chief 安装、
Driver 及 Web 预览可以各用自己的进程和端口。
