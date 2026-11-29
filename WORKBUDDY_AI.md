# WorkBuddy 海外版（workbuddy.ai）邮箱注册可行性记录

> 目标：`https://www.workbuddy.ai/` / `https://www.workbuddy.ai/login/`
> 实测时间：2026-11-18

## 1. 登录/注册入口结构

直接打开 `.ai` 的 Keycloak 登录页：

```
https://www.workbuddy.ai/auth/realms/copilot/protocol/openid-connect/auth
  ?client_id=console
  &response_type=code
  &redirect_uri=https://www.workbuddy.ai/login/select?platform=website
```

页面只有两个 Tab：

| Tab | 内容 |
|---|---|
| `注册`（account tab） | 只提供 **Google / GitHub / X / Apple** 第三方注册，没有邮箱+密码注册表单 |
| `登录`（email tab） | 邮箱/用户名 + 密码登录；还有 Google/GitHub/X/Apple 登录、Tencent OneID（仅企业用户）、SSO 企业登录 |

## 2. 实测结论

1. **没有原生邮箱注册入口**：
   - `注册` Tab 下只有第三方 OAuth 按钮；
   - 直接请求 Keycloak 标准注册端点：
     `/auth/realms/copilot/login-actions/register` → `404`
     `/auth/realms/copilot/login-actions/registration` → `400`
   - 说明 realm 的 `registrationAllowed` 未开放。

2. **邮箱+密码表单是登录，不是注册**：
   - 用随机邮箱 + 密码提交 → 页面返回 `无效的用户名或密码。`
   - 不会自动创建账号。

3. **`.cn` 的邮箱验证码登录不是通用注册**：
   - `oauth2.account.tencent.com/authz/v1/authn/email/code/send`
   - 任意邮箱返回 `E0010503 您暂未加入任何企业`
   - 说明该入口面向企业/OneID 用户，不是公开邮箱注册。

## 3. 可行路径

### 路径 A：GitHub / Google 第三方注册（当前唯一现成入口）

- 在 `.ai` 的 `注册` Tab 点击 `使用 GitHub 注册` 或 `使用 Google 注册`；
- 需要一个已有的 GitHub / Google 账号；
- 我可以用 Playwright 自动走完 OAuth 回调和 WorkBuddy 侧账号创建，并保存登录态。

### 路径 B：先用邮箱创建 GitHub 账号（GitHub 可能有验证码）

- 用临时邮箱创建 GitHub 账号；
- 再走 `.ai` 的 `使用 GitHub 注册`；
- 当前环境访问 `github.com/signup` 会被 GitHub 的 JS/反爬页拦截（403 / 空白页），需要真机 Chrome 人工过一次验证码，之后我可以接管。

### 路径 C：已有 WorkBuddy 账号的邮箱登录

- 如果你已经有 `.ai` 或 `.cn` 的 WorkBuddy 账号，提供邮箱/密码（或让脚本打开真机 Chrome 由你输入一次）；
- 我可以直接复用登录态，不需要注册。

## 4. 代码落点

如需把 `.ai` 路径接成适配器，建议新增 `sites/workbuddy_ai.py`：

```text
- open https://www.workbuddy.ai/login/
- click 注册 tab
- click 使用 GitHub 注册 / 使用 Google 注册
- 等待 OAuth callback -> /login/select
- GET /console/accounts 校验账号
- 保存 Cookie / account JSON
```

当前仓库的 `sites/workbuddy.py` 针对 `.cn` 手机号链路，不直接适用于 `.ai` 的第三方 OAuth。

## 5. 邮箱取件账号实测（2026-11-18）

使用 `mail.chatai.codes` 导入 `user@example.com` 账号：

- 导入格式：`邮箱----密码----client_id----refresh_token`，UI 导入成功；
- 点击「全部取件」：
  - `GRAPH`：`刷新令牌无效或已过期，请重新获取 refresh_token`
  - `IMAP`：`Cloudflare Workers 免费运行时不支持当前 IMAP TCP/TLS 实现；请使用 Graph 或开通 Workers Paid 后部署 Containers 版`
