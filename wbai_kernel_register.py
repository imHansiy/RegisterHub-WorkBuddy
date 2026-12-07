#!/usr/bin/env python3
"""KERNEL-cloud-browser driven WorkBuddy.ai (international) registration.

Drives OUR KERNEL cloud browser (no local Playwright). The X email code is read
from the OEP(Outlook) pool on the VPS side and injected into the next step.

Flow: X signup(email) -> [VPS polls OEP for code] -> finish X profile
      -> WorkBuddy.ai "Sign up with X" OAuth -> /console/accounts probe -> save
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

REPO = Path("/home/ubuntu/projects/re-workspace")
sys.path.insert(0, str(REPO / ".dsh/skills/kernel-cloud-browser/scripts"))
from kernel_config import KernelClient  # noqa: E402

OEP = REPO / ".pi/skills/oep-external-api/scripts/oep.py"


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def oep_code(email: str) -> tuple[str, str]:
    """Return (code, subject) of the newest X verification mail, else ('','')."""
    try:
        out = subprocess.run([sys.executable, str(OEP), "--json", "code",
                              "--email", email, "--folder", "all"],
                             capture_output=True, text=True, timeout=30).stdout
        d = json.loads(out)
        code = str(d.get("code") or "")
        subject = str(d.get("subject") or "")
        if code and ("verification code" in subject.lower() or "x" in subject.lower()):
            return code, subject
        return code, subject
    except Exception as exc:  # noqa: BLE001
        log(f"oep read err: {exc}")
        return "", ""


def pw(client: KernelClient, sid: str, code: str, timeout: int = 170):
    r = client.playwright_execute(sid, code, timeout_sec=timeout)
    if not r.get("success"):
        raise RuntimeError(f"playwright step failed: {json.dumps(r, ensure_ascii=False)[:500]}")
    return r.get("result")


STEP1 = """
await page.goto('https://x.com/i/flow/signup', {wait_until:'domcontentloaded', timeout:90000});
await page.waitForTimeout(7000);
await page.fill("input[name='username_or_email']", "%(email)s");
await page.waitForTimeout(500);
try { await page.getByText('Continue', {exact:true}).last().click({timeout:8000}); }
catch(e) { await page.locator("input[name='username_or_email']").press('Enter'); }
await page.waitForTimeout(9000);
let body = await page.innerText('body');
const liveness = page.url().includes('liveness') || /Confirm you'?re a human/i.test(body);
if (!liveness) {
  for (let i = 0; i < 10; i++) {
    body = await page.innerText('body');
    if (/Verification code|security code/i.test(body)) break;
    await page.waitForTimeout(1500);
  }
}
return { url: page.url(), liveness,
         codePage: /Verification code|security code/i.test(body), head: body.slice(0,400) };
"""

STEP2 = """
const codeInput = page.locator("input").first();
await codeInput.fill("%(code)s");
await page.waitForTimeout(700);
try { await page.getByText('Continue', {exact:true}).last().click({timeout:8000}); }
catch(e) { await codeInput.press('Enter'); }
await page.waitForTimeout(4500);
if (await page.locator("select[name='date_of_birth-month']").count()) {
  await page.selectOption("select[name='date_of_birth-month']", "1");
  await page.selectOption("select[name='date_of_birth-day']", "15");
  await page.selectOption("select[name='date_of_birth-year']", "1995");
  try { await page.getByText('Continue', {exact:true}).last().click({timeout:6000}); } catch(e) {}
  await page.waitForTimeout(3500);
}
if (await page.locator("input[name='name']").count()) {
  await page.fill("input[name='name']", "%(name)s");
  await page.fill("input[name='username']", "%(xuser)s");
  await page.fill("input[name='password']", "%(password)s");
  try { await page.getByText('Continue', {exact:true}).last().click({timeout:6000}); } catch(e) {}
  await page.waitForTimeout(4500);
}
for (let i = 0; i < 5; i++) {
  const b = await page.innerText('body');
  if (/Privacy preferences|Turn on notifications|Not now/i.test(b)) {
    try { await page.locator("button:has-text('Continue')").last().click({timeout:3500}); }    catch(e) { try { await page.getByText('Not now',{exact:false}).first().click({timeout:3500}); } catch(e2){} }
    await page.waitForTimeout(3000);
  } else break;
}
await page.goto('https://x.com/home', {wait_until:'domcontentloaded', timeout:60000});
await page.waitForTimeout(5000);
const body = await page.innerText('body');
const cookies = await context.cookies();
const auth = cookies.some(c => c.name === 'auth_token');
return { url: page.url(), authToken: auth, head: body.slice(0,250) };
"""

STEP3 = """
await page.goto('https://www.workbuddy.ai/auth/realms/copilot/protocol/openid-connect/auth?client_id=console&response_type=code&redirect_uri=https%3A%2F%2Fwww.workbuddy.ai%2Flogin%2Fselect%3Fplatform%3Dwebsite%26state%3Dweb-console',
  {wait_until:'domcontentloaded', timeout:90000});
