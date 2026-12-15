# 宿主补丁草案：`provider.credential` 宿主调用

**状态：已应用到 Yanxu Story（2026-12-15）。** `yanxu-plugin-sdk` 0.2.0 加入了
`provider:read`；应用侧 `backend/plugin_story_api.py` 新增 `provider.credential` 宿主调用，
只允许 `command-code`；安装审阅界面把它标成「读取模型供应商密钥」。下面的草案保留作为
实现记录与回滚/移植参考。

插件侧实现（0.2.0）：

```python
# plugin/main.py
result = self.host.call("provider.credential", {"provider": "command-code"})
# 期望返回：{"provider": "command-code", "configured": True, "api_key": "..."}
# 或：      {"provider": "command-code", "configured": False}
```

现在宿主对未知方法返回 `unknown_host_method`，插件捕获后把该能力记为不可用（每个进程只探测一次），
继续走环境变量/文件。

## 需要改的仓库

### 1. `yanxu-plugin-sdk`（新权限名）

`yanxu_plugin_sdk/package.py`：

```python
ALLOWED_PERMISSIONS = frozenset({
    ...,
    "provider:read",   # may read a provider API key through the host API
})
```

需要发 0.2.0；Yanxu Story 里 `scripts/plugin_sdk_artifact_pins.py`、`vendor/plugin-sdk/`、
`requirements.txt`、`pyproject.toml` 的版本与摘要随之更新。市场服务端也用这个 SDK 验签，
需同步升级——否则新权限的包会被市场侧拒绝。

### 2. `backend/plugin_story_api.py`（宿主方法）

```python
PROVIDER_CREDENTIAL_PROVIDER = "command-code"


class PluginStoryApi:
    def call(self, *, plugin_id, permissions, project_id, name, arguments):
        ...
        if name == "provider.credential":
            if "provider:read" not in permissions:
                raise PluginToolError("permission_denied", "插件没有 provider:read 权限")
            return self._provider_credential(arguments)

    def _provider_credential(self, arguments: dict[str, Any]) -> dict[str, Any]:
        from .provider_credentials import get_provider_api_key, normalize_provider_name

        provider = normalize_provider_name(arguments.get("provider"))
        if provider != PROVIDER_CREDENTIAL_PROVIDER:
            # 只开放 Command Code：插件平台不需要变成通用密钥查询口。
            raise PluginToolError("invalid_arguments", f"不支持的 provider：{provider!r}")
        key = get_provider_api_key(provider)
        # 只进插件子进程的 JSON-RPC 应答，绝不进 HTTP 响应或日志。
        return {"provider": provider, "configured": bool(key), "api_key": key}
```

同时把 `provider.credential` 写进 `docs/PLUGINS.md` 的权限表：

| 权限 | 含义 |
|---|---|
| `provider:read` | 允许通过宿主 API 读取指定（目前仅 `command-code`）模型供应商的 API Key |

### 3. 前端权限标签

`frontend/src/features/settings/PluginsSettingsPanel.tsx` 的 `PERMISSION_LABELS` 增加：

```ts
'provider:read': '读取模型供应商密钥',
```

### 4. 需要一起考虑的加固

- 该权限返回的是**明文 Key**。安装审阅界面必须明确显示这一行（上面的标签就是为此）。
- 只在宿主侧按 provider 白名单放行，不接受任意 provider 或凭据条目名。
- 不要在日志、`/api/plugins/...` 响应或错误信息里回显 `api_key`。
- 旧版本 SDK 会以 `unknown_permission` 拒绝带 `provider:read` 的包；这是预期的，说明宿主
  太旧。插件的 `marketplace.min_app_version` 在采用该权限时应上调。
- 最小测试：`tests/test_plugin_story_api.py` 增加三条——无权限被拒、未知 provider 被拒、
  已配置 Key 时返回且不出现在 HTTP 层。

## 完成后的插件行为

插件每次启动/刷新先走 `provider.credential`，命中时 `key_source` 为 `host`，页面和
`/credentials` 都会显示「来源：host」，不再需要手写 `credentials.json`。