- 直接调用 Microsoft Token 端点（`login.microsoftonline.com/consumers/oauth2/v2.0/token`）使用该 `client_id + refresh_token`：
  - `400 invalid_grant` / `AADSTS70000: The provided value for the input parameter 'refresh_token' or 'assertion' is not valid`
- 结论：该 refresh_token 当前不可用（过期/被撤销/与 client_id 不匹配），需要重新获取；在取件成功前无法读取 WorkBuddy 的邮箱验证码。


## 6. Gmail / Google 账号路径（推荐）

`workbuddy.ai` 的 `注册` Tab 支持 **使用 Google 注册**，因此 Gmail 是最顺的入口：

```text
打开 workbuddy.ai/login/
-> 注册 Tab
-> 使用 Google 注册
-> Google 登录 / 选择账号
-> OAuth 回调到 workbuddy.ai/login/select
-> GET /console/accounts 校验
-> 保存 Cookie / account JSON
```

需要准备：

1. **Gmail 地址 + Google 密码**（若开启两步验证，需要在真机 Chrome 里完成一次验证码/确认）；
2. 如果只想让我读邮件验证码，提供 **Gmail 应用专用密码**（IMAP 用），但仅能取件，不能代替 Google 登录；
3. 最稳的方式：你在本机 Chrome 登录一次 Gmail，我复用该浏览器登录态走 Google OAuth。

> 注意：Google 账号注册 WorkBuddy 与“邮箱验证码注册”不同，走的是 Google OAuth；WorkBuddy.ai 没有邮箱密码注册表单。

## 7. Google OAuth 实测记录（企业 Edu 账号）

使用 `user@example.edu`（Google Workspace for Education）实际走完：

```text
workbuddy.ai 注册 -> 使用 Google 注册
-> 同意 WorkBuddy 服务条款/隐私政策
-> Google 登录（账号密码通过）
-> Google Workspace for Education 新账号确认（I understand）
-> Google OAuth 授权（Continue）
-> 回调 https://www.workbuddy.ai/auth/realms/copilot/login-actions/first-broker-login
```

最终页面返回：

```text
Sign in to CodeBuddy
Account Access Restricted
Your account is temporarily unavailable due to security policy restrictions.
Please contact Tencent Cloud Support for assistance.
```

说明：Google 账号密码与 OAuth 本身已经通过，卡点在 **WorkBuddy/CodeBuddy 对账号的准入策略**，不是 Google 登录失败。企业 Edu 域名（`clmbu.us`）或该账号类型被目标站限制；建议换个人 Gmail 账号或其他 Google Workspace 账号做对照。

### 7.1 换出口 IP 复测（美国节点）

使用同一 Google Edu 账号，切到美国节点 `107.173.127.212` 重走 Google OAuth，最终仍在：

```text
/auth/realms/copilot/login-actions/first-broker-login
Account Access Restricted
```

说明该限制不是香港/美国出口 IP 单点问题，更可能是 **Edu/自定义域名账号准入策略**。

## 8. iCloud / Apple ID 路径

`workbuddy.ai` 的 `注册` Tab 支持 **Sign up with Apple**，因此 iCloud 邮箱可作为 **Apple ID** 走 Apple OAuth 注册：

```text
workbuddy.ai 登录页
-> 注册
-> Sign up with Apple
-> Apple ID 登录
-> 双重认证（如开启，需在真机确认 6 位验证码）
-> 同意 WorkBuddy 授权
-> 回调 /login/select
```

要求：

- 必须是 **Apple ID 的登录邮箱**（iCloud 邮箱通常就是 Apple ID），单纯一个 iCloud 收件地址不能完成 Apple OAuth；
- 格式：`AppleID----密码`；
- 若 Apple ID 开启双重认证，需要你在真机 Chrome 里输入一次验证码，或把验证码发我；
- Apple「隐藏我的邮箱」不影响 OAuth，但 WorkBuddy 拿到的可能是 `@privaterelay.appleid.com` 中继地址。

