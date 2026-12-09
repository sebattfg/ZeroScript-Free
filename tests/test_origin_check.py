#!/usr/bin/env python3
"""Origin check for the bridge WebSocket (regression test for the CSWSH hole).

Starts bridge.py on a scratch port, then connects four clients:

  1. allowed origin (chat.deepseek.com)      -> must be accepted
  2. foreign origin (evil.example)           -> must be rejected (close 1008)
  3. lookalike origin (chat.deepseek.com.evil.example) -> rejected
  4. no Origin header (CLI client)           -> must be accepted

Run directly:  python3 tests/test_origin_check.py
Requires: websockets (already a bridge dependency), and a free local port.
"""
import asyncio
import json
import os
import socket
import subprocess
import sys
import time

try:
    import websockets
except ImportError:  # pragma: no cover
    print("SKIP: websockets not installed")
    raise SystemExit(0)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRIDGE = os.path.join(ROOT, "bridge.py")


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


from contextlib import asynccontextmanager


@asynccontextmanager
async def connect(port, headers):
    """websockets renamed extra_headers -> additional_headers in 13.0."""
    url = f"ws://127.0.0.1:{port}"
    if headers is None:
        async with websockets.connect(url, open_timeout=5) as ws:
            yield ws
        return
    try:
        async with websockets.connect(url, additional_headers=headers, open_timeout=5) as ws:
            yield ws
    except TypeError:
        async with websockets.connect(url, extra_headers=headers, open_timeout=5) as ws:
            yield ws


async def probe(port, origin):
    """Return ('accepted', payload) or ('rejected', close_code)."""
    headers = {"Origin": origin} if origin is not None else None
    try:
        async with connect(port, headers) as ws:
            raw = await asyncio.wait_for(ws.recv(), timeout=8)
            return "accepted", json.loads(raw)
    except websockets.exceptions.ConnectionClosed as e:
        return "rejected", e.code
    except Exception as e:                     # noqa: BLE001 - report anything else
        return "error", repr(e)


async def main():
    port = free_port()
    env = dict(os.environ, ZS_BRIDGE_PORT=str(port))
    proc = subprocess.Popen([sys.executable, BRIDGE], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        # wait for the listener
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            print("FAIL: bridge did not start")
            return 1

        cases = [
            ("https://chat.deepseek.com", "accepted"),
            ("https://chatgpt.com", "accepted"),
            ("https://evil.example", "rejected"),
            ("https://chat.deepseek.com.evil.example", "rejected"),
            ("http://chat.deepseek.com", "rejected"),      # scheme matters
            ("chrome-extension://abcdefghijklmnop", "accepted"),  # the extension itself
            (None, "accepted"),                            # not a browser page
        ]
        failed = 0
        for origin, want in cases:
            got, detail = await probe(port, origin)
            ok = got == want
            failed += 0 if ok else 1
            label = origin if origin is not None else "<no Origin>"
            print(f"{'PASS' if ok else 'FAIL'}  {label:<42} -> {got} ({detail if not ok else 'ok'})")
        print(f"\n{'ALL PASS' if not failed else str(failed) + ' FAILED'}")
        return 1 if failed else 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))