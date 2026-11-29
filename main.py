"""
RegisterHub CLI Main Entrypoint.
The Modern Headless Account & Form Automation Framework.

Import policy: heavyweight modules that pull in Playwright are imported lazily,
inside the functions that actually need a browser. This keeps dependency-free
commands -- most importantly `doctor` -- runnable on a machine where Playwright
has not been installed yet. A diagnostic tool that crashes before it can report
what is missing is useless.
"""
import sys
import json
import time
import argparse
from pathlib import Path


def load_config() -> dict:
    cfg_path = Path("config.json")
    if cfg_path.exists():
        try:
            with open(cfg_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"browser": {"headless": False}, "output_dir": "./results"}


def run_doctor():
    """Run the environment diagnostic suite.

    Delegates to core.doctor, which performs real executable verification
    (browser launch, OpenCV native call, filesystem write, network probe)
    rather than merely confirming that modules import.
    """
    from core.doctor import run_doctor as _doctor
    cfg = load_config()
    output_dir = cfg.get("output_dir", "./results")
    return _doctor(output_dir=output_dir)


def inspect_url(target_url: str, cdp_endpoint: str = None):
    from playwright.sync_api import sync_playwright
    from core.stealth import apply_stealth_to_context, connect_fingerprint_browser
    from core.inspector import FormInspector
    from core.identity import generate_identity
    from core.pilot import human_type, smart_agree_tos
    import os
    print(f"[*] Navigating to {target_url} for heuristic form inspection...")
    
    cfg = load_config()
    proxy_server = cfg.get("browser", {}).get("proxy") or os.environ.get("HTTP_PROXY") or os.environ.get("HTTPS_PROXY")
    
    with sync_playwright() as p:
        if cdp_endpoint:
            print(f"[*] Connecting to fingerprint browser at {cdp_endpoint}...")
            browser = connect_fingerprint_browser(p, cdp_endpoint)
            context = browser.contexts[0] if browser.contexts else browser.new_context()
        else:
            launch_args = [
                "--disable-blink-features=AutomationControlled",
                "--start-maximized",
                "--no-first-run",
                "--no-default-browser-check"
            ]
            launch_kwargs = {
                "headless": False,
                "args": launch_args,
                "ignore_default_args": ["--enable-automation"]
            }
            if proxy_server:
                launch_kwargs["proxy"] = {"server": proxy_server}
                
            try:
                browser = p.chromium.launch(channel="chrome", **launch_kwargs)
            except Exception:
                browser = p.chromium.launch(**launch_kwargs)

            # Let official Google Chrome use its native User-Agent and Client Hints to guarantee tri-consistency
            context = browser.new_context(
                no_viewport=True
            )

        apply_stealth_to_context(context)
        page = context.new_page()
        try:
            page.goto(target_url, timeout=30000, wait_until="domcontentloaded")
            inspector = FormInspector(page)
            fields = inspector.detect_inputs()
            
            print("\n[+] Heuristic Detection Results:")
            for k, v in fields.items():
                status = v if v else "Not found / Not visible"
                print(f"    - {k:18s}: {status}")

            if any(fields.values()):
                print("\n[*] Generating synthetic multi-field identity and testing autofill...")
                ident = generate_identity()
                if fields["email"]:
                    print(f"    -> Typing Email: {ident['email']}")
                    human_type(page, fields["email"], ident["email"])
                if fields["password"]:
                    print(f"    -> Typing Password: {ident['password']}")
                    human_type(page, fields["password"], ident["password"])
                if fields["confirm_password"]:
                    print(f"    -> Typing Confirm Password: {ident['password']}")
                    human_type(page, fields["confirm_password"], ident["password"])
                if fields["username"]:
                    print(f"    -> Typing Username: {ident['username']}")
                    human_type(page, fields["username"], ident["username"])
                if fields["fullname"]:
                    print(f"    -> Typing Fullname: {ident['full_name']}")
                    human_type(page, fields["fullname"], ident["full_name"])

                # Auto agree terms if checkbox found
                smart_agree_tos(page)
                
                print("\n[+] Form autofill finished with humanized typing rhythms.")
                print("[*] Browser will remain open for 10 seconds for visual inspection.")
                page.wait_for_timeout(10000)
            else:
                print("[-] Could not detect standard input selectors heuristically.")
        except Exception as e:
            print(f"[-] Inspection error: {e}")
        finally:
            browser.close()