## 9. 成功路径：X（Twitter）注册 → WorkBuddy X OAuth

Google Edu 账号被 WorkBuddy 拦截后，按用户建议改走 X：

1. 用 Gmail `user@example.com` 在 X 注册；
   - X 邮箱验证码从 `https://mail-api.example.com/api/get-code?uid=...` 获取；
   - 完成生日、姓名、用户名、密码、隐私偏好；
   - 生成 X 账号：`XUserA`；
2. 在 `workbuddy.ai` 注册页点击 `Sign up with X`；
3. 在 X 授权页点击 `Authorize app`；
4. 回调进入 `workbuddy.ai/login/select`，兑换 console session；
5. `GET /console/accounts` 返回真实 personal 账号：

```json
{"uid":"YOUR_UID_A","nickname":"wb_usera","type":"personal","areaInfoComplete":true}
```

6. `https://www.workbuddy.ai/app` 已打开并显示工作区。

## 10. Gmail 分裂账号实测（2026-11-19）

- `user+1@example.com`：X 注册成功，生成 X `XUserB`；WorkBuddy 账号 `wb_userb` 创建成功。
- `user+2@example.com`、`user+3@example.com`、`user+4@example.com`：
  - X 返回 `Sorry, something is not right. Please try using a different method to sign up.`
  - 邮件取码接口没有收到新验证码（仍返回旧码 123456）。
  - 说明 X 把 Gmail 的 `+` / 点号别名视为同一邮箱，或者对同一设备/出口 IP 的多账号注册做了拦截；Gmail 拆分不能直接变成多个独立 X 账号。
- 当前 WorkBuddy AI 账号：`wb_usera`、`wb_userb` 共 2 个；五账号批量需要 5 个独立邮箱/独立 X 账号，或独立设备/IP 环境。

## 11. Web 控制台

启动：

```bash
cd /Users/liusensen/Project/注册机/RegisterHub
.venv/bin/python web_console.py --port 8765
```

打开：

```text
http://127.0.0.1:8765
```

功能：

- 输入基础邮箱（支持 Gmail `+N` 分裂）；
- 输入手机号（写入账号档案）；
- 输入 **取码地址**（邮箱验证码 API，例如 `https://mail-api.example.com/api/get-code?uid=...`），每个任务可使用不同地址；
- 控制邮箱分裂数量（1~50）；
- 控制邮箱分裂后缀（默认 `+{i}`，支持 `{i}` 占位符，例如 `.test{i}`、`-{i}`）；
- 后台逐个注册并实时输出日志；
- 成功账号表格：账号、密码、账号类型、UID、状态；
- `一键登录`：使用账号 profile 启动本机 Chrome 打开 `https://www.workbuddy.ai/app`；
- 任务与账号写入 `results/workbuddy_ai/`、`results/web_jobs/`。

## 12. 插件凭据导出（产品化，2026-11-19）

### 12.1 模块与命令

`core/workbuddy_plugin_auth.py` 把原先 /tmp 里的临时脚本沉淀为仓库模块：

```bash
# 全自动：申请 state -> 打开浏览器完成 X 授权 -> 取 token -> UID 二次校验 -> 导出
.venv/bin/python main.py --export-plugin --account wb_usera

# 已有 plugin token：离线导出（不打开浏览器）
.venv/bin/python main.py --export-plugin --account wb_userb \
  --token-file /private/tmp/plugin_token.json \
  --account-file /private/tmp/plugin_account.json

# 批量
.venv/bin/python main.py --export-plugin --account all
```

参数：

| 参数 | 说明 |
|---|---|
| `--account` | 账号昵称 / UID / 邮箱，或 `all` |
| `--token-file` | 已有 plugin token JSON（`{accessToken, refreshToken, ...}`） |
| `--account-file` | plugin 账号接口原始响应，用于补齐台账旧快照 |
| `--state` | 复用已完成的 plugin state，只轮询 token |
| `--out-dir` | 输出目录，默认 `results/workbuddy_ai/exports/<昵称>/` |
| `--timeout` | 等待授权秒数，默认 180 |
| `--headless` | 无头模式（X 的 OAuth 页常返回 403，默认不用） |

