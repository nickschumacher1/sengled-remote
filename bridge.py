#!/usr/bin/env python3
"""
Sengled Remote bridge.

Serves a small phone-friendly web page and a JSON API that talks to Sengled
Wi-Fi bulbs over the local network using their UDP protocol (port 9080).

Protocol credit: SengledTools (https://github.com/HamzaETTH/SengledTools),
UDP_COMMANDS_REFERENCE.md. Bulbs accept JSON commands like
    {"func": "set_device_switch", "param": {"switch": 1}}
and reply with JSON containing a "result" object.

Standard library only. No pip installs.

Usage:
    python3 bridge.py [--host 0.0.0.0] [--port 8787]
    python3 bridge.py --selftest
"""

import argparse
import json
import re
import socket
import sys
import threading
import time
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

BULB_PORT = 9080
BROADCAST_ADDR = "255.255.255.255"
DISCOVER_WAIT = 3.0      # seconds to collect discovery replies
CMD_TIMEOUT = 2.0        # seconds to wait for a bulb reply

ALLOWED_FUNCS = {
    "set_device_switch",
    "set_device_brightness",
    "set_device_color",
    "set_device_colortemp",
    "get_device_brightness",
    "get_led_color",
    "get_device_mode",
    "search_devices",
}

HERE = Path(__file__).resolve().parent
INDEX_HTML = HERE / "index.html"

# In-memory cache of the most recent discovery results.
_cache_lock = threading.Lock()
_bulb_cache = []          # list of bulb dicts
_cache_time = 0.0

MODEL_RE = re.compile(r"([A-Z]\d{2}-[A-Z]\d{2})")


def log(msg):
    print(f"[bridge] {msg}", flush=True)


def parse_model(version):
    """Pull a model code like W21-N13 out of a version string, if present."""
    if not version:
        return None
    m = MODEL_RE.search(str(version))
    return m.group(1) if m else None


def udp_exchange(ip, payload, timeout=CMD_TIMEOUT):
    """Send one JSON command to one bulb and return its parsed reply.

    Returns (reply_dict, None) on success or (None, error_string) on failure.
    Never raises.
    """
    data = json.dumps(payload).encode("utf-8")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(data, (ip, BULB_PORT))
        raw, _addr = sock.recvfrom(65535)
    except socket.timeout:
        return None, f"no reply from {ip} within {timeout:.0f}s (bulb off, unreachable, or not a Sengled Wi-Fi bulb)"
    except OSError as e:
        return None, f"network error talking to {ip}: {e}"
    finally:
        sock.close()
    try:
        return json.loads(raw.decode("utf-8", "replace")), None
    except ValueError:
        return None, f"unparsable reply from {ip}: {raw[:120]!r}"


def discover(wait=DISCOVER_WAIT):
    """Broadcast search_devices and collect replies. Returns a list of bulbs."""
    payload = {"func": "search_devices", "param": {}}
    data = json.dumps(payload).encode("utf-8")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(0.4)
    bulbs = {}
    try:
        try:
            sock.sendto(data, (BROADCAST_ADDR, BULB_PORT))
        except OSError as e:
            # e.g. broadcast not permitted on this network — report no bulbs
            # rather than crashing the request.
            log(f"discover: broadcast failed: {e}")
            return []
        deadline = time.time() + wait
        while time.time() < deadline:
            try:
                raw, addr = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                reply = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            result = reply.get("result") if isinstance(reply, dict) else None
            if not isinstance(result, dict):
                continue
            ip = result.get("ip") or addr[0]
            mac = result.get("mac") or ip
            bulbs[mac] = {
                "ip": ip,
                "mac": result.get("mac"),
                "model": parse_model(result.get("version")),
                "version": result.get("version"),
                "result": result,
            }
    finally:
        sock.close()
    found = sorted(bulbs.values(), key=lambda b: (b["ip"] or ""))
    global _bulb_cache, _cache_time
    with _cache_lock:
        _bulb_cache = found
        _cache_time = time.time()
    return found