await page.waitForTimeout(3000);
let clicked = false;
try { await page.getByRole('link', {name:'Sign up with X'}).first().click({timeout:9000}); clicked = true; }
catch(e) { try { await page.getByText('Sign up with X', {exact:false}).first().click({timeout:9000}); clicked = true; } catch(e2){} }
await page.waitForTimeout(3000);
for (const label of ['Confirm','Authorize app','Authorize','Allow','Continue']) {
  try { await page.getByText(label, {exact:true}).last().click({timeout:4000}); await page.waitForTimeout(1200); } catch(e) {}
}
await page.waitForTimeout(6000);
const url = page.url();
let code = '';
try { code = new URL(url).searchParams.get('code') || ''; } catch(e) {}
return { clicked, url: url, oauthCode: code, head: (await page.innerText('body')).slice(0,300) };
"""

STEP4 = """
await page.goto('https://www.workbuddy.ai/console/accounts', {wait_until:'domcontentloaded', timeout:60000});
await page.waitForTimeout(6000);
let probe = null;
try {
  probe = await page.evaluate(async () => {
    const r = await fetch('/console/accounts', {credentials:'include', headers:{'Accept':'application/json','X-Requested-With':'XMLHttpRequest','X-Domain':'www.workbuddy.ai'}});
    return { status: r.status, body: (await r.text()).slice(0, 1600) };
  });
} catch(e) { probe = { error: String(e) }; }
const cookies = await context.cookies();
return { url: page.url(), probe, head: (await page.innerText('body')).slice(0,300), cookieNames: cookies.map(c=>c.name) };
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--email", required=True)
    ap.add_argument("--x-user", required=True)
    ap.add_argument("--name", default="Sam Carter")
    ap.add_argument("--password", default="Wbai" + str(int(time.time()))[-7:] + "!aZ")
    ap.add_argument("--out", default="results/workbuddy_ai/accounts.jsonl")
    ap.add_argument("--code-timeout", type=int, default=240)
    ap.add_argument("--attempts", type=int, default=5,
                    help="max fresh-session attempts when X shows the liveness gate")
    args = ap.parse_args()
    prev, _ = oep_code(args.email)     # ignore this (possibly stale) code
    args.ignore_code = prev
    if prev:
        log(f"ignoring pre-existing code {prev}")

    k = KernelClient.from_env()
    for attempt in range(1, args.attempts + 1):
        try:
            rc = attempt_once(k, args, attempt)
        except Exception as exc:  # noqa: BLE001 - transient browser/step errors: retry
            log(f"attempt {attempt} raised: {exc}")
            rc = 3
        if rc == 0 or rc in (4, 5):   # success, or a real failure worth stopping on
            return rc
        if rc == 3:                    # liveness / signup block -> fresh session retry
            log(f"attempt {attempt} blocked; retrying with a new session ...")
            time.sleep(3)
    log("exhausted attempts (kept hitting the X liveness/signup gate)")
    return 3


