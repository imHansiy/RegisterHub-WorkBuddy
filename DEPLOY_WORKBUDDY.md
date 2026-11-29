# WorkBuddy 注册机：使用与部署手册

> 适用项目：`/Users/liusensen/Project/注册机/RegisterHub`
> 适用适配器：`sites/workbuddy.py`（WorkBuddy `https://www.workbuddy.cn/` 手机号注册）
> 运行模式：单进程顺序执行；默认单并发（符合项目 AGENTS.md 纪律）

---

## 1. 本地运行（当前 macOS 环境）

### 1.1 安装依赖

项目已经创建 `.venv`（Python 3.12），可直接使用；如果换机器重新安装，请确保 Python **≥ 3.10**：

```bash
cd /Users/liusensen/Project/注册机/RegisterHub
python3.12 -m venv .venv      # 或 python3.11 / python3.10
source .venv/bin/activate
pip install -r requirements.txt
.venv/bin/python main.py doctor
```

> macOS 自带 `python3` 可能是 3.9，`doctor` 会判定不达标；用 Homebrew / python.org 安装 3.10+ 后再建 venv。

WorkBuddy 适配器优先走纯协议，不强制下载 Playwright 浏览器；但框架启动仍会拉起本机 Google Chrome。确认本机有 Chrome：

```bash
ls "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
```

### 1.2 准备配置

```bash
cp config.example.json config.json
cp phones.example.txt phones.txt
```

编辑 `config.json`：

```jsonc
{
  "browser": {
    "headless": true,
    "use_chrome_channel": true
  },
  "workbuddy": {
    "phones_file": "./phones.txt",
    "ledger_dir": "./results/workbuddy",
    "sms_timeout": 150,
    "captcha_mode": "browser"
  }
}
```

编辑 `phones.txt`，每行一个号码，支持“手机号｜取码地址”：

```text
91234567|http://217api.com:9900/api/sms/getcode?phone=85291234567&token=YOUR_TOKEN
13800138000|http://SMS_HOST/api/getcode?phone=13800138000&token=YOUR_TOKEN
```

> `91234567` 这类 8 位香港号会从 URL 中的 `phone=852...` 自动推断为 `+85291234567`。

### 1.3 环境自检

```bash
.venv/bin/python main.py doctor
```

### 1.4 首号验证（必须先做）

```bash
.venv/bin/python main.py --run workbuddy --count 1
```

确认控制台出现 `[+] [workbuddy] 注册成功 ... UID=...` 且 `results/workbuddy/accounts.jsonl` 有记录，再批量。

### 1.5 批量运行

```bash
# 跑完 phones.txt 中全部未使用号码
.venv/bin/python main.py --run workbuddy --count 0

# 或显式指定数量
.venv/bin/python main.py --run workbuddy --count 20
```

---

## 2. Linux VPS 部署（Ubuntu 22.04 / 24.04）

### 2.1 系统依赖

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip wget unzip \
    ca-certificates fonts-liberation libnss3 libatk-bridge2.0-0 \
    libatk1.0-0 libcups2 libdrm2 libgbm1 libgtk-3-0 libxkbcommon0 \
    libxcomposite1 libxdamage1 libxrandr2 xdg-utils
```

安装 Google Chrome（推荐，和适配器的 `channel="chrome"` 对齐）：

```bash
wget -q https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb
sudo apt install -y ./google-chrome-stable_current_amd64.deb
google-chrome --version
```

如果 VPS 无法安装 Chrome，安装 Playwright Chromium 并把 `config.json` 改成 `"use_chrome_channel": false`：

```bash
cd /opt/RegisterHub
.venv/bin/python -m playwright install --with-deps chromium
```

### 2.2 部署项目

```bash
sudo mkdir -p /opt/RegisterHub
sudo chown -R "$USER":"$USER" /opt/RegisterHub
# 将项目文件同步到 /opt/RegisterHub（git clone / rsync / scp 均可）
cd /opt/RegisterHub