class Handler(BaseHTTPRequestHandler):
    server_version = "SengledRemote/1.0"
    protocol_version = "HTTP/1.1"

    # --- helpers ---------------------------------------------------------
    def _send_bytes(self, body, content_type, status=200):
        """Write one complete response, then close the connection.

        Every response carries an explicit Content-Length and a
        "Connection: close" header — one request per connection, nothing
        lingers. If the client hangs up mid-send (Safari abandoning a
        speculative connection is normal), the pipe/reset error is
        swallowed here so it never prints a traceback or disturbs the
        next request.
        """
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        finally:
            self.close_connection = True

    def _send_json(self, obj, status=200):
        body = json.dumps(obj).encode("utf-8")
        self._send_bytes(body, "application/json", status)

    def _read_json_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length > 0 else b""
        try:
            return json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            return None

    def log_message(self, fmt, *args):  # keep stdout tidy but informative
        log(f"{self.address_string()} {fmt % args}")

    # --- routes ----------------------------------------------------------
    def do_GET(self):
        parsed = urlparse(self.path)
        try:
            if parsed.path == "/":
                self._serve_index()
            elif parsed.path == "/api/discover":
                bulbs = discover()
                log(f"discover: {len(bulbs)} bulb(s) found")
                self._send_json({"ok": True, "bulbs": bulbs})
            elif parsed.path == "/api/status":
                self._handle_status(parsed)
            elif parsed.path == "/api/bulbs":
                with _cache_lock:
                    self._send_json({"ok": True, "bulbs": _bulb_cache,
                                     "cached_at": _cache_time})
            else:
                self._send_json({"ok": False, "error": "not found"}, status=404)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return  # client hung up mid-request; nothing to report
        except Exception as e:  # never crash the handler
            log(f"error handling GET {self.path}: {e}")
            self._send_json({"ok": False, "error": f"internal error: {e}"}, status=500)

    def do_POST(self):
        parsed = urlparse(self.path)
        try:
            if parsed.path == "/api/cmd":
                self._handle_cmd()
            else:
                self._send_json({"ok": False, "error": "not found"}, status=404)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return  # client hung up mid-request; nothing to report
        except Exception as e:
            log(f"error handling POST {self.path}: {e}")
            self._send_json({"ok": False, "error": f"internal error: {e}"}, status=500)

    def _serve_index(self):
        try:
            body = INDEX_HTML.read_bytes()
        except OSError:
            self._send_json({"ok": False, "error": "index.html missing next to bridge.py"},
                            status=500)
            return
        self._send_bytes(body, "text/html; charset=utf-8")

    def _handle_status(self, parsed):
        qs = parse_qs(parsed.query)
        ip = (qs.get("ip") or [None])[0]
        if not ip:
            self._send_json({"ok": False, "error": "missing ?ip= parameter"}, status=400)
            return
        merged = {"ok": True, "ip": ip}
        reply, err = udp_exchange(ip, {"func": "search_devices", "param": {}})
        if err:
            merged["device_error"] = err
        elif isinstance(reply, dict):
            merged["device"] = reply.get("result", reply)
        reply2, err2 = udp_exchange(ip, {"func": "get_device_brightness", "param": {}})
        if err2:
            merged["brightness_error"] = err2
        elif isinstance(reply2, dict):
            merged["brightness"] = reply2.get("result", reply2)
        if "device" not in merged and "brightness" not in merged:
            merged["ok"] = False
            merged["error"] = merged.get("device_error") or merged.get("brightness_error")
        log(f"status {ip}: ok={merged['ok']}")
        self._send_json(merged)

    def _handle_cmd(self):
        body = self._read_json_body()
        if body is None:
            self._send_json({"ok": False, "error": "request body is not valid JSON"},
                            status=400)
            return
        ip = body.get("ip")
        func = body.get("func")
        param = body.get("param") or {}
        if not ip or not isinstance(ip, str):
            self._send_json({"ok": False, "error": "missing 'ip' string"}, status=400)
            return
        if func not in ALLOWED_FUNCS:
            self._send_json({"ok": False,
                             "error": f"func {func!r} is not in the allowlist",
                             "allowed": sorted(ALLOWED_FUNCS)}, status=400)
            return
        if not isinstance(param, dict):
            self._send_json({"ok": False, "error": "'param' must be an object"}, status=400)
            return
        log(f"cmd -> {ip} {func} {param}")
        reply, err = udp_exchange(ip, {"func": func, "param": param})
        if err:
            log(f"cmd <- {ip} ERROR {err}")
            self._send_json({"ok": False, "error": err})
            return
        log(f"cmd <- {ip} {reply}")
        self._send_json({"ok": True, "reply": reply})


def lan_addresses():
    addrs = []
    try:
        _hostname, _aliases, ips = socket.gethostbyname_ex(socket.gethostname())
        for ip in ips:
            if ip and not ip.startswith("127.") and ip not in addrs:
                addrs.append(ip)
    except OSError:
        pass
    # Routing trick: no packet is actually sent, this just picks the
    # interface address the OS would use to reach the internet.
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        if ip and not ip.startswith("127.") and ip not in addrs:
            addrs.insert(0, ip)
    except OSError:
        pass
    return addrs


def banner(host, port):
    lines = [
        "",
        "=" * 58,
        "  Sengled Remote bridge is running",
        "=" * 58,
        "  Open one of these on your phone (same home Wi-Fi):",
    ]
    shown = lan_addresses()
    for ip in shown:
        lines.append(f"    http://{ip}:{port}/")
    lines.append(f"    http://127.0.0.1:{port}/   (this computer only)")
    lines += [
        "",
        "  This only works on your home network. The bulbs and the",
        "  phone must be on the same Wi-Fi, and this program has to",
        "  stay running while you use it.",
        "  Press Ctrl+C to stop.",
        "=" * 58,
        "",
    ]
    print("\n".join(lines), flush=True)