def attempt_once(k: KernelClient, args, attempt: int) -> int:
    rec = {"site": "workbuddy.ai", "method": "x_oauth_kernel", "email": args.email,
           "x_username": args.x_user, "x_password": args.password,
           "attempt": attempt, "status": "pending"}
    b = k.create_browser(stealth=True, timeout_seconds=1800,
                         name=f"wbai-reg-{attempt}-{int(time.time()) % 100000}")
    sid = b["session_id"]
    log(f"kernel session {sid} (attempt {attempt})")
    try:
        r1 = pw(k, sid, STEP1 % {"email": args.email})
        log(f"step1: {json.dumps(r1, ensure_ascii=False)[:400]}")
        if not r1 or r1.get("liveness"):
            rec.update({"status": "blocked_liveness", "step": "x_signup", "detail": r1})
            _save(args.out, rec); log("BLOCKED: X face-liveness gate."); return 3
        if not r1.get("codePage"):
            rec.update({"status": "blocked_signup", "step": "x_signup", "detail": r1})
            _save(args.out, rec); log("BLOCKED: X did not reach the code page."); return 3

        log("polling mailbox for a fresh X code ...")
        deadline = time.time() + args.code_timeout
        code = ""
        while time.time() < deadline:
            c, subj = oep_code(args.email)
            if c and len(c) >= 6 and c != args.ignore_code:
                code = c; log(f"code={c} subject={subj[:60]}"); break
            time.sleep(5)
        if not code:
            rec.update({"status": "no_email_code", "step": "x_code"})
            _save(args.out, rec); log("FAIL: no code in mailbox."); return 4

        r2 = pw(k, sid, STEP2 % {"code": code, "xuser": args.x_user,
                                 "password": args.password, "name": args.name}, timeout=200)
        log(f"step2: {json.dumps(r2, ensure_ascii=False)[:400]}")
        if not r2 or not r2.get("authToken"):
            rec.update({"status": "x_signup_incomplete", "step": "x_profile", "detail": r2})
            _save(args.out, rec); log("FAIL: no X auth_token."); return 5

        r3 = pw(k, sid, STEP3, timeout=180)
        log(f"step3: {json.dumps(r3, ensure_ascii=False)[:300]}")
        head3 = str((r3 or {}).get("head") or "")
        restricted = ("Access Restricted" in head3) or ("security policy" in head3)
        r4 = pw(k, sid, STEP4, timeout=120)
        log(f"step4: {json.dumps(r4, ensure_ascii=False)[:700]}")
        probe = (r4 or {}).get("probe") or {}
        body = str(probe.get("body") or "")
        ok = False
        try:
            j = json.loads(body)
            ok = isinstance(j, dict) and any(k in j for k in ("uid", "account", "personal", "accounts"))
        except Exception:
            ok = False
        cookies = k.playwright_execute(sid, "return await context.cookies();", timeout_sec=60).get("result") or []
        rec.update({"oauth": r3, "accounts_probe": r4, "restricted": restricted,
                    "cookies": [{"name": c["name"], "domain": c["domain"], "path": c["path"]} for c in cookies],
                    "created_at": time.strftime("%Y-%m-%d %H:%M:%S")})
        if restricted:
            rec["status"] = "wbai_restricted"
            _save(args.out, rec)
            log("WorkBuddy returned 'Account Access Restricted' (X account created OK).")
            return 3
        rec["status"] = "success" if ok else "verify"
        _save(args.out, rec)
        log(f"DONE status={rec['status']}")
        return 0
    finally:
        try:
            k.screenshot(sid, path=f"/tmp/wbai_final_{args.x_user}.png")
        except Exception:
            pass
        k.delete_browser(sid)
        log(f"kernel session {sid} deleted")


def _save(path: str, rec: dict) -> None:
    p = Path(path); p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    log(f"saved -> {p}")


if __name__ == "__main__":
    raise SystemExit(main())
