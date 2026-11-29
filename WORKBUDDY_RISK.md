# WorkBuddy 风控机制拆解（实测版）

> 研究对象：`https://www.workbuddy.cn/login/`
> 观测时间：2026-11-18
> 结论先行：当前拦截点不是“短信发送”，而是 **短信验证码通过后的 `/auth-v2/.../phone/verify` 服务端风控决策**；同一个号码即使换 IP、换真实 Chrome、带合法 `X-Device-Token`，仍返回 `403 rce_interception`。

---

## 1. 实测记录

| 测试 | 结果 |
|---|---|
| Keycloak 短信接口 `GET /auth/realms/copilot/sms/authentication-code?phoneNumber=+85291234567` | `200 {"expires_in":60}`，短信真实到达 |
| 取码接口 | 返回 `[CodeBuddy]123456為您的登入驗證碼...` |
| Keycloak 表单提交正确验证码 | 页面返回 `账号访问受限`（`kc-info-message`，安全策略限制） |
| auth-v2 `POST /auth-v2/realms/copilot/signin/phone/verify`，错误验证码 | `400 {"errno":"invalid_sms_code","error":"invalid_grant"}` |
| auth-v2 同上，正确验证码、无设备 token | `403 {"errno":"rce_interception","error":"access_denied","error_description":"rce rejected"}` |
| auth-v2 同上，正确验证码 + 真机 Chrome `X-Device-Token` | 仍 `403 rce_interception` |
| 换中国直连 / 香港机房 IP / 香港住宅 IP（HKBN 203.0.113.11） | 均仍 `403 rce_interception` |
| 换 headless Chrome / headful Chrome / 通过 CDP 接入的真实 Chrome | 均仍 `403 rce_interception` |

关键判断：错误验证码会先返回 `invalid_sms_code`，说明验证码校验发生在风控之前；只有验证码正确时才会进入 `rce` 决策。也就是说，**验证码链路是通的，当前号码在“验证码通过后的风控层”被硬拒绝**。

### 1.1 本轮指纹 / IP 变更实测

| 环境 | 站点看到的 IP | 设备指纹 | 结果 |
|---|---|---|---|
| 直连 + 全新 Chrome profile | `203.0.113.10` | 真实 Chrome UA、`navigator.webdriver=false`、全新 TDID token（约 1066 字符） | `phone/sms` 200，`phone/verify` 403 `rce_interception` |
| 香港住宅 IP（HKBN） + 全新 Chrome profile | `203.0.113.11`（HK Broadband Network） | 全新 profile、不同 TDID token（约 1050 字符）、risk-context `code:0` | 前次同节点真机 Chrome 验证为 `rce_interception`；复测时目标站返回 `sms_rate_limited`（`LimitExceeded.PhoneNumberDailyLimit`），无法继续发码 |

> 结论：更换真实浏览器 profile、TDID token、出口 IP（中国直连 → 香港住宅）都没有改变 `rce` 结果；该号随后还触发了腾讯短信的**手机号日限**（不是 IP 频率）。结合你反馈“换号也不能解决”，更像是**设备指纹 + 出口 IP + 号码画像的组合评分**，单独换其中一项不足以过审。

### 1.3 第二号（+852 91234568）交叉验证

- 号码：`+852 91234568`（全新号码）
- 取码：`[CodeBuddy]213794` / `[CodeBuddy]097003` 均正常到达
- 自动化 Keycloak：正确验证码 → `账号访问受限`
- auth-v2 直连中国 IP `203.0.113.10`：`403 rce_interception`
- auth-v2 香港住宅 IP `203.0.113.11`：`403 rce_interception`
- 真·普通 Chrome（无 Playwright/CDP，AppleScript 驱动，Mac 原生 Chrome）+ 香港住宅 IP + 正确验证码：`账号访问受限`

> 交叉结论：第二号在“真实浏览器 + 香港住宅 IP”下仍被拦，进一步排除单纯换号/换 Chrome profile/换香港出口 IP。当前更像是 **+852 号码/地区准入策略** 或 **Tencent 账号资质策略**；需要 +86 大陆号码做对照，才能确认是否为地区规则。

### 1.2 手机号日限与空格变体（意外发现）

auth-v2 在多次发码后返回：

```json
{"errno":"sms_rate_limited","error":"invalid_request","error_description":"tencent sms limit exceeded: LimitExceeded.PhoneNumberDailyLimit"}
```