class Server(ThreadingHTTPServer):
    """Threaded HTTP server: one stuck or abandoned connection can never
    block the page load or the API. Client disconnects (broken pipe,
    connection reset/aborted) are swallowed silently instead of printing
    tracebacks; anything else still goes to the default error handler."""

    daemon_threads = True

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError,
                            ConnectionAbortedError)):
            return  # client hung up; nothing to report
        super().handle_error(request, client_address)


def run_server(host, port):
    server = Server((host, port), Handler)
    banner(host, server.server_address[1])
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[bridge] stopped", flush=True)
    finally:
        server.server_close()
    return 0


# --- self test -----------------------------------------------------------

def _http(method, url, payload=None, timeout=10):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def selftest():
    failures = []

    def check(name, cond, detail=""):
        print(f"[selftest] {'PASS' if cond else 'FAIL'}: {name} {detail}", flush=True)
        if not cond:
            failures.append(name)

    server = Server(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"
    print(f"[selftest] server on {base}", flush=True)
    try:
        # 1. The page is served.
        status, body = _http("GET", base + "/")
        check("GET / serves the page", status == 200 and "Sengled Remote" in body,
              f"(status {status}, {len(body)} bytes)")

        # 2. Discovery runs and returns clean JSON (empty list is fine here).
        status, body = _http("GET", base + "/api/discover", timeout=15)
        try:
            data = json.loads(body)
            ok = status == 200 and data.get("ok") is True and isinstance(data.get("bulbs"), list)
            detail = f"(status {status}, {len(data.get('bulbs', []))} bulb(s))"
        except ValueError:
            ok, detail = False, f"(status {status}, body not JSON)"
        check("GET /api/discover returns a bulb list", ok, detail)

        # 3. A non-allowlisted func is rejected with a clean JSON error.
        status, body = _http("POST", base + "/api/cmd",
                             {"ip": "192.0.2.1", "func": "rm_rf_everything", "param": {}})
        try:
            data = json.loads(body)
            ok = data.get("ok") is False and "allowlist" in data.get("error", "")
        except ValueError:
            ok = False
        check("POST /api/cmd rejects a non-allowlisted func", ok, f"(status {status})")

        # 4. An allowlisted command to an unreachable IP returns a clean error.
        status, body = _http("POST", base + "/api/cmd",
                             {"ip": "192.0.2.1", "func": "set_device_switch",
                              "param": {"switch": 1}}, timeout=15)
        try:
            data = json.loads(body)
            ok = status == 200 and data.get("ok") is False and bool(data.get("error"))
            detail = f"(status {status}, error: {data.get('error', '')[:60]}...)"
        except ValueError:
            ok, detail = False, f"(status {status}, body not JSON)"
        check("POST /api/cmd to unreachable bulb errors cleanly", ok, detail)

        # 5. Status for an unreachable bulb errors cleanly, no crash.
        status, body = _http("GET", base + "/api/status?ip=192.0.2.1", timeout=15)
        try:
            data = json.loads(body)
            ok = data.get("ok") is False and bool(data.get("error"))
        except ValueError:
            ok = False
        check("GET /api/status unreachable bulb errors cleanly", ok, f"(status {status})")

        # 6. Status with no ip is a clean 400.
        status, body = _http("GET", base + "/api/status")
        try:
            data = json.loads(body)
            ok = status == 400 and data.get("ok") is False
        except ValueError:
            ok = False
        check("GET /api/status without ip is a clean 400", ok, f"(status {status})")

        # 7. Bad JSON body is a clean 400.
        req = urllib.request.Request(base + "/api/cmd", data=b"{not json",
                                     headers={"Content-Type": "application/json"},
                                     method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                status, body = resp.status, resp.read().decode()
        except urllib.error.HTTPError as e:
            status, body = e.code, e.read().decode()
        try:
            data = json.loads(body)
            ok = status == 400 and data.get("ok") is False
        except ValueError:
            ok = False
        check("POST /api/cmd with bad JSON is a clean 400", ok, f"(status {status})")
    finally:
        server.shutdown()
        server.server_close()

    if failures:
        print(f"[selftest] FAILED: {len(failures)} check(s): {failures}", flush=True)
        return 1
    print("[selftest] ALL CHECKS PASSED", flush=True)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Sengled Remote bridge")
    ap.add_argument("--host", default="0.0.0.0", help="bind address (default 0.0.0.0)")
    ap.add_argument("--port", type=int, default=8787, help="port (default 8787)")
    ap.add_argument("--selftest", action="store_true",
                    help="run built-in checks against a throwaway server and exit")
    args = ap.parse_args(argv)
    if args.selftest:
        return selftest()
    return run_server(args.host, args.port)


if __name__ == "__main__":
    sys.exit(main())
