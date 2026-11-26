#!/usr/bin/env python3
"""AevumFlow Relayer — gasless invoice escrow agent for Gno.land (onyx-1).

The relayer holds an agent key and executes realm calls on behalf of API
callers, so end users never need GNOT for gas. Every action maps 1:1 to a
realm call:

    POST /invoice                 -> CreateInvoice(amount, memo, deliverInSec)
    POST /invoice/<id>/fund       -> Fund(id)          (send envelope attached)
    POST /invoice/<id>/settle     -> Settle(id)
    POST /invoice/<id>/refund     -> Refund(id)
    GET  /invoice/<id>            -> GetInvoice(id)     (read-only, no gas)
    GET  /invoices                -> Render("")         (read-only, no gas)
    GET  /health                  -> relayer status + agent balance

All broadcasts are serialized through a lock: gnokey reads the account
sequence at sign time, so two concurrent broadcasts would collide.

Run:
    GNOKEY_PASS=... python3 relayer.py --port 8810
The passphrase is read from $GNOKEY_PASS, falling back to the first line
of /root/.secrets/gno_aevum.key. It is never logged.
"""

import argparse
import json
import os
import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# --- chain configuration -----------------------------------------------------
PKGPATH = "gno.land/r/g1whjsq53u7nlpzp3lqx8pugma4jad5u6n6wz5rm/aevumflow"
REMOTE = "https://rpc.onyx.testnets.gno.land:443"
CHAINID = "onyx-1"
KEYNAME = "aevum"
GAS_FEE = "1000000ugnot"
GAS_WANTED = "8000000"
SECRETS_FALLBACK = "/root/.secrets/gno_aevum.key"

_broadcast_lock = threading.Lock()


def key_pass() -> str:
    p = os.environ.get("GNOKEY_PASS")
    if p:
        return p
    with open(SECRETS_FALLBACK) as f:
        return f.readline().strip()


def _run(cmd: list, stdin_data: str = "") -> dict:
    """Run a gnokey command; return {ok, output}."""
    try:
        r = subprocess.run(
            cmd,
            input=stdin_data,
            capture_output=True,
            text=True,
            timeout=90,
        )
        out = (r.stdout or "") + (r.stderr or "")
        return {"ok": r.returncode == 0, "output": out.strip()}
    except subprocess.TimeoutExpired:
        return {"ok": False, "output": "gnokey timeout"}


def gnokey(args: list, use_pass: bool = True) -> dict:
    cmd = ["/opt/gno/bin/gnokey"] + args
    if use_pass:
        return _run(cmd, stdin_data=key_pass() + "\n")
    return _run(cmd, stdin_data="")


def tx_call(func: str, args: list, send: str = "") -> dict:
    """Broadcast MsgCall against the realm, signed by the agent key."""
    with _broadcast_lock:
        cmd = [
            "maketx", "call",
            "-pkgpath", PKGPATH,
            "-func", func,
        ]
        for a in args:
            cmd += ["-args", a]
        if send:
            cmd += ["-send", send]
        cmd += [
            "-gas-fee", GAS_FEE,
            "-gas-wanted", GAS_WANTED,
            "-broadcast",
            "--chainid", CHAINID,
            "--remote", REMOTE,
            KEYNAME,
            "--insecure-password-stdin",
        ]
        return gnokey(cmd)


def qeval(expr: str) -> dict:
    return gnokey([
        "query", "vm/qeval",
        "--data", f"{PKGPATH}.{expr}",
        "--remote", REMOTE,
    ], use_pass=False)


def parse_qeval(res: dict):
    """qeval prints '<output>' for expressions; pull the value out."""
    if not res["ok"]:
        return None, res["output"]
    m = re.search(r"(?:^|\n)data:\s*(.+)", res["output"])
    if not m:
        return None, res["output"]
    raw = m.group(1).strip()
    # gno prints values like "(0 uint64)", "(\"x\" string)",
    # "(\"g1...\" .uverse.address)"
    num = re.match(r"\((-?\d+)(?:\s+\w+)?\)$", raw)
    if num:
        return num.group(1), None
    typed = re.match(r'^\("(.*?)"(?:\s+[\w.]+)?\)$', raw)
    if typed:
        return typed.group(1), None
    if raw.startswith('"') and raw.endswith('"'):
        return raw[1:-1], None
    return raw, None


# --- handlers -----------------------------------------------------------------