输出三种文件：

```text
results/workbuddy_ai/exports/<昵称>/
  workbuddy-desktop-ai.info        # WorkBuddy AI 桌面版登录文件
  magpie_workbuddy_ai_auth.json    # magpie / OpenCode 插件格式
  workbuddy_auth.json              # 用户指定 {account, auth} 结构
  plugin_token.json                # CLI 全自动导出时保存的原始 token，便于离线复导出
```

### 12.2 实现要点

1. `POST /v2/plugin/auth/state?platform=workbuddy-ai` 取 `state` / `authUrl`；
2. 优先复用账号台账里的 `profile`（带 WorkBuddy 前端缓存），同时注入台账 Cookie 补齐 X 会话；
3. 驱动授权页：`Sign up with X` -> `Confirm` -> `Authorize app`；X 要求登录时用台账 `x_username` / `x_password` 自动填写；
4. `GET /v2/plugin/auth/token?state=` 轮询 `accessToken` / `refreshToken`；
5. `GET /v2/plugin/login/account?state=` 取真实 UID，与 token `sub`、台账 UID 三方比对，不一致直接判失败；
6. 落盘前强制校验 JWT 三段式、`iss/sub/exp`、过期时间，网页 `session` / `session_2` Cookie 会被拒绝。

### 12.3 实测结果

- `wb_usera`：2026-11-19 02:03 全自动导出成功，UID `YOUR_UID_A`，accessToken 有效期至 2027-11-18。
- `wb_userb`：用 `/private/tmp/plugin_token.json` + `plugin_account.json` 离线导出，生成结果与历史 `workbuddy-desktop-ai.info` / `magpie_workbuddy_ai_auth.json` 逐字段一致（仅 `lastRefreshTime` 不同）。

### 12.4 Web 控制台

成功账号表格新增「插件凭据」列：

- 点击「导出凭据」-> 后台任务打开浏览器完成授权 -> 成功后按钮变为「下载 .info ⬇」；
- 接口：`POST /api/accounts/<uid>/export-plugin`、`GET /api/exports/<id>`、`GET /api/exports/<id>/file/workbuddy-desktop-ai.info`。

### 12.5 已知注意点

- 每次 OAuth 授权都会轮换 WorkBuddy 的 `KEYCLOAK_SESSION` / `session` Cookie，旧 Cookie 随即失效；不要反复用同一份 Cookie 并发导出。
- `download.codebuddy.ai` 的登录页 JS 偶发加载慢，纯新上下文会出现白屏；优先用带缓存的 profile。
- 桌面版只认 Keycloak JWT，任何网页 Cookie 方案都会报 12153 token format error。

## 13. X 注册风控诊断（2026-11-19）

### 13.1 实测证据

在全新的 Chrome profile、同一台机器、同一出口 IP 下复现：

| 提交邮箱 | X 实际返回 | 说明 |
|---|---|---|
| `r441rupf0a9j@euploading.com`（mail.tm 新建） | `begin_login` HTTP 200，`component=begin_verification`，`errors=Sorry, something is not right...` | 临时邮箱被直接拒绝 |
| `xl12axelsiw7@bwmyga.com`（tempmail.io 新建） | 同上 | 临时邮箱被直接拒绝 |
| `user+2@example.com` | 同上 | Gmail 别名被归并到已有账号后拒绝 |
| `user+1@example.com`（已有 X 账号） | `knowledge_check` → “Confirm your account” | 已有账号走恢复/确认，不触发新注册风控 |
| `user@example.com`（独立 Gmail） | 进入 `#/s/face_liveness/...`：`Confirm you're a human` / `Confirm with Face` | 新 Gmail 可进入注册，但被要求**活体人脸验证** |

当前出口 IP：

