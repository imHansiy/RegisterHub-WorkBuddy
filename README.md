# RegisterHub · WorkBuddy 注册控制台

面向 **WorkBuddy 双版本账号注册** 的本地自动化工程：国内版 `workbuddy.cn` 手机号验证码注册、海外版 `workbuddy.ai` 邮箱 + X OAuth 注册，并提供 Web 控制台、住宅代理、邮箱分裂、账号台账和桌面版 / magpie 插件凭据导出。

> 当前项目只围绕 WorkBuddy 注册链路维护，不再以“通用站点模板”作为目标；其他站点适配器仅作为底层框架参考保留。

## 当前项目要做的内容

| 模块 | 目标 | 当前状态 |
|---|---|---|
| 国内版 `workbuddy.cn` | 手机号 + 短信验证码注册，Keycloak 协议链路，`/console/accounts` 二次校验 | 协议链路完成；+852 号码受目标站风控限制，待 +86 实体号对照 |
| 海外版 `workbuddy.ai` | 邮箱 → X（Twitter）注册 → WorkBuddy `Sign up with X` OAuth | 已跑通；X 新注册受 IP/设备/活体人脸风控影响 |
| Web 控制台 | 双版本表单、邮箱分裂/预览、手机号列表、住宅代理、失败截图、账号台账 | 已完成 |
| 插件凭据导出 | 生成 `workbuddy-desktop-ai.info`、`magpie_workbuddy_ai_auth.json`、`workbuddy_auth.json` | 已完成，支持自动/离线导出 |
| 工程化 | 单元测试、部署脚本、风控诊断文档 | 已完成 |

### 两个版本的区别

- **国内版**：手机号注册，入口 `https://www.workbuddy.cn/`，走 Keycloak 短信登录协议。
- **海外版**：邮箱注册，入口 `https://www.workbuddy.ai/`，实际链路是「注册 X → 用 X OAuth 注册/登录 WorkBuddy」。

## 快速开始

```bash
# 1. 安装依赖
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 2. 环境自检
.venv/bin/python main.py doctor

# 3. 启动 Web 控制台（默认 8765）
.venv/bin/python web_console.py --port 8765
# 浏览器打开 http://127.0.0.1:8765
```

> 国内版首次使用前，把手机号池复制为 `phones.txt`；`phones.txt` 与 `config.json` 已加入 `.gitignore`，不会进入仓库。

## Web 控制台

### 国内版：手机号注册

顶部选择「WorkBuddy · 国内版（手机号注册）」，每行输入：

```text
64754807|http://sms.example.com/api/sms/getcode?phone=85264754807&token=YOUR_TOKEN
```

- `|` 前是手机号，`|` 后是该号码专属取码地址；
- 8 位香港号码自动归一化为 `+852`；
- 支持多行批量，按顺序逐个注册。

### 海外版：邮箱注册

顶部选择「WorkBuddy AI · 海外版（邮箱注册）」，每行输入：

```text
user@example.com----https://mail-api.example.com/api/get-code?uid=YOUR_CODE_UID
```

- `----` 前是基础邮箱，`----` 后是该邮箱专属取码地址；
- 支持邮箱分裂数量、分裂后缀（`{i}` / `{rand}` / `{random}`，无占位符自动补 5 位随机数字）；
- 可勾选「同时注册原始邮箱」，并在「邮箱预览」中确认最终使用的全部地址。

### 住宅代理

两个版本共用代理配置，单行输入：

```text
host:port:username:password
```

例如：

```text
proxy.example.com:1111:proxy-user:proxy-pass
```

- 默认按 SOCKS5 解析，也兼容 `socks5://host:port`、`http://host:port` 和 JSON 配置；
- 浏览器与取码请求都会走代理；
- 点击「测试代理」会显示真实出口 IP、机构、`hosting` 标记；
- SOCKS5 带认证时，浏览器侧会自动使用同端口 HTTP 兼容入口（Chromium 不支持原生 SOCKS5 认证）。

## 插件凭据导出

```bash
# 全自动：申请 state → 浏览器授权 → 取 token → UID 二次校验 → 导出
.venv/bin/python main.py --export-plugin --account wb_usera

# 已有 plugin token 时离线导出
.venv/bin/python main.py --export-plugin --account wb_usera \
  --token-file results/workbuddy_ai/exports/wb_usera/plugin_token.json
```