def h_create(body: dict) -> dict:
    amount = int(body.get("amount", 0))
    memo = str(body.get("memo", ""))[:140]
    deliver_in = int(body.get("deliver_in_sec", 3600))
    if amount <= 0:
        return {"error": "amount must be > 0"}
    if deliver_in <= 0:
        return {"error": "deliver_in_sec must be > 0"}
    before = _invoice_count()
    res = tx_call("CreateInvoice", [str(amount), memo, str(deliver_in)])
    if not res["ok"]:
        return {"error": res["output"]}
    # the tx result does not expose the return value; read the new head id
    for _ in range(6):
        time.sleep(1.5)
        after = _invoice_count()
        if after is not None and after != before and (after or 0) > (before or 0):
            return {"ok": True, "invoice_id": after}
    return {"ok": True, "invoice_id": None, "note": "created; id not yet readable", "raw": res["output"][-300:]}


def _invoice_count():
    val, err = parse_qeval(qeval("InvoiceCount()"))
    if err:
        return None
    try:
        return int(val)
    except ValueError:
        return None


def h_fund(invoice_id: str, body: dict) -> dict:
    inv = h_get(invoice_id)
    if "error" in inv:
        return inv
    amount = inv["amount"]
    res = tx_call("Fund", [invoice_id], send=f"{amount}ugnot")
    if not res["ok"]:
        return {"error": res["output"]}
    return {"ok": True, "invoice_id": int(invoice_id), "escrowed": f"{amount}ugnot"}


def h_simple(invoice_id: str, func: str) -> dict:
    res = tx_call(func, [invoice_id])
    if not res["ok"]:
        return {"error": res["output"]}
    return {"ok": True, "invoice_id": int(invoice_id), "action": func.lower()}


def h_get(invoice_id: str) -> dict:
    out = {}
    for field, cast in (("ID", int), ("Amount", int), ("Status", int),
                        ("Memo", str), ("Issuer", str), ("Payer", str)):
        val, err = parse_qeval(qeval(f"GetInvoice({invoice_id}).{field}"))
        if err:
            return {"error": err}
        out[field.lower()] = cast(val.strip('"')) if cast is not str else val.strip('"')
    names = {0: "Created", 1: "Funded", 2: "Settled", 3: "Refunded"}
    out["status_name"] = names.get(out["status"], "?")
    out["fee"] = out["amount"] * 100 // 10000
    return out


def h_list() -> dict:
    res = qeval('Render("")')
    if not res["ok"]:
        return {"error": res["output"]}
    return {"render": res["output"]}


def h_health() -> dict:
    count = _invoice_count()
    return {
        "ok": True,
        "agent": "g1whjsq53u7nlpzp3lqx8pugma4jad5u6n6wz5rm",
        "realm": PKGPATH,
        "invoice_count": count,
        "chainid": CHAINID,
    }


# --- http server ---------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, obj: dict):
        body = json.dumps(obj, indent=2).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n))
        except json.JSONDecodeError:
            return {}

    def do_GET(self):
        p = self.path.rstrip("/")
        if p == "/health":
            self._send(200, h_health())
        elif p == "/invoices":
            self._send(200, h_list())
        elif p.startswith("/invoice/"):
            self._send(200, h_get(p.split("/")[2]))
        else:
            self._send(404, {"error": "unknown route"})

    def do_POST(self):
        p = self.path.rstrip("/")
        body = self._body()
        parts = p.strip("/").split("/")
        try:
            if p == "/invoice":
                self._send(200, h_create(body))
            elif len(parts) == 3 and parts[0] == "invoice":
                inv, action = parts[1], parts[2]
                if action == "fund":
                    self._send(200, h_fund(inv, body))
                elif action == "settle":
                    self._send(200, h_simple(inv, "Settle"))
                elif action == "refund":
                    self._send(200, h_simple(inv, "Refund"))
                else:
                    self._send(404, {"error": "unknown action"})
            else:
                self._send(404, {"error": "unknown route"})
        except Exception as e:  # never leak a traceback without a JSON body
            self._send(500, {"error": str(e)})

    def log_message(self, fmt, *args):
        pass  # keep stdout clean for the service log


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8810)
    ap.add_argument("--host", default="127.0.0.1")
    a = ap.parse_args()
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    print(f"aevumflow relayer on {a.host}:{a.port} -> {PKGPATH}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