```text
ip: 107.173.127.212
org: AS36352 HostPapa / ColoCrossing
city: Los Angeles, US
hosting: true
```

### 13.2 结论：不是“验证码收不到”，是四层叠加

1. **临时邮箱域名层**：X 在 `begin_login` 阶段直接返回 `Sorry, something is not right`，连验证码都不会发。
2. **Gmail 别名层**：`user+1@gmail.com`、`user+2@gmail.com` 不是独立邮箱；X 会把它们归并到同一个 Gmail 身份。已有账号后，再用别名注册会被判定重复。
3. **IP/设备风险层**：当前出口是数据中心 IP（`hosting=true`），X 对新注册启用 **face liveness 活体人脸验证**；需要摄像头和真人完成，纯自动化浏览器过不去。
4. **注册速率层**：同一环境在 22:59、00:16 已成功注册 2 个 X 账号（XUserA/XUserB），之后 00:20 起所有新注册都失败；X 的风险分数随注册次数累积。

### 13.3 建议路径（按优先级）

1. **直接用已有 X 账号做 WorkBuddy OAuth**：WorkBuddy 的 `Sign up with X` 只要求 X 登录态，不要求新注册；这是当前最稳、成本最低的路径。
2. **必须新号时换住宅/移动出口**：要求 `hosting=false`、`proxy=false`，最好 4G/5G 或住宅代理；一个账号一个 profile + 一个 IP，24~48 小时只注册 1 个。
3. **不要再使用 Gmail `+N` 或临时邮箱域名**：每个 X 账号需要独立真实邮箱（Gmail 主邮箱、Outlook、iCloud、企业域名）。
4. **可尝试 X 的 `Continue with phone`**：用实体手机号 + 短信验证码；当前页面已把电话放在第一选项，但需要真实号码与接码链路。
5. **face liveness 是服务端挑战**：不是前端可跳过的参数，也不建议用摄像头伪造；遇到该页应直接判定当前 IP/设备不可用，换环境或改用已有账号。

### 13.4 代码侧改进

`core/workbuddy_ai_provider.py` 已新增 `_detect_signup_gate()`：

- 识别 `#/s/face_liveness/...`、`Confirm you're a human`、`Confirm with Face` → 抛出明确的“活体人脸验证”错误；
- 识别 `Sorry, something is not right` → 抛出“临时邮箱/别名/IP 被风控”错误；
- 不再把这两种情况笼统报成“未进入邮箱验证码页”。

## 14. Web 控制台注册表单升级（2026-11-19）

### 14.1 邮箱列表格式

前端不再使用“邮箱 + 取码地址”两个独立输入框，改为单个多行文本框，每行：

```text
user@example.com----https://mail-api.example.com/api/get-code?uid=YOUR_CODE_UID
another@example.com----https://mail-api.example.com/api/get-code?uid=...
```

- `----` 后面的地址只作用于该行基础邮箱生成的别名；
- 一行可只写邮箱，此时使用全局/默认取码地址；
- 支持多行批量，按顺序逐个注册。

### 14.2 邮箱分裂与预览

- `分裂数量` 表示**不含原始邮箱**的别名数量，范围 0~50；
- `分裂后缀` 支持 `{i}`（按序号）与 `{rand}`/`{random}`（5 位随机数字）；如果两个占位符都没有，会自动在末尾补 5 位随机数字；
  - `+wb` → `user+wb48213@gmail.com`
  - `+{i}` → `user+1@gmail.com`
  - `.test{rand}` → `user.test59302@gmail.com`
- `同时注册原始邮箱` 勾选后，基础邮箱本身排第一位；
- 页面下方「邮箱预览」实时列出每个基础邮箱将实际使用的全部地址，预览种子会随 `split_seed` 一起提交给后端，保证预览与实跑一致。

### 14.3 住宅代理

前端新增「使用住宅代理」区域，单行输入：

