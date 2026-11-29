#!/usr/bin/env python3
"""
RegisterHub Web Console.
本地 Web 控制台：邮箱分裂数量、手机号、批量注册、账号台账、一键登录。

启动：
    .venv/bin/python web_console.py
    # 默认 http://127.0.0.1:8765
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Tuple
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
APP_BUILD = "2026-11-19-dual"

sys.path.insert(0, str(ROOT))
from core.console_service import (  # noqa: E402
    ConsoleService,
    build_email_aliases,
    parse_email_entries,
)


def load_config() -> Dict[str, Any]:
    path = ROOT / "config.json"
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


class ConsoleHandler(BaseHTTPRequestHandler):
    service: ConsoleService = None  # type: ignore

    def log_message(self, fmt, *args):
        # 静默 HTTP 访问日志，业务日志由 ConsoleService 记录
        return

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _send_json(self, data: Any, status: int = 200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _send_download(self, path: Path):
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _serve_file(self, path: Path):
        if not path.exists() or not path.is_file():
            self.send_error(404)
            return
        data = path.read_bytes()
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        if path.suffix == ".js":
            ctype = "text/javascript; charset=utf-8"
        elif path.suffix == ".css":
            ctype = "text/css; charset=utf-8"
        elif path.suffix == ".html":
            ctype = "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path in ("/", "/index.html"):
            return self._serve_file(WEB / "index.html")
        if path.startswith("/static/"):
            return self._serve_file(WEB / path[len("/static/"):])
        if path.startswith("/api/screenshots/"):
            filename = unquote(path[len("/api/screenshots/"):])
            if "/" in filename or ".." in filename:
                return self._send_json({"ok": False, "error": "bad screenshot path"}, 400)
            return self._serve_file(Path("results/workbuddy_ai/screenshots") / filename)
        if path == "/api/state":
            return self._send_json(self.service.get_state())
        if path == "/api/health":
            return self._send_json({"ok": True, "build": APP_BUILD, "now": int(time.time())})
        if path == "/api/exports":
            return self._send_json({"exports": self.service.list_export_tasks()})
        if path.startswith("/api/exports/"):
            parts = path.strip("/").split("/")
            # /api/exports/<id> 或 /api/exports/<id>/file/<filename>
            if len(parts) < 3:
                return self._send_json({"ok": False, "error": "bad export path"}, 400)
            try:
                task = self.service.get_export_task(parts[2])
            except KeyError:
                return self._send_json({"ok": False, "error": "export not found"}, 404)
            if len(parts) == 5 and parts[3] == "file":
                filename = unquote(parts[4])
                target = (task.get("files") or {}).get(filename)
                if not target or not Path(target).exists():
                    return self._send_json({"ok": False, "error": "file not found"}, 404)
                return self._send_download(Path(target))
            return self._send_json({"ok": True, "export": task})
        self.send_error(404)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/api/preview":
            payload = self._read_json()
            try:
                entries = parse_email_entries(
                    str(payload.get("email_text") or payload.get("email") or ""),
                    str(payload.get("code_url") or ""),
                )
                seed = payload.get("split_seed")
                if seed in (None, ""):
                    seed = time.time_ns() % (2 ** 31)
                preview = []
                total = 0
                for entry in entries:
                    aliases = build_email_aliases(
                        entry["email"], int(payload.get("split_count") or 0),
                        str(payload.get("split_suffix") or "+{rand}"),
                        bool(payload.get("include_original")), seed,
                    )
                    total += len(aliases)
                    preview.append({"email": entry["email"], "code_url": entry["code_url"], "aliases": aliases})
                return self._send_json({"ok": True, "seed": seed, "entries": preview, "total": total})
            except Exception as exc:
                return self._send_json({"ok": False, "error": str(exc)}, 400)

        if path == "/api/proxy/test":
            payload = self._read_json()
            try:
                result = self.service.test_proxy(payload.get("proxy") or payload)
                return self._send_json(result)
            except Exception as exc:
                return self._send_json({"ok": False, "error": str(exc)}, 400)

        if path == "/api/jobs":
            payload = self._read_json()
            try:
                job = self.service.start_job(
                    email=str(payload.get("email_text") or payload.get("email") or ""),
                    phone=str(payload.get("phone") or ""),
                    split_count=int(payload.get("split_count") or 0),
                    provider=str(payload.get("provider") or "workbuddy_ai"),
                    code_url=str(payload.get("code_url") or ""),
                    split_suffix=str(payload.get("split_suffix") or "+{rand}"),
                    include_original=bool(payload.get("include_original")),
                    split_seed=payload.get("split_seed"),
                    proxy=payload.get("proxy") if isinstance(payload.get("proxy"), dict) else None,
                    phone_text=str(payload.get("phone_text") or ""),
                )
                return self._send_json({"ok": True, "job": job}, 201)
            except Exception as exc:
                return self._send_json({"ok": False, "error": str(exc)}, 400)

        if path.startswith("/api/jobs/") and path.endswith("/stop"):
            job_id = path[len("/api/jobs/"):-len("/stop")]
            try:
                self.service.stop_job(job_id)
                return self._send_json({"ok": True})
            except KeyError:
                return self._send_json({"ok": False, "error": "job not found"}, 404)

        if path.startswith("/api/accounts/") and path.endswith("/export-plugin"):
            ref = unquote(path[len("/api/accounts/"):-len("/export-plugin")])
            try:
                task = self.service.start_plugin_export(ref)
                return self._send_json({"ok": True, "export": task}, 202)
            except ValueError as exc:
                return self._send_json({"ok": False, "error": str(exc)}, 404)
            except RuntimeError as exc:
                return self._send_json({"ok": False, "error": str(exc)}, 409)
            except Exception as exc:
                return self._send_json({"ok": False, "error": str(exc)}, 500)

        if path.startswith("/api/accounts/") and path.endswith("/login"):
            uid = path[len("/api/accounts/"):-len("/login")]
            try:
                result = self.service.open_login(uid)
                return self._send_json(result)
            except KeyError:
                return self._send_json({"ok": False, "error": "account not found"}, 404)
            except Exception as exc:
                return self._send_json({"ok": False, "error": str(exc)}, 500)

        self.send_error(404)


def main():
    parser = argparse.ArgumentParser(description="RegisterHub Web Console")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    cfg = load_config()
    ConsoleHandler.service = ConsoleService(cfg)
    server = ThreadingHTTPServer((args.host, args.port), ConsoleHandler)
    print(f"[+] RegisterHub Web Console: http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[*] Console stopped")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
