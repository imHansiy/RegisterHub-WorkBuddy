# WorkBuddy（workbuddy.cn）手机号批量注册适配器

> 适配器：`sites/workbuddy.py` ｜ 接码/号码池：`core/sms_client.py` ｜ 部署手册：[DEPLOY_WORKBUDDY.md](DEPLOY_WORKBUDDY.md) ｜ 风控拆解：[WORKBUDDY_RISK.md](WORKBUDDY_RISK.md) ｜ 海外版邮箱调研：[WORKBUDDY_AI.md](WORKBUDDY_AI.md)
> 目标站：腾讯云 CodeBuddy 推出的 AI Agent 办公工具 WorkBuddy（`https://www.workbuddy.cn`）

## 1. 已打通的链路

站点登录采用 Keycloak 手机号验证码体系，协议链路如下（纯 HTTP，单号 2~4 秒）：

| 步骤 | 方法 | 地址 | 说明 |
|---|---|---|---|
| 1 | GET | `/auth/realms/copilot/protocol/openid-connect/auth` | 建立 `AUTH_SESSION_ID` / `KC_RESTART` 会话，解析登录表单 action |
| 2 | GET | `/auth/realms/copilot/sms/authentication-code?phoneNumber=+8613800138000` | 发送 6 位短信验证码 |
| 3 | — | 用户接码接口 | 轮询取回验证码（见第 2 节配置） |
| 4 | POST | `/auth/realms/copilot/login-actions/authenticate?...` | 提交 `phoneActivated=true`、`phoneNumber`、`code` |
| 5 | GET | `/console/accounts` | 二次校验登录态，读取 `personal` 账号 UID |
| 6 | POST | `/console/login/account` | 新号补全国家/地区（`areaInfoComplete`） |
| 7 | GET/POST | `/auth/realms/copilot/overseas/user/register` + `/billing/ide/trial` | 云账号注册与试用额度领取（best-effort） |
| 8 | — | `results/workbuddy/accounts.jsonl` | 落盘手机号 / UID / Cookie / 原始账号 JSON |

首次手机号验证码登录即完成账号创建；若账号已存在则直接登录，不会重复建号。

## 2. 配置手机号池与接码接口

复制 `phones.example.txt` 为 `phones.txt`，支持两种格式：

```text
# 格式 1：手机号|该号码专属取码地址（优先使用，适配“一号一码”平台）
91234567|http://217api.com:9900/api/sms/getcode?phone=85291234567&token=YOUR_TOKEN

# 格式 2：手机号|备注（取码地址用 config.json 的全局 sms_api）
13800138000|批次A-01
+85291234567|香港号
```

> 8 位香港号码会从同一行的取码 URL 中自动识别 `phone=852...`，归一化为 `+852...`。

编辑 `config.json` 的 `workbuddy.sms_api`，把 `SMS_HOST` 换成你的接码地址。支持三类返回：

```jsonc
// A. JSON：{"code":0,"data":{"code":"123456"}}
{
  "url": "http://SMS_HOST/api/getcode?phone={phone}",
  "method": "GET",
  "json_path": "data.code",
  "code_regex": "(?<!\\d)(\\d{6})(?!\\d)",
  "interval": 3,
  "timeout": 150
}

// B. JSON 列表：{"data":[{"mobile":"138...","content":"验证码 123456","create_time":"..."}]}
{
  "url": "http://SMS_HOST/api/sms/list?phone={phone}",
  "json_path": "data",
  "code_regex": "(?<!\\d)(\\d{6})(?!\\d)"
}

// C. 纯文本：直接返回整页短信内容
{
  "url": "http://SMS_HOST/api/latest?mobile={phone}",
  "method": "GET",
  "code_regex": "(?<!\\d)(\\d{6})(?!\\d)"
}
```