python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp -n config.example.json config.json
cp -n phones.example.txt phones.txt
mkdir -p results
chmod 700 results
```

按第 1.2 节填写 `config.json` 与 `phones.txt`。VPS 上建议：

```jsonc
{
  "browser": { "headless": true, "use_chrome_channel": true },
  "workbuddy": { "phones_file": "./phones.txt" }
}
```

然后先跑首号：

```bash
.venv/bin/python main.py --run workbuddy --count 1
```

### 2.3 systemd 常驻/定时执行

项目提供了样例：`deploy/registerhub.service`。默认运行用户为 `registerhub`，先创建用户并赋权：

```bash
sudo useradd -r -m -d /opt/RegisterHub -s /bin/bash registerhub
sudo chown -R registerhub:registerhub /opt/RegisterHub
sudo cp deploy/registerhub.service /etc/systemd/system/registerhub.service
# 如果不用 registerhub 用户，把 service 里的 User/Group 改成你的部署用户
sudo systemctl daemon-reload
sudo systemctl start registerhub.service
sudo systemctl status registerhub.service
```

查看日志：

```bash
sudo journalctl -u registerhub.service -f
# 或
tail -f /opt/RegisterHub/results/workbuddy/sms_provider.log
```

> `Type=oneshot`：适合“一批号码跑完就退出”。如果想每天定时跑，可另配 `registerhub.timer` 定时触发 `registerhub.service`。

### 2.4 代理

如果 VPS 必须经代理访问目标站或接码接口，推荐显式配置，避免系统代理干扰：

```jsonc
{
  "workbuddy": {
    "proxy": "http://127.0.0.1:7897",
    "use_env_proxy": false
  }
}
```

- `workbuddy.proxy`：只作用于 WorkBuddy 协议请求；
- `use_env_proxy: true`：让 requests 读取系统/环境代理（默认 false，避免接码短链被系统代理绕断）。

---

## 3. Windows 部署

1. 安装 Python 3.10+（勾选 Add Python to PATH）与 Google Chrome；
2. 在项目根目录执行：

```bat
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy config.example.json config.json
copy phones.example.txt phones.txt
```

3. 编辑 `config.json` / `phones.txt`；
4. 运行：

```bat
run.bat --run workbuddy --count 1
run.bat --run workbuddy --count 0
```

`run.bat` 已处理 UTF-8 代码页；所有业务输出由 Python 接管。

---

## 4. 目录与产物

| 路径 | 用途 |
|---|---|
| `phones.txt` | 待注册号码池，格式 `手机号｜取码地址`，已加入 `.gitignore` |
| `config.json` | 运行配置（含接码 token），已加入 `.gitignore` |
| `results/accounts.txt` | 统一账号台账：`手机号----密码(空)----昵称` |
| `results/workbuddy/accounts.jsonl` | 完整账号档案：UID、Cookie、原始账号 JSON |
| `results/workbuddy/account_<手机号>.json` | 单账号快照，可直接复用登录态 |
| `results/workbuddy/phones_used.jsonl` | 号码领取/成功/失败台账，支持断点续跑 |
| `results/workbuddy/sms_provider.log` | 接码接口原始返回（排障） |
| `results/failed.txt` | 失败记录与原因 |
| `results/snapshots/` | 失败截图 |

### 断点续跑

- `phones_used.jsonl` 中 `claimed/success/failed/restricted` 的号码不会被再次领取；
- 如果确实要重试某个号码，先备份并编辑 `phones_used.jsonl`，删除该号码对应行；
- 不要直接清空整个 `results/`，否则会丢掉已有账号 Cookie 台账。

---

## 5. 配置项速查（workbuddy）

| 字段 | 默认 | 说明 |
|---|---|---|
| `phones_file` | `./phones.txt` | 号码池文件 |
| `default_area_code` | `+86` | 无区号且无法从 URL 推断时的默认区号 |
| `sms_api.url` | 必填 | 全局取码地址，支持 `{phone}` / `{phone_digits}` / `{phone_local}` |
| `sms_api.method` | `GET` | 支持 `GET` / `POST` |
| `sms_api.json_path` | `data.code` | JSON 返回的取码路径，可留空走纯文本正则 |
| `sms_api.code_regex` | `(?<!\d)(\d{6})(?!\d)` | 6 位数字验证码正则 |
| `sms_api.interval` | `3` | 轮询间隔秒数 |
| `sms_api.timeout` | `150` | 单号码等码超时 |
| `sms_timeout` | `150` | 适配器层等码超时（通常与上项一致） |
| `complete_region` | `true` | 新号自动补全国家/地区 |
| `require_region_complete` | `false` | 设为 true 时，地区未补全视为失败 |
| `captcha_mode` | `browser` | `browser`：遇腾讯验证码打开真机 Chrome 人工过；`fail`：直接记录卡点 |
| `proxy` | `null` | WorkBuddy 协议请求代理 |
| `use_env_proxy` | `false` | 是否让 requests 使用环境/系统代理 |
| `request_timeout` | `30` | 单次 HTTP 超时 |

### 取码接口三种返回都支持

```jsonc
// A. {"code":0,"data":{"code":"123456"}}
{ "url": "http://SMS_HOST/api/getcode?phone={phone}", "json_path": "data.code" }