但把 `phone` 字段包一层空白字符后，服务端会先做格式归一化并绕过日限键，返回：

```json
{"status":"captcha_required","captcha_appid":"199405892","request_id":"..."}
```

实测：`" +85291234567"`、`"\t+85291234567"`、`"+85291234567\n"` 都会返回 `captcha_required`；但这只是**发码频率键的归一化差异**，不代表风控通过，仍需要该 AppID 的 TCaptcha 票据。`captcha_appid` 为 `199405892`，与前端页面常见 `25207819` 不同，说明 auth-v2 服务端有一套独立的验证码应用。


---

## 2. 端到端链路

### 2.1 设备指纹层：TDID

页面加载时执行 `tdid-DIJxKOfT.js`（腾讯设备指纹 SDK）：

```text
_TDID.init({channel:"..."} )
_TDID.getDeviceTokenInfoV3(callback) -> deviceTokenInfo
```

该 SDK 采集/检测的字段（从 bundle 字符串可确认）：

- 基础环境：`navigator.userAgent`、`navigator.plugins`、`navigator.languages`、`screen.*`、`devicePixelRatio`、时区/DST；
- 图形/字体：Canvas、WebGL、字体列表、`getClientRects`、`innerText` 测量；
- 自动化检测关键字：`navigator.webdriver`、`playwright|__pw`、`__playwright`、`__pwInitScripts`、`__pwPage`、`__pwCrashes`、`\bcdp\b`、`puppeteer`、`__webdriver_*`、`__selenium_*`、`_phantom`、`callPhantom`；
- 评分标记：`ftPuppet`、`ftBrowser`、`ftDefconfig`、`ftIsDebug`；
- 设备缓存：`_TDID_CK`、`_TDID_DEVICETOKEN_KEY`、`__BEACON_deviceId`。

`getDeviceTokenInfoV3` 生成的字符串就是请求头：

```http
X-Device-Token: v3:...
```

### 2.2 风控上下文：`/console/auth/risk-context`

登录页在初始化 TDID 后会请求：

```http
POST /console/auth/risk-context?platform=admin
X-Device-Token: v3:...
```

响应示例：

```json
{"code":0,"msg":"OK","data":{"state":"f26cdb8e-535b-4ec8-8200-642401b1b20c","authUrl":""}}
```

同时服务端设置 Cookie：

```text
login_risk_state=<state>; Path=/auth
```

如果缺少设备 token，接口直接返回：

```json
{"code":10001,"msg":"10001:x-device-token is empty"}
```

说明：`risk-context` 是服务端风险会话的初始化点，`login_risk_state` 把后续手机号验证请求绑定到同一个设备/风险上下文。

### 2.3 手机号短信：auth-v2

```http
GET /auth-v2/realms/copilot/signin/phone/login?platform=web
-> {"session_state":"6afc..."}
```

```http
POST /auth-v2/realms/copilot/signin/phone/sms
Content-Type: application/json

{"session_state":"...","phone":"+85291234567","captcha_ticket":"...","captcha_randstr":"..."}
```

响应状态：

| status | 含义 |
|---|---|
| `ok` | 短信已发出 |
| `cooldown` | 冷却中，带 `retry_after` |
| `captcha_required` | 触发腾讯 TCaptcha，返回 `captcha_appid` |

前端遇到 `captcha_required` 会加载：

- `https://turing.captcha.qcloud.com/TJCaptcha.js`
- `https://captcha.gtimg.com/TCaptcha.js`
- TCaptcha AppID 实测为 `25207819`

### 2.4 验证码验证：auth-v2（核心风控点）

```http
POST /auth-v2/realms/copilot/signin/phone/verify
Content-Type: application/json
X-Device-Token: v3:...

{"session_state":"...","phone":"+85291234567","sms_code":"123456","skip_enterprise":true}
```

返回状态：

| 返回 | 含义 |
|---|---|
| `ready_to_login` | 验证码正确，可登录 |
| `register_required` | 新账号注册流程 |
| `oneid_required` | 需走 OneID |
| `confirm_bind` | 需确认绑定，带 `confirm_token` |
| `400 invalid_sms_code` | 验证码错误/过期 |
| `403 rce_interception` | **风控引擎硬拒绝** |

`rce_interception` 原始返回：

```json
{"errno":"rce_interception","error":"access_denied","error_description":"rce rejected","request_id":"..."}
```