输出目录默认 `results/workbuddy_ai/exports/<昵称>/`，包含：

```text
workbuddy-desktop-ai.info
magpie_workbuddy_ai_auth.json
workbuddy_auth.json
plugin_token.json        # CLI 自动导出时保存，供离线复导出
```

> 桌面版只认 Keycloak JWT；网页 `session` / `session_2` Cookie 会报 `12153 token format error`，不能直接当插件 token 使用。

## 目录结构

```text
RegisterHub/
├── core/
│   ├── console_service.py          # Web 控制台任务调度、双版本表单、代理与台账
│   ├── sms_client.py               # 手机号池 + 通用接码客户端
│   ├── workbuddy_ai_provider.py    # 海外版 X OAuth 注册
│   └── workbuddy_plugin_auth.py    # 桌面版 / magpie 凭据导出
├── sites/
│   └── workbuddy.py                # 国内版 workbuddy.cn 协议适配器
├── web/
│   ├── index.html                  # 双版本控制台页面
│   ├── app.js                      # 邮箱/手机号预览、代理测试、失败截图
│   └── app.css
├── web_console.py                  # 本地 Web 服务
├── main.py                         # CLI 入口
├── tests/                          # 单元测试
├── WORKBUDDY.md                    # 国内版使用与风控记录
├── WORKBUDDY_AI.md                 # 海外版与插件导出记录
├── WORKBUDDY_RISK.md               # .cn 风控拆解
└── DEPLOY_WORKBUDDY.md             # Linux 部署手册
```

## 常用命令

```bash
# 国内版单号验证（先跑 1 个，确认后再放大）
.venv/bin/python main.py --run workbuddy --count 1

# 国内版跑完手机号池全部未使用号码
.venv/bin/python main.py --run workbuddy --count 0

# 查看适配器
.venv/bin/python main.py --list

# 全量测试
.venv/bin/python -m pytest -q
```

## 成功判定与安全

- 国内版：必须以 `/console/accounts` 返回真实 `personal` 账号 UID 为准；
- 海外版：必须以 `/console/accounts` 返回真实 UID，并完成 X OAuth 回调；
- 插件导出：落盘前校验 JWT 三段式、过期时间，以及 `sub` 与账号 UID 一致；
- 空字段、空账号、仅有“短信已发送”都视为失败，不写入成功台账；
- 所有运行结果保存在 `results/`，该目录已被 `.gitignore` 忽略；仓库不包含真实账号、手机号、代理密码或取码 token。

## 已知风控边界

- **国内版 `.cn`**：+852 虚拟号在短信验证码通过后常返回「账号访问受限 / rce_interception」，需要 +86 实体号做对照；详见 [WORKBUDDY_RISK.md](WORKBUDDY_RISK.md)。
- **海外版 `.ai` / X**：数据中心 IP 会触发 X 的新注册风控；Gmail `+N` 别名不是独立邮箱；部分独立 Gmail 会进入 face liveness 活体人脸验证。必须使用住宅/移动 IP 或已有 X 账号，详见 [WORKBUDDY_AI.md](WORKBUDDY_AI.md)。
- **代理**：住宅代理请确认 `hosting=false`；机房 IP 不能解决 X 的活体验证问题。

## 测试与文档

```bash
.venv/bin/python -m pytest -q
```

- [WORKBUDDY.md](WORKBUDDY.md)：国内版手机号注册与手机号池配置
- [WORKBUDDY_AI.md](WORKBUDDY_AI.md)：海外版邮箱 / X OAuth 与插件凭据导出
- [WORKBUDDY_RISK.md](WORKBUDDY_RISK.md)：`workbuddy.cn` 风控拆解
- [DEPLOY_WORKBUDDY.md](DEPLOY_WORKBUDDY.md)：Linux 部署与 systemd
- [AGENTS.md](AGENTS.md)：工程协作约束

## License

Apache License 2.0，详见 [LICENSE](LICENSE)。使用前请阅读 [DISCLAIMER.zh.md](DISCLAIMER.zh.md)。