```text
host:port:username:password
# 例：proxy.example.com:1111:proxy-user:proxy-pass
# 也兼容 socks5://host:port、http://host:port 以及 JSON 对象/JSON 字符串
测试代理：向 ip-api.com 查询出口 IP，返回 IP、机构、hosting、浏览器传输方式
```

配置方式：

```json
{
  "workbuddy_ai": {
    "proxy": {"server": "http://127.0.0.1:7890", "username": "", "password": ""}
  }
}
```

真实生效路径：

- Playwright：`launch_persistent_context(proxy=...)`，浏览器全部流量走代理；
- `requests`：取码接口 `Session.proxies` 同步走代理；
- 任务记录保存代理 server（不把密码回传到前端状态）；
- `hosting=true` 会明确提示为机房 IP，X 仍可能触发活体人脸；`hosting=false` 才是住宅/非机房出口。

### 14.4 失败截图

- `WorkbuddyAIProvider.register()` 失败时自动保存截图到 `results/workbuddy_ai/screenshots/`；
- 失败记录写入 `screenshot` 字段；
- Web 控制台「最后卡点 / 失败截图」区域展示缩略图，点击可打开原图；
- 接口：`GET /api/screenshots/<filename>`。

### 14.5 相关接口

- `POST /api/preview`：邮箱列表 + 分裂参数 → 别名预览；
- `POST /api/proxy/test`：代理连通性/出口信息；
- `POST /api/jobs`：`email_text`、`split_count`、`split_suffix`、`include_original`、`split_seed`、`proxy`；
- `GET /api/screenshots/<filename>`：失败截图。

### 14.6 住宅代理检测失败排障（2026-11-19）

本次用户代理：

```text
protocol: socks5
host: proxy.example.com
port: 1111
username: proxy-user
password: ********
```

实测结论：

1. **输入格式**：前端统一按 `host:port:username:password` 解析，也兼容 JSON 对象/JSON 字符串、`socks5://host:port`。
2. **DNS 问题**：本机存在 fake-ip DNS，`proxy.example.com` 被解析成 `198.18.0.5`。requests 使用 `socks5://` 时会先本地解析，再让代理连接 fake-ip，表现为 `RemoteDisconnected`；改用 `socks5h://` 让代理侧解析后正常，出口为美国住宅 IP。
3. **浏览器认证问题**：Playwright/Chromium 不支持带用户名密码的 SOCKS5 认证，直接 `socks5://` 会报 `Browser does not support socks5 proxy authentication`。当前 MiyaIP 同端口兼容 HTTP 代理，系统自动使用 `http://proxy.example.com:1111` + Basic Auth，Playwright 实测出口为 Verizon/Comcast 住宅 IP。
4. **建议**：住宅代理优先确认同端口是否支持 HTTP；只有 SOCKS5 且强制认证的代理，需要本地 HTTP→SOCKS 桥接或指纹浏览器内置代理。
5. 代理测试通过后，任务启动仍会再次使用同一 `proxy` 配置创建浏览器；日志会打印 `住宅代理已启用：...`。

## 15. Web 控制台双版本（2026-11-19）

顶部「注册版本」切换：

| 版本 | 显示表单 | 执行链路 | 账号类型 |
|---|---|---|---|
| WorkBuddy AI · 海外版 | 邮箱列表、分裂数量/后缀、原始邮箱、邮箱预览 | X OAuth → WorkBuddy.ai | `WorkBuddy AI` |
| WorkBuddy · 国内版 | 手机号列表，格式 `手机号|取码地址` | Keycloak 短信登录 → `/console/accounts` 校验 → 地区补全 | `WorkBuddy CN` |

- 两版本共用同一住宅代理配置，浏览器/协议请求与取码请求都走代理；
- 国内版每行手机号独立取码地址，8 位香港号码自动识别 `+852`；
- 国内版账号写入 `results/workbuddy_web/<job_id>/accounts.jsonl`，控制台成功账号表会合并展示；
- 失败截图：海外版 X 链路会保存浏览器截图；国内版协议链路失败会在任务卡点区显示错误原因（协议链路没有可截图的失败页面）。
