# RegisterHub · WorkBuddy Registration Console

A local automation project for **two WorkBuddy registration tracks**: phone-number registration on `workbuddy.cn` (mainland China edition) and email → X OAuth registration on `workbuddy.ai` (international edition). It includes a web console, residential proxy support, email splitting/preview, account ledger and desktop / magpie plugin credential export.

> This repository now focuses on WorkBuddy registration workflows, not on being a generic site-adapter template. Other site adapters remain only as framework references.

## Project Scope

| Module | Goal | Status |
|---|---|---|
| `workbuddy.cn` | Phone + SMS code registration through the Keycloak protocol, verified by `/console/accounts` | Protocol flow implemented; +852 numbers are restricted by WorkBuddy risk control; +86 real-number comparison pending |
| `workbuddy.ai` | Email → X (Twitter) registration → `Sign up with X` OAuth | Working; X new-account signup is subject to IP/device/face-liveness risk checks |
| Web console | Dual-mode forms, email splitting/preview, phone list, residential proxy, failure screenshots, account ledger | Implemented |
| Plugin credentials | Generate `workbuddy-desktop-ai.info`, `magpie_workbuddy_ai_auth.json`, `workbuddy_auth.json` | Implemented; online and offline export |
| Engineering | Unit tests, deployment script, risk-control notes | Implemented |

## Quick Start

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python main.py doctor
.venv/bin/python web_console.py --port 8765
# open http://127.0.0.1:8765
```

`phones.txt` and `config.json` are local-only and ignored by Git.

## Web Console

### Mainland edition: phone registration

Select **WorkBuddy · 国内版（手机号注册）** and enter one line per phone:

```text
64754807|http://sms.example.com/api/sms/getcode?phone=85264754807&token=YOUR_TOKEN
```

- 8-digit Hong Kong numbers are normalized to `+852...`;
- each line has its own SMS-code URL;
- multiple lines run sequentially.

### International edition: email registration

Select **WorkBuddy AI · 海外版（邮箱注册）** and enter one line per mailbox:

```text
user@example.com----https://mail-api.example.com/api/get-code?uid=YOUR_CODE_UID
```

- Supports split count, custom suffix (`{i}`, `{rand}`, `{random}`), and “include original mailbox”;
- the preview panel shows the exact aliases that will be submitted.

### Residential proxy

Both modes share one proxy line:

```text
host:port:username:password
```

Proxy traffic applies to both the browser and verification-code requests. The “Test proxy” button reports the real exit IP, ISP, `hosting` flag and browser transport. Authenticated SOCKS5 is mapped to the same-port HTTP-compatible endpoint for Chromium.

## Plugin Credential Export

```bash
# Online: state → browser authorization → token → UID verification → export
.venv/bin/python main.py --export-plugin --account wb_usera

# Offline: reuse an existing plugin token
.venv/bin/python main.py --export-plugin --account wb_usera \
  --token-file results/workbuddy_ai/exports/wb_usera/plugin_token.json
```

Outputs go to `results/workbuddy_ai/exports/<nickname>/`:

```text
workbuddy-desktop-ai.info
magpie_workbuddy_ai_auth.json
workbuddy_auth.json
plugin_token.json
```

The desktop client requires a Keycloak JWT; web `session` / `session_2` cookies cause `12153 token format error`.

## Common Commands

```bash
.venv/bin/python main.py --run workbuddy --count 1
.venv/bin/python main.py --run workbuddy --count 0
.venv/bin/python main.py --list
.venv/bin/python -m pytest -q
```

## Success Criteria

- A WorkBuddy account is successful only when `/console/accounts` returns a real `personal` UID;
- Plugin export validates JWT structure, expiry and `sub` == account UID;
- Empty fields and “SMS sent” alone are failures;
- `results/` is ignored by Git; the repository contains no real accounts, phone numbers, proxy passwords or code tokens.

## Known Risk Boundaries

- `workbuddy.cn`: +852 virtual numbers often hit “Account Access Restricted / rce_interception” after SMS verification; a +86 real-number comparison is required. See [WORKBUDDY_RISK.md](WORKBUDDY_RISK.md).
- `workbuddy.ai` / X: datacenter IPs trigger X signup risk controls; Gmail `+N` aliases are not independent mailboxes; some new Gmail accounts enter face-liveness verification. Use residential/mobile IPs or existing X accounts. See [WORKBUDDY_AI.md](WORKBUDDY_AI.md).

## Documentation

- [WORKBUDDY.md](WORKBUDDY.md) — mainland phone registration
- [WORKBUDDY_AI.md](WORKBUDDY_AI.md) — international email / X OAuth and plugin export
- [WORKBUDDY_RISK.md](WORKBUDDY_RISK.md) — `workbuddy.cn` risk-control analysis
- [DEPLOY_WORKBUDDY.md](DEPLOY_WORKBUDDY.md) — Linux deployment

## License

Apache License 2.0. See [LICENSE](LICENSE) and [DISCLAIMER.zh.md](DISCLAIMER.zh.md).
