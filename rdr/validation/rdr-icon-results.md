# RDR MCP 图标与工具标识结果（2026-12-13）

本文件记录 RDR 自身的图标资源、MCP `serverInfo.icons`、`tools/list` 工具图标和 Gateway
静态图标路由。插件品牌配置、ChatGPT 插件编辑器和 MCP 协议元数据是不同层，本文不把
协议声明等同于 ChatGPT UI 已渲染。

## 1. 资源

- 文件：`rdr/src/rdr/icon.svg`，128×128 SVG，667 字节。
- 紫底 `#4135A8`、白色 R、薄荷色终端箭头与连接线；无外部图片、字体、脚本或 `href`。
- 打包：`pyproject.toml` 的 `tool.setuptools.package-data` 和 `MANIFEST.in` 同时包含，
  wheel 内路径为 `rdr/icon.svg`。
- 同一份资源只存在这一处。Gateway 通过同源 `/rdr-icon.svg` 提供；stdio adapter 使用
  `data:image/svg+xml;base64,...`。

## 2. 协议声明

- `initialize` 的 `serverInfo.icons` 包含一个 `Icon`：
  `mimeType=image/svg+xml`、`sizes=["128x128"]`、`src` 为 Gateway 公网源的
  `/rdr-icon.svg` 绝对地址。
- `tools/list` 返回的现有工具都带有同一 `Icon`。没有新增图标专用工具，没有改变工具
  参数、返回结构、auth、app ID 或 MCP URL。
- Gateway 在 MCP app 上增加只读 `GET /rdr-icon.svg`，返回 `image/svg+xml`，带
  `Cache-Control: public, max-age=86400`。该路由不要求 bearer token，也不改变 `/mcp`
  的认证。
- SDK 能力按实际签名探测：`FastMCP.__init__` 和 `FastMCP.tool` 都接受 `icons` 时才声明；
  否则 `_icon_specs` 返回空列表，不强迫升级 mcp。本机已核对 mcp 1.30.0 和依赖下界
  mcp 1.26.0 都支持 `Icon` 与 `icons`。

## 3. 验证

- `tests/test_gateway.py::GatewayTest::test_server_and_tool_icons_and_route`：
  - 真实 Gateway fixture 完成 `initialize`，断言 `serverInfo.icons` 有且仅有一个，
    MIME 为 `image/svg+xml`，尺寸为 `128x128`，`src` 以 `/rdr-icon.svg` 结尾；
  - `tools/list` 的每个工具都带同一图标；
  - 未认证 `GET /rdr-icon.svg` 返回 200、`image/svg+xml`，正文与打包资源字节一致；
  - SVG 根元素宽高为 128，正文不含 `href=`。
- 本机一次通过。CI 四平台和安装后的 wheel 结果以 workflow 为准。
- 未验证 ChatGPT 实际执行区域是否显示该图标。插件编辑页的品牌图标、插件 manifest 和
  MCP `serverInfo`/`tools/list` 是三个不同层；协议元数据正确不等于 UI 使用它。

## 4. 部署与回滚

- 变更只在 Gateway 与 SDK 元数据，四台常驻设备的 Relay/Runtime 不需要为本图标升级。
- 本地候选 wheel 从本分支构建：SHA256
  `e28caac35e988ab380ca5a96389c841bf7e29d79d27757c63375d0e54233d3e5`；已确认 wheel 内含
  `rdr/icon.svg`（667 字节），并在安装后的 wheel 上通过图标 wire test。部署前仍须重新
  核对 SHA256；若合入后重建，以实际制品 SHA 为准。
- Gateway 保留旧 venv 和 unit 备份，按现有 `deploy_gateway.sh` / `rollback_gateway.sh`
  契约执行；回滚后重启旧 unit。
- 部署后只读核对：
  1. `GET https://<public-origin>/rdr-icon.svg` 返回 200 和 `image/svg+xml`；
  2. `initialize` 的 `serverInfo.icons` 与 `tools/list` 的 tool icons 仍为上述值；
  3. 再由主控在 ChatGPT 真实调用时观察执行区域。若协议元数据正确但 UI 仍显示通用
     connector 标识，记录为 ChatGPT 侧未使用该元数据，不修改 manifest、不重复发布旧
     品牌配置、不虚报已验收。

## 5. 边界

- 不改 OAuth、app ID、MCP URL、工具 schema 或命令结果。
- 不新增图标 tool，不通过 shell 或命令输出注入图标。
- 不重复发布旧 manifest；插件品牌配置由主控现有编辑器负责。
- 图标路由是公开静态资源；它不授予设备、工具或账号权限。
