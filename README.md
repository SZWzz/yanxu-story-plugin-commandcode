# Command Code Quota — a Yanxu Story plugin

把 [fuqiancheng/dsh-commandcode-quota](https://github.com/fuqiancheng/dsh-commandcode-quota)（DSH 的
Command Code 余额/额度面板）移植成 **Yanxu Story** 的插件之一。

打开 **设置**，在左侧设置分组里点 **Command Code 额度**，即可看到：

- 余额（本月剩余）与总消耗、Tokens、日均消耗、订阅信息；
- **5 小时 / 每周 / 每月** 三个额度窗口：已用 / 上限、剩余、进度条、重置倒计时；
- 状态（正常 / 余额偏低 / 额度耗尽）与「按当前日均约 N 天用完」的超额预警；
- 上游失败时回退到最近一次成功值并标注陈旧（stale）；HTTP 401 会直接清空旧值，绝不拿旧数据掩盖失效的 Key。

这是一个**只读**页面：只调用 Command Code 账户接口，不读取作品正文、故事库或笔记，
也不写任何作品数据。API Key 只保存在插件自己的私有目录（0600），不会返回给浏览器，
也不会进入项目数据库、备份或导出。

## 安装

在 **设置 → 插件 → 发现** 里选择官方插件 **Command Code Quota**，或在
**设置 → 插件 → 安装插件** 里选择发布包 `dist/commandcode_quota-0.3.2.yxplugin`。
安装后 **设置** 的侧栏分组里会出现独立的 **Command Code 额度** 页面，Agent 输入框下方出现一行
带空心闪电图标的额度读数（`5h 4% · 周 40% · 月 70%`），点击可打开额度弹窗；
「在 Agent 输入框下方显示额度」开关位于该页面内容下方。

权限：`log`、`network`、`provider:read`、`storage`、`ui:pages`。

## 配置 API Key

插件按以下顺序取 Key：

1. **宿主凭据接口** `provider.credential`（调用参数 `{"provider": "command-code"}`）——
   复用作者在「模型与连接」里保存的 Command Code Key（要求宿主支持 0.2.0 及以上的
   `provider:read` 权限）。成功时页面显示「来源：host」，不需要再写本地文件。
2. 环境变量 `COMMANDCODE_API_KEY`（或 `STORYIDE_COMMANDCODE_API_KEY`）。
3. 插件私有目录里的 `credentials.json`（0600）：

   ```bash
   # 以本机运行中的项目为例；实际路径见页面上的说明或 GET /api/plugins/commandcode_quota/credentials
   mkdir -p plugins/data/commandcode_quota/storage
   printf '%s\n' '{"api_key": "cc-…"}' > plugins/data/commandcode_quota/storage/credentials.json
   chmod 600 plugins/data/commandcode_quota/storage/credentials.json
   ```

   可选 `base_url` 字段可指向自建代理：

   ```json
   {"api_key": "cc-…", "base_url": "https://my-proxy.example"}
   ```

页面本体会说明当前是否已配置 Key 以及文件位置。也可以在已登录的会话里直接写：

```bash
curl -fsS -X POST http://127.0.0.1:8000/api/plugins/commandcode_quota/credentials \
  -H 'content-type: application/json' -d '{"api_key":"cc-…"}'
```

> 为什么不用页面里的输入框：宿主把插件页面放在 `<iframe sandbox="allow-scripts">` 里，
> 页面 CSP 是 `connect-src 'none'`（不能 fetch），sandbox 也没有 `allow-forms`（不能提交表单）。
> 页面只能做服务端渲染 + 导航刷新。

## HTTP 接口（宿主代理）

插件运行在宿主子进程里；以下路径都在 `/api/plugins/commandcode_quota/` 下，需要宿主登录态：

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/pages/overview/index.html` | 服务端渲染的额度页面（设置侧栏的「Command Code 额度」加载它） |
| GET | `/dock` | Agent 输入框下方的一行读数 `{"text", "tone", "enabled", "icon"}`（`composer.dock` 插槽） |
| GET | `/dashboard` | 聚合后的 JSON（余额、窗口、状态、错误/陈旧信息） |
| GET | `/dashboard?refresh=1` | 同上，并在后台立即发起一次刷新 |
| GET | `/credentials` | 是否已配置、来源（host/env/file）、凭据文件路径（**不返回 Key**） |
| POST | `/credentials` | `{"api_key": "…"}` 保存 Key 到私有目录（0600） |
| DELETE | `/credentials` | 清除 Key |

页面上的「立即刷新」链接等价于 `?refresh=1`。页面在没有数据、数据陈旧或有错误时
会更快地自动重载（15–60 秒；数据稳定后 5 分钟）。

## 与上游的差异

上游是 DSH 的插件（Node，客户端挂 composer dock 状态栏）；本插件是 Yanxu Story 的 Python
签名插件（`.yxplugin`，子进程 + 系统沙箱）：

| 上游 | 这里 |
|---|---|
| 输入框下方常驻一行读数 + 点击展开浮层 | `composer.dock` 插槽一行百分比读数（`GET /dock`，空心闪电图标）+ 点击打开额度页面弹窗 |
| 轮询由浏览器定时发起 | 浏览器只做服务端渲染页面 + 导航刷新；网络请求在插件进程的后台线程里做 |
| 请求在路由里同步完成 | 路由只读快照，后台刷新；超过 15 秒的路由上限也不会把上游慢请求变成超时 |
| `ctx.credentials` 凭据条目选择 | 宿主暂无凭据接口；改用 `provider.credential`（未来）/ 环境变量 / 私有 `credentials.json` |
| 六个进度色可切换并记忆在 localStorage | **未移植**（页面是 opaque origin，没有 localStorage；主题跟随宿主） |
| 输入框 dock 的显示/隐藏偏好 | 插件设置 `dock_enabled`（宿主把设置作为 `ctx.config` 传给 worker）；在额度页下方以开关显示，关闭后只保留完整页面 |
| 按凭据条目切换、`apiKeyEnv`/`fallbackEnv` | 单账号；Key 来源按上面的优先级解析 |

保留的核心语义：四个接口并行、连接错误重试一次而超时不重试、失败回退上一次成功值（6 小时）、
按 Key 指纹隔离快照、401 不掩盖、全失败时给出可读原因、分层刷新（余额 3 分钟 / 其余 30 分钟）。

更详细的分析见 [docs/porting-notes.md](docs/porting-notes.md)。

## 开发

```bash
python -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt
pytest
ruff check .
```

真实宿主联调（需要一份 Yanxu Story 检出；在 macOS/Linux 上用系统沙箱真正启动插件进程）：

```bash
python scripts/integration_check.py --app /path/to/yanxu-story
```

它会在本地起一个 Command Code 桩服务，验证：宿主验签器接受本仓库签出的包、`PluginProcess`
在沙箱里启动插件、页面与 JSON 路由可用、Key 不出现在页面与快照里。

## 打包与签名

```bash
python scripts/pack_plugin.py keygen --out keys/publisher.json
python scripts/pack_plugin.py pack . --key keys/publisher.json \
  --out dist/commandcode_quota-0.3.2.yxplugin
python scripts/pack_plugin.py inspect dist/commandcode_quota-0.3.2.yxplugin
```

私钥绝不能提交；发布 CI 通过 `PLUGIN_SIGNING_KEY` 签名。

## 许可

MIT（继承上游 dsh-commandcode-quota 的 MIT 许可，见 `LICENSE`）。
Yanxu Story 应用本身另行授权。