// B. {"data":[{"mobile":"138...","content":"验证码 123456","create_time":"..."}]}
{ "url": "http://SMS_HOST/api/sms/list?phone={phone}", "json_path": "data" }

// C. 纯文本：[CodeBuddy]123456為您的登入驗證碼...
{ "url": "http://SMS_HOST/api/latest?phone={phone}", "code_regex": "(?<!\\d)(\\d{6})(?!\\d)" }
```

---

## 6. 日常运维与排障

### 6.1 首号测试原则

每次更换接码供应商或代理后，先跑：

```bash
.venv/bin/python main.py --run workbuddy --count 1
```

确认 `results/workbuddy/accounts.jsonl` 出现 UID 后，再 `--count 0`。不要一上来跑全量。

### 6.2 常见错误

| 现象 | 原因 / 处理 |
|---|---|
| `手机号池为空` | `phones.txt` 没有未使用号码，或全部已在 `phones_used.jsonl` 标记 |
| `接码接口 HTTP 4xx/5xx` | 检查 token、URL 参数、平台余额；看 `sms_provider.log` |
| `在 150s 内未收到验证码` | 接码平台未收到短信/号码被目标站限流；换号或延长 `sms_timeout` |
| `账号访问受限` / `rce_interception` | 目标站风控拦截该手机号或出口 IP；换新号/换干净出口，见 `results/workbuddy/diagnosis_*.md` |
| `控制台未登录（HTTP 302）` | 登录态未建立，通常是验证码/风控问题；不要重复用同一号 |
| `地区补全未确认` | 账号已创建但 `/console/login/account` 未确认；查看账号快照，必要时人工补 |
| `接码接口超时` | 检查 `workbuddy.proxy`/`use_env_proxy`，避免系统代理绕断短链 |

### 6.3 日志与退出码

- `main.py` 正常退出码 0；
- 批量任务中每个号码失败不会中断整个进程，失败写入 `results/failed.txt`；
- 生产环境建议用 `systemd` / `supervisord` 托管，标准输出重定向到日志文件。

---

## 7. 安全与凭据管理

- `config.json`、`phones.txt`、`results/` 均已在 `.gitignore` 中，不要提交；
- 建议 `chmod 600 config.json phones.txt`，`chmod 700 results`；
- `account_<手机号>.json` 内含 Cookie，泄露等同于账号登录态泄露；
- 定期备份 `results/workbuddy/accounts.jsonl` 与 `phones_used.jsonl`，再清理旧快照。

---

## 8. 升级流程

```bash
cd /opt/RegisterHub   # 或当前项目目录
git pull
.venv/bin/pip install -r requirements.txt
.venv/bin/python main.py --run workbuddy --count 1
```

升级后先跑首号回归，确认 `sites/workbuddy.py`、`core/sms_client.py` 与目标站协议仍然匹配，再恢复批量。
