# 移植说明：dsh-commandcode-quota → Yanxu Story 插件

日期：2026-12-15
上游：[fuqiancheng/dsh-commandcode-quota](https://github.com/fuqiancheng/dsh-commandcode-quota)
（commit `39b7ae3`，0.3.2，MIT）。分析时读过 `src/index.js`（宿主端 605 行）、
`src/client.js`（客户端 1075 行）、`test/*.cjs`（449 行）和 `README*.md`。

## 结论

**能移植，且已经移植。** 数据面（四个 Command Code 接口的并行读取、聚合、缓存、陈旧判定）
与展示面（余额、三个窗口、状态、超额预警）都完整保留。真正需要重新设计的是三处
**宿主环境差异**，它们不是这个插件的问题，而是 Yanxu Story 插件平台目前的边界：

| 差异 | 上游假设 | Yanxu Story 现状 | 本插件的处理 |
|---|---|---|---|
| 网络耗时 | 路由同步请求上游，实测 8–20 s | 插件 HTTP 路由硬上限 15 s（`backend/plugin_sandbox/runtime.py#DEFAULT_ROUTE_TIMEOUT`） | 路由只读快照；网络请求放到后台线程，按 TTL 触发刷新 |
| 凭据 | `ctx.credentials` 服务 + 凭据条目下拉 | 宿主新增 `provider.credential`（`provider:read` 权限，0.2.0 SDK）；worker 的 `ctx.config` 是 `{}`，设置值仍不下发 | 三级解析：`provider.credential` 宿主调用 → 环境变量 → 私有 `credentials.json`（0600）；见 `docs/host-credential-api.patch.md` |
| 页面 | React 组件挂在 composer dock 插槽 | 只有 iframe 页面：`<iframe sandbox="allow-scripts">`，CSP `connect-src 'none'`、`script-src 'unsafe-inline'`，没有 `allow-same-origin`/`allow-forms`/`allow-storage-access` | 页面由插件进程**服务端渲染**；刷新用普通链接和 `<meta http-equiv="refresh">`；主题通过宿主已有的 `get_theme` postMessage 桥获取 |

## 文件对照

| 上游 | 本仓库 | 说明 |
|---|---|---|
| `src/index.js` 的 `fetchDashboard` / `ENDPOINTS` / `HANDLERS` / `CACHE_TTL_MS` / `hydrateCache` / `persistCache` / `ccFetchRetry` | `plugin/commandcode.py` | 四个接口、并行、重试/不重试规则、6 小时陈旧窗口、Key 指纹、磁盘快照、401 不掩盖 |
| `src/index.js` 的 `resolveAccountOptions` / `readCredentialEntries` / `pickEntries` / `readProviderLabels` | 未移植 | 那是 DSH 的凭据条目体系；Yanxu Story 没有对应接口 |
| `src/client.js` 的月度窗口合成、状态档位、日期/金额/时长格式化、超额预警 | `plugin/model.py` | 纯函数，含上游注释里的口径（月额度 = 已用 + 剩余，重置于订阅周期末） |
| `src/client.js` 的组件与样式 | `plugin/view.py` | 服务端 HTML + 内联 CSS；CSS 变量跟随宿主 light/dark |
| `src/client.js` 的六套进度色 `PALETTES` + localStorage | 未移植 | iframe 是 opaque origin，没有 localStorage；进度色按用量分段（≤55% 蓝、55–85% 琥珀、≥85%/用尽 红） |
| `cordis.patch.yml`、`package.json` 的 `dsh.*` | `manifest.json` | schema 2；`contributes.pages` 一个 iframe 页面；权限 `log/network/storage/ui:pages` |

## 保留的行为

- 四接口并行，总耗时取最慢的一个；连接级失败重试一次，主动超时不重试；
- 任一端点失败时回退上一次成功值，并在响应/页面里以 `stale` 标出；超过 6 小时不再回退；
- HTTP 401 立刻清掉该端点的缓存值并报「API key 无效或无权限」，不复用旧数据；
- 快照按 API Key 的 sha256 短指纹隔离，切 Key 不会显示上一个账号的数据；
- 快照落盘（`<storage>/snapshot.json`，0600），进程重启后同一把 Key 可以立即显示旧值；
- 刷新分档：余额 3 分钟、用量/订阅/账户 30 分钟；
- 全部失败时带出可读原因，不会把「查询失败」渲染成空白；
- 金额、token（K/M，不设 G 档）、重置倒计时、「按当前日均约 N 天用完」的计算口径一致。

## 新增的取舍

- **路由不阻塞网络**：这是对 15 秒上限的直接回应。`/dashboard` 永远立即返回当前快照，
  并顺手把到期的端点交给后台线程；刷新进行中时响应带 `refreshing: true`，页面每 15 秒重载一次。
  上游那种「同步请求、再渲染」的做法在这个宿主里会让 `usage`/`subscriptions` 偶发把整页拖成 502。
- **页面刷新靠导航**：iframe 里 fetch 被 `connect-src 'none'` 拒绝，表单被 sandbox 拒绝。
  页面是纯服务端 HTML，`?refresh=1` 链接触发后台强制刷新，`<meta refresh>` 做定时重载。
- **单账号**：上游 README 也写明是单账号设计；这里进一步去掉了凭据条目选择。
- **API Key 存放**：优先级 host → env → 私有文件。`credentials.json` 为 0600，位于
  `plugins/data/commandcode_quota/storage/`，不属于任何项目 vault，不进备份/导出。
  当前它和 `providers.json` 里的 Command Code Key 是两份独立凭据；宿主补丁落地后可以只留一份。

## 尚未移植 / 可选项

- Agent 工具（例如 `quota_summary` 让作者在对话里问「还剩多少额度」）。需要 `agent:tools`
  权限；上游没有这个面，故未加，保持权限面最小。
- 六个进度色与配色记忆（见上）。
- 上游的凭据条目下拉与 `apiKeyEnv`/`fallbackEnv` 配置（宿主没有对应概念）。

## 宿主侧观察（不修改宿主的前提下）

1. `backend/plugin_sandbox/worker.py` 构造的 `PluginContext` 没有 `storage_dir`；插件只能从
   宿主设置的 `HOME`（指向私有 storage）推断自己的目录。本插件做了带 `tmp/` 目录检测的推断，
   建议宿主以后直接在 ctx 上提供 `storage_dir`。
2. `backend/plugins.py` 的 `save_settings` 保存到 `<data>/settings.json`，但 worker 的
   `ctx.config` 固定是 `{}`，`get_settings` 的结果没有下发到插件进程——声明式设置目前只有
   宿主侧表单消费端。建议补上「启动/刷新时把设置作为 `config` 传给 worker」。
3. `PluginStoryApi` 的 host-call 新增 `provider.credential`（`provider:read` 权限，仅
   `command-code`）；0.1.0 时代没有这个方法，所以要求宿主升级到带该权限的版本，旧宿主
   上插件仍会回落到环境变量/私有 `credentials.json`。
4. `frontend/src/features/plugins/PluginPageHost.tsx` 对 iframe 页面没有 `allow-forms`；
   页面 CSP 也没有 `form-action`，但 sandbox 会先拦截。若以后想让插件页面自己填写 Key，
   需要宿主增加一个白名单桥接动作（例如 `save_secret`），而不是放宽 sandbox。

## 验证

在 `/Volumes/etx/coding/yanxu-story-plugs/commandcode_quota` 中：

- 单元测试：`pytest`（31 passed；覆盖四个接口、401、陈旧、重试/超时、快照重启、月窗口合成、
  状态、超额预警、页面转义、凭据 0600、打包校验）；
- `ruff check .` 通过；
- 真实宿主联调：`python scripts/integration_check.py --app /Volumes/etx/coding/yanxu-story`
  —— 宿主验签器接受签名包；`PluginProcess` 在 macOS sandbox 中启动插件进程，经
  `network` 权限访问本地桩服务；页面与 `/dashboard`、`/credentials` 均正常，Key 不出现在
  HTML 与快照中。