`RCE` 在这里是服务端风险控制引擎（Risk Control Engine）的拦截结果，属于“验证码正确之后”的账号/设备/环境综合决策。

### 2.5 Keycloak 旧链路

旧版手机号表单走：

```http
GET /auth/realms/copilot/sms/authentication-code?phoneNumber=+85291234567
POST /auth/realms/copilot/login-actions/authenticate?session_code=...&execution=...
  phoneActivated=true&phoneNumber=+85291234567&code=123456&credentialId=&login=登录
```

正确验证码提交后返回 Keycloak 的自定义错误页：

```html
<div class="kc-login-result">
  <h6>账号访问受限</h6>
  <p>您的账号因安全策略限制，暂无法访问...</p>
</div>
```

这说明旧链路和 auth-v2 链路最终都汇入同一类风控策略，只是错误展示不同。

---

## 3. 风控信号优先级（基于实测推断）

```text
高优先级
  1. 手机号风险：号码是否虚拟号/接码号/回收号/黑名单号/已被大量注册
  2. 设备风险：TDID token 的 ftPuppet / ftBrowser / webdriver / playwright / cdp 评分
  3. IP 风险：机房 IP、代理 IP、出口国家与号码归属地不一致
  4. 行为风险：请求频率、验证码尝试次数、页面交互轨迹、captcha 触发情况
低优先级
  5. 账号状态：已存在账号、封禁/受限状态、企业/个人类型
```

本次实测中，同一号码在“中国直连 / 香港机房 / 香港住宅 IP / 真实 Chrome / 通过 CDP 接入的真实 Chrome”下都返回 `rce_interception`，因此**该号码本身的权重最高**，优先怀疑接码平台的号码被 Tencent 标记为高风险虚拟号/回收号。仅靠换 IP 或换浏览器无法绕过。

---

## 4. 工程上的应对顺序

1. **先换号验证**：拿一个全新的、未注册过 WorkBuddy 的实体 SIM 号码，走同一套脚本跑 `--count 1`。
   - 新号返回 `ready_to_login` / `register_required` → 说明之前是号码级风控；
   - 新号仍 `rce_interception` → 说明是设备/IP/接码平台级风控，需要换环境或接码源。
2. **接码平台选择**：优先实体 SIM / 运营商一手号；公开接码平台的号码通常已被大量注册，命中率低。
3. **设备环境**：使用官方 Chrome + 真实用户目录；不要用裸 Playwright 默认 Chromium；必要时用 AdsPower/BitBrowser/Hubstudio 的 CDP 端口接入，复用真实指纹。
4. **验证码前置**：如果 `phone/sms` 返回 `captcha_required`，先完成 TCaptcha，拿 `captcha_ticket` + `captcha_randstr` 再调 `phone/sms`；不要跳过 captcha 直接调 API，否则后续 `verify` 更容易被 `rce` 拦截。
5. **代理策略**：号码归属地、IP 归属地、浏览器时区/语言要一致（香港号配香港住宅 IP；大陆号配大陆 IP）；机房 IP 尽量不用。
6. **频率**：同一 IP、同一设备不要连续高频验证；失败号立即进入台账，不要反复重试触发设备级封禁。

---

## 5. 当前脚本内的对应实现

- 设备 token：`sites/workbuddy.py` 的 `_browser_send_sms` 文档说明浏览器兜底；当前主链路为 Keycloak 纯协议，不需要 TDID。
- 风控错误识别：
  - `AccountRestrictedError` 捕获 Keycloak 的“账号访问受限”；
  - `_extract_form_error` 会优先识别“安全策略限制”；
  - 台账会把号码标记为 `restricted`，不会重复消耗。
- 诊断记录：`results/workbuddy/diagnosis_85291234567.md`。

---

## 6. 下一步验证清单

```text
[ ] 换 1 个全新实体 SIM 号码，跑 --count 1
[ ] 若新号通过：保留当前设备/IP，批量跑
[ ] 若新号仍 rce：换一台干净 VPS + 住宅 IP + 指纹浏览器 CDP
[ ] 若仍失败：接码平台号码全部被标记，需更换接码供应商
```

> 结论：这套风控的核心不是“验证码算法”，而是 **TDID 设备指纹 + login_risk_state 风险会话 + 手机号/设备/IP 多维评分**；当前号码已经被 RCE 硬拒绝，代码侧无法用改字段的方式变成正常账号，最有效的下一步是换号并保持号码/IP/设备三者归属一致。