def run_export_plugin(args):
    """导出 WorkBuddy 桌面版 / magpie 插件凭据（Keycloak JWT）。

    支持三种来源：
      --token-file 已有 plugin token JSON（离线导出，不打开浏览器）
      --state      已完成的授权 state（只轮询 token）
      默认         新建 state -> 浏览器授权 -> token -> UID 二次校验 -> 导出
    """
    from core.workbuddy_plugin_auth import (
        PluginAuthError,
        WorkbuddyPluginAuth,
        export_from_token_file,
        find_account_record,
        list_account_records,
        save_account_snapshot,
        validate_token,
    )

    cfg = load_config()
    pcfg = dict(cfg.get("workbuddy_ai", {}) or {})
    ledger_dir = pcfg.get("ledger_dir") or "results/workbuddy_ai"

    if not args.account:
        print("[-] 请用 --account 指定账号（昵称 / UID / 邮箱，或 all）")
        return 1

    if args.token_file:
        try:
            paths = export_from_token_file(args.account, args.token_file,
                                           out_dir=args.out_dir or "", ledger_dir=ledger_dir,
                                           account_file=args.account_file or "")
        except PluginAuthError as exc:
            print(f"[-] 导出失败：{exc}")
            return 1
        print("[+] 已从 token 文件生成插件凭据：")
        for name, path in paths.items():
            print(f"    - {name}: {path}")
        return 0

    if args.account == "all":
        refs = [row.get("nickname") or row.get("uid") for row in list_account_records(ledger_dir)]
    else:
        refs = [args.account]
    if not refs:
        print("[-] 台账中没有可导出的账号")
        return 1

    # 插件授权是交互链路：默认打开可见浏览器；X 的 OAuth 页在无头模式下常返回 403
    headless = bool(getattr(args, "headless", False))
    if getattr(args, "headful", False):
        headless = False

    exit_code = 0
    for ref in refs:
        print("=" * 60)
        print(f"[*] 导出账号：{ref}")
        try:
            record = find_account_record(ref, ledger_dir)
            print(f"[*] 台账命中：{record.get('nickname')} / {record.get('uid')}")
            client = WorkbuddyPluginAuth(pcfg)
            if args.state:
                state = args.state
                print(f"[*] 复用 state：{state}")
                token = client.poll_token(state, timeout=args.timeout, log=print)
            else:
                info = client.create_state()
                state = info["state"]
                print(f"[*] plugin state：{state}")
                token = None
                attempts = []
                # 先复用带缓存的 profile（同时注入台账 Cookie 补 X 会话），再退到纯 Cookie 上下文
                if record.get("profile"):
                    attempts.append(("profile", record["profile"], record.get("cookies")))
                if record.get("cookies"):
                    attempts.append(("cookies", None, record["cookies"]))
                if not attempts:
                    attempts.append(("fresh", None, None))
                last_error = None
                for mode, profile_dir, cookies in attempts:
                    try:
                        print(f"[*] 授权方式：{mode}")
                        token = client.acquire(
                            state, info["authUrl"], profile_dir=profile_dir or "",
                            cookies=cookies, headless=headless,
                            timeout=args.timeout, log=print,
                            x_username=str(record.get("x_username") or ""),
                            x_password=str(record.get("x_password") or record.get("password") or ""),
                        )
                        break
                    except PluginAuthError as exc:
                        last_error = exc
                        print(f"[!] {mode} 方式未成功：{exc}")
                if token is None:
                    raise last_error or PluginAuthError("授权失败")
            out_dir = args.out_dir or str(Path(ledger_dir) / "exports" / (record.get("nickname") or record.get("uid")))
            token_path = Path(out_dir) / "plugin_token.json"
            token_path.parent.mkdir(parents=True, exist_ok=True)
            token_path.write_text(json.dumps(token, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"[+] token 已保存：{token_path}")
            expected_uid = str(record.get("uid") or "")
            try:
                account = client.fetch_account(state, token["accessToken"],
                                               token.get("domain") or "www.workbuddy.ai")
            except PluginAuthError as exc:
                token_sub = str(validate_token(token)["access"]["sub"])
                snapshot = record.get("raw_account") if isinstance(record.get("raw_account"), dict) else None
                if snapshot and token_sub == expected_uid:
                    account = dict(snapshot, uid=token_sub)
                    print(f"[!] 账号接口暂不可用，使用台账快照继续：{exc}")
                else:
                    raise
            if expected_uid and str(account.get("uid")) != expected_uid:
                raise PluginAuthError(
                    f"二次校验失败：plugin 返回 UID={account.get('uid')}，台账 UID={expected_uid}"
                )
            print(f"[+] 二次校验通过：UID={account.get('uid')} 昵称={account.get('nickname')}")
            paths = client.export(account, token, out_dir, expected_uid=expected_uid)
            saved = save_account_snapshot(record, account, ledger_dir)
            if saved:
                print(f"[*] 账号快照已更新：{saved}")
            print("[+] 已生成插件凭据：")
            for name, path in paths.items():
                print(f"    - {name}: {path}")
            claims = token.get("accessToken", "").split(".")
            if len(claims) == 3:
                import base64
                import json as _json
                payload = claims[1] + "=" * (-len(claims[1]) % 4)
                exp = _json.loads(base64.urlsafe_b64decode(payload.encode()).decode()).get("exp")
                if exp:
                    print(f"[*] accessToken 过期时间：{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(int(exp)))}")
        except PluginAuthError as exc:
            print(f"[-] 导出失败：{exc}")
            exit_code = 1
        except Exception as exc:
            print(f"[-] 导出异常：{exc}")
            exit_code = 1
    return exit_code


def run_scaffold(site_name: str, target_url: str = None):
    from core.scaffold import scaffold_site
    print(f"[*] Scaffolding new adapter for '{site_name}'...")
    detected = {}
    if target_url:
        print(f"[*] Pre-inspecting '{target_url}' to extract input selectors...")
        try:
            from playwright.sync_api import sync_playwright
            from core.stealth import apply_stealth_to_context
            from core.inspector import FormInspector
            with sync_playwright() as p:
                launch_kwargs = {
                    "headless": True,
                    "args": ["--disable-blink-features=AutomationControlled", "--no-first-run"],
                    "ignore_default_args": ["--enable-automation"]
                }
                try:
                    browser = p.chromium.launch(channel="chrome", **launch_kwargs)
                except Exception:
                    browser = p.chromium.launch(**launch_kwargs)
                context = browser.new_context()
                apply_stealth_to_context(context)
                page = context.new_page()
                page.goto(target_url, timeout=25000, wait_until="domcontentloaded")
                inspector = FormInspector(page)
                detected = inspector.detect_inputs()
                context.close()
                browser.close()
            print("[+] Form fields successfully detected and pre-assembled into scaffold!")
        except Exception as e:
            print(f"[!] Warning: Pre-inspection timed out or failed ({e}), generating standard template instead.")

    out_path = scaffold_site(site_name, target_url, detected)
    print(f"\n[+] Production scaffold successfully created at: {out_path.resolve()}")
    print(f"[*] You can now test and run it immediately:")
    print(f"    python main.py --run {site_name.lower()}\n")


def main():
    parser = argparse.ArgumentParser(description="RegisterHub Automation Engine")
    parser.add_argument("--run", type=str, default=None, help="Target site adapter name (e.g. demo, quanticdata, deepgram)")
    parser.add_argument("--list", action="store_true", help="List all available site adapters")
    parser.add_argument("--scaffold", type=str, default=None, help="Scaffold a new site adapter template (e.g. twitter, github)")
    parser.add_argument("--count", type=int, default=1, help="Number of accounts to generate")
    parser.add_argument("--url", type=str, default=None, help="Inspect URL or target URL for scaffolding")
    parser.add_argument("--cdp", type=str, default=None, help="Connect to an external Fingerprint/Anti-Detect browser CDP (e.g. http://127.0.0.1:9222)")
    parser.add_argument("--export", type=str, default=None, choices=["csv", "json", "bitwarden"], help="Export accounts to csv, json or bitwarden format")
    parser.add_argument("--export-plugin", action="store_true", help="导出 WorkBuddy 桌面版/插件凭据（Keycloak JWT）")
    parser.add_argument("--account", type=str, default=None, help="配合 --export-plugin：账号昵称 / UID / 邮箱，或 all")
    parser.add_argument("--state", type=str, default=None, help="配合 --export-plugin：复用已完成的 plugin state")
    parser.add_argument("--token-file", type=str, default=None, help="配合 --export-plugin：从已有 plugin token JSON 离线导出")
    parser.add_argument("--account-file", type=str, default=None, help="配合 --export-plugin：plugin 账号快照 JSON（原始响应）")
    parser.add_argument("--out-dir", type=str, default=None, help="配合 --export-plugin：输出目录")
    parser.add_argument("--headful", action="store_true", help="配合 --export-plugin：强制显示浏览器窗口（默认即可见）")
    parser.add_argument("--headless", action="store_true", help="配合 --export-plugin：无头模式（X 授权页可能 403）")
    parser.add_argument("--timeout", type=float, default=180, help="配合 --export-plugin：等待授权的秒数")
    parser.add_argument("command", nargs="?", default=None, help="Subcommand like 'doctor', 'export' or 'export-plugin'")

    args = parser.parse_args()

    if args.command == "doctor":
        # Exit non-zero when blocking issues are found, so CI and wrapper
        # scripts can gate on the real environment state.
        ok = run_doctor()
        if not ok:
            sys.exit(1)
        return

    if args.command == "export-plugin" or args.export_plugin:
        code = run_export_plugin(args)
        if code:
            sys.exit(code)
        return

    if args.command == "list" or args.list:
        from sites import discover_adapters
        adapters = discover_adapters()
        print("=" * 65)
        print("  RegisterHub - Discovered Site Adapters")
        print("=" * 65)
        for name, cls in sorted(adapters.items()):
            try:
                url_attr = getattr(cls, "target_url", None)
                if callable(url_attr):
                    url = url_attr(None)
                elif isinstance(url_attr, property):
                    url = url_attr.fget(None)
                else:
                    url = str(url_attr) if url_attr else "N/A"
            except Exception:
                url = "N/A"
            display_url = url if len(url) <= 60 else (url[:45] + "... [embedded html]")
            print(f"  * {name:<22} -> {display_url}")
        print("=" * 65)
        print(f"  Total: {len(adapters)} adapters ready to run with 'python main.py --run <name>'")
        print("=" * 65)
        return

    if args.command == "export" or args.export:
        from core.exporter import run_export
        fmt = args.export or "csv"
        try:
            exported_path = run_export(fmt=fmt)
            print(f"[+] Accounts successfully exported to [{fmt.upper()}]: {exported_path.resolve()}")
        except Exception as e:
            print(f"[-] Export error: {e}")
        return

    if args.scaffold:
        run_scaffold(args.scaffold, target_url=args.url)
        return

    if args.url and not args.run:
        inspect_url(args.url, cdp_endpoint=args.cdp)
        return

    cfg = load_config()
    from core.runner import StandardRunner
    runner = StandardRunner(cfg, cdp_endpoint=args.cdp)

    from sites import discover_adapters
    adapters = discover_adapters()
    target_name = args.run or (args.command if args.command and args.command.lower() in adapters else None) or "demo"
    adapter_name = target_name.lower()
    
    if adapter_name in adapters:
        count = args.count
        # workbuddy: --count 0 表示跑完手机号池里所有未使用号码
        if adapter_name == "workbuddy" and count == 0:
            from core.sms_client import PhonePool
            wb_cfg = cfg.get("workbuddy", {}) if isinstance(cfg.get("workbuddy"), dict) else {}
            pool = PhonePool(
                phones=wb_cfg.get("phones") or [],
                phones_file=wb_cfg.get("phones_file"),
                ledger_dir=wb_cfg.get("ledger_dir", "results/workbuddy"),
                default_area_code=wb_cfg.get("default_area_code", "+86"),
            )
            count = len(pool.remaining())
            if count == 0:
                print("[-] 手机号池为空：请先在 phones.txt 中填入手机号")
                return
            print(f"[*] 手机号池剩余 {count} 个号码，将全部顺序注册")
        runner.execute_adapter(adapters[adapter_name], count=count)
    else:
        available = ", ".join(sorted(adapters.keys()))
        print(f"[-] Unknown adapter '{adapter_name}'. Available discovered adapters: {available}")


if __name__ == "__main__":
    main()
