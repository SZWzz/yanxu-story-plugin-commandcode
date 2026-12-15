# Changelog

## 0.2.0 — 2026-12-15

- 新增 `provider:read` 权限：优先通过宿主 `provider.credential` 复用作者在
  「模型与连接」里保存的 Command Code Key（`key_source=host`）；宿主未提供该方法时
  才回落到环境变量或私有 `credentials.json`。

## 0.1.0 — 2026-12-15

- 首次移植发布：Command Code 余额与 5 小时 / 每周 / 每月额度页面（工作区 iframe 页面）。
- 保留上游的四个接口并行读取、连接失败重试一次/超时不重试、6 小时陈旧回退、按 Key 指纹
  隔离快照、401 不掩盖、全失败可读原因、分层刷新（余额 3 分钟 / 其余 30 分钟）。
- 路由改为读缓存快照 + 后台刷新，适配宿主 15 秒路由上限。
- API Key 解析：`provider.credential` 宿主调用（未来）→ 环境变量 → 私有 `credentials.json`（0600）。
- 新增 `scripts/integration_check.py`：在真实宿主沙箱里验证页面、JSON 路由与密钥不外泄。