URL 占位符：`{phone}`（带 `+`）、`{phone_digits}`（含国家码纯数字）、`{phone_local}`（不含国家码）、`{phone_e164}`。
POST 接口可用 `"json": {"mobile": "{phone}"}` 或 `"form": {"mobile": "{phone}"}` 传入。

## 3. 运行

```bash
# 单并发跑 1 个号（工程默认：单并发）
.venv/bin/python main.py --run workbuddy --count 1

# 跑完手机号池里全部号码（--count 0 = 全量顺序执行）
.venv/bin/python main.py --run workbuddy --count 0

# 或显式指定数量
.venv/bin/python main.py --run workbuddy --count 20
```

> 并发规则：项目默认单并发。只有你明确说“开并发”，才调整 `--count` 之外的调度方式（当前 Runner 为顺序执行）。

## 4. 产物

| 文件 | 内容 |
|---|---|
| `results/accounts.txt` | `手机号----密码(空)----昵称`，供统一台账 |
| `results/workbuddy/accounts.jsonl` | 完整账号档案（UID、Cookie、原始 JSON、创建时间） |
| `results/workbuddy/account_<手机号>.json` | 单账号快照，可直接读取 Cookie 复用登录态 |
| `results/workbuddy/phones_used.jsonl` | 号码领取/成功/失败台账，崩溃后可续跑 |
| `results/workbuddy/sms_provider.log` | 接码接口原始返回（排障用，已截断） |
| `results/failed.txt` | 失败记录 + 原因 |

## 5. 风控与兜底

- 短信接口若返回 `captcha_required`（腾讯验证码），默认走 `captcha_mode=browser`：打开真机 Chrome 填好手机号并点“获取验证码”，你在窗口里完成验证码后脚本继续协议提交；也可把 `captcha_mode` 改为 `fail` 直接记录卡点。
- 若目标站升级设备指纹/验证码校验（`/auth-v2` 链路要求 `X-Device-Token`），Keycloak 表单链路仍可继续使用；两条链路互不影响。
- 所有成功均以 `/console/accounts` 返回真实 `personal` 账号为二次校验，不以“短信已发送”或“页面未报错”判定成功。

## 6. 自测

```bash
.venv/bin/python -m compileall core/sms_client.py sites/workbuddy.py
.venv/bin/python main.py --list   # 应出现 workbuddy -> https://www.workbuddy.cn/login/
```

## 7. 首号实测记录（2026-11-18）

- 号码：`+852 91234567`
- 取码：正常收到 `[CodeBuddy]123456...`，说明手机号池 / 接码链路可用
- 提交正确验证码后：Keycloak 返回「账号访问受限（安全策略限制）」；auth-v2 返回 `403 rce_interception`
- 结论：该号码被 WorkBuddy 风控判定高风险，需更换新号码后再验证是否号码级限制；详细记录见 `results/workbuddy/diagnosis_85291234567.md`

## 8. Web 控制台国内版入口（2026-11-19）

Web 控制台顶部「注册版本」选择：

- `WorkBuddy AI · 海外版（邮箱注册）`：显示邮箱列表、分裂后缀、原始邮箱勾选、邮箱预览；
- `WorkBuddy · 国内版（手机号注册）`：显示手机号列表，每行格式：

```text
91234569|http://sms99.xyz:9900/api/sms/getcode?phone=85291234569&token=YOUR_TOKEN
```

- 国内版不显示邮箱分裂配置；`|` 后的取码地址按号码独立使用；
- 8 位香港号码自动按 `+852` 归一化（取码 URL 中 `phone=852...` 也会参与判断）；
- 两种版本共用「住宅代理」区域，代理会同时作用于目标站请求和取码请求；
- 国内版任务复用 `sites/workbuddy.py` 的协议链路（Keycloak 短信登录 → `/console/accounts` 二次校验 → 地区补全）；
- 成功账号写入 `results/workbuddy_web/<job_id>/accounts.jsonl`，Web 控制台成功账号表会合并展示（账号类型 `WorkBuddy CN`）。
