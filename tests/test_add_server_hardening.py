#!/usr/bin/env python3
"""Command gate + add_server input validation (regression test for the RCE).

The origin check stops *foreign* pages. It still lets the eight provider
origins in, and a page on one of those can open its own socket - so "who may
mutate" is decided by connection class, not by URL, and every field that lands
in config.json is validated before it is written.

Two layers, both offline except for a loopback socket:

  unit  - origin_is_page / may_mutate / _token_ok / config_add_server rules,
          with CONFIG_PATH pointed at a temp file
  live  - a real bridge on a scratch port in a scratch directory:
            page origin + add_server            -> error, config unchanged
            page origin + ping                  -> pong (read-only is not mute)
            extension + add_server, no token    -> error (token is configured)
            extension + add_server + bad token  -> error

Run directly:  python3 tests/test_add_server_hardening.py
Requires: websockets (a bridge dependency) and a free loopback port.
"""
import asyncio
import importlib.util
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRIDGE = os.path.join(ROOT, "bridge.py")

passed = failed = 0


def check(label, cond, detail=None):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS  {label}")
    else:
        failed += 1
        print(f"FAIL  {label}{('  <- ' + str(detail)) if detail is not None else ''}")


def load_bridge():
    """Import bridge.py without running main()."""
    spec = importlib.util.spec_from_file_location("zs_bridge", BRIDGE)
    if spec is None or spec.loader is None:      # pragma: no cover
        raise SystemExit(f"could not load {BRIDGE}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeWS:
    """Just enough of a websockets connection for the origin helpers."""

    def __init__(self, origin):
        self.request_headers = {} if origin is None else {"Origin": origin}


# ── unit layer ───────────────────────────────────────────────────────────
def unit(br):
    print("\n-- connection class --")
    check("page origin detected", br.origin_is_page(FakeWS("https://chat.deepseek.com")))
    check("http origin is a page too", br.origin_is_page(FakeWS("http://127.0.0.1:8000")))
    check("extension is not a page", not br.origin_is_page(FakeWS("chrome-extension://abcdef")))
    check("no Origin is not a page", not br.origin_is_page(FakeWS(None)))
    check("lookalike host is still a page",
          br.origin_is_page(FakeWS("https://chat.deepseek.com.evil.example")))

    print("\n-- may_mutate, no token configured --")
    os.environ.pop("ZS_BRIDGE_TOKEN", None)
    check("page cannot mutate (allowed provider page)",
          not br.may_mutate(FakeWS("https://chat.deepseek.com"), {"type": "add_server"}))
    check("page cannot mutate even with a token field",
          not br.may_mutate(FakeWS("https://chatgpt.com"), {"token": "x"}))
    check("extension may mutate", br.may_mutate(FakeWS("chrome-extension://abcdef"), {}))
    check("local client (no Origin) may mutate", br.may_mutate(FakeWS(None), {}))
    check("mutating set covers the RCE sink",
          {"add_server", "remove_server", "restart_mcp", "call_tool"} <= br.MUTATING_TYPES)

    print("\n-- may_mutate, token configured --")
    os.environ["ZS_BRIDGE_TOKEN"] = "s3cret"
    try:
        check("extension without token is refused",
              not br.may_mutate(FakeWS("chrome-extension://abcdef"), {"type": "add_server"}))
        check("extension with wrong token is refused",
              not br.may_mutate(FakeWS("chrome-extension://abcdef"), {"token": "nope"}))
        check("extension with right token is allowed",
              br.may_mutate(FakeWS("chrome-extension://abcdef"), {"token": "s3cret"}))
        check("local client with right token is allowed",
              br.may_mutate(FakeWS(None), {"token": "s3cret"}))
        check("page with the right token is still refused",
              not br.may_mutate(FakeWS("https://chat.deepseek.com"), {"token": "s3cret"}))
        check("non-string token is refused", not br._token_ok({"token": 12345}))
        check("empty token is refused", not br._token_ok({"token": ""}))
    finally:
        os.environ.pop("ZS_BRIDGE_TOKEN", None)

    print("\n-- config_add_server validation --")
    tmp = tempfile.mkdtemp(prefix="zs-cfg-")
    old = br.CONFIG_PATH
    br.CONFIG_PATH = os.path.join(tmp, "config.json")
    try:
        bad = [
            (("", "cmd"), "empty id"),
            (("   ", "cmd"), "blank id"),
            (("roblox", "cmd"), "primary server"),
            (("../../evil", "cmd"), "path traversal in id"),
            (("a\\b", "cmd"), "backslash in id"),
            (("ok", ""), "empty command"),
            (("ok", None), "missing command"),
            (("ok", "calc.exe\nrm -rf /"), "newline in command"),
            (("ok", "cmd", "not-a-list"), "args not a list"),
            (("ok", "cmd", ["ok", 5]), "non-string arg"),
            (("ok", "cmd", ["ok", "bad\narg"]), "newline in arg"),
            (("ok", "cmd", [], {"K": {"nested": 1}}), "nested env"),
            (("ok", "cmd", [], {"K\n": "v"}), "control char in env key"),
            (("x" * 65, "cmd"), "id too long"),
        ]
        for argv, label in bad:
            ok, err = br.config_add_server(*argv)
            check(f"rejects {label}", ok is False and isinstance(err, str), err)

        ok, err = br.config_add_server("good", "npx", ["-y", "some-mcp"], {"K": "v"})
        check("accepts a well-formed server", ok is True and err is None, err)
        with open(br.CONFIG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
        check("written spec is intact",
              cfg["mcpServers"]["good"] == {"command": "npx", "args": ["-y", "some-mcp"], "env": {"K": "v"}},
              cfg.get("mcpServers"))
        if os.name == "posix":
            mode = stat.S_IMODE(os.stat(br.CONFIG_PATH).st_mode)
            check("config.json is owner-only", mode == 0o600, oct(mode))
        ok, err = br.config_remove_server("good")
        check("remove works on a plain id", ok is True, err)
        ok, err = br.config_remove_server("roblox")
        check("remove refuses the primary server", ok is False, err)
        ok, err = br.config_remove_server(42)
        check("remove rejects a non-string id", ok is False, err)
    finally:
        br.CONFIG_PATH = old
        shutil.rmtree(tmp, ignore_errors=True)


# ── live layer ───────────────────────────────────────────────────────────
def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


async def connect(url, origin):
    import websockets
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def ctx():
        if origin is None:
            async with websockets.connect(url, open_timeout=5) as ws:
                yield ws
            return
        headers = {"Origin": origin}
        try:
            async with websockets.connect(url, additional_headers=headers, open_timeout=5) as ws:
                yield ws
        except TypeError:  # websockets < 13
            async with websockets.connect(url, extra_headers=headers, open_timeout=5) as ws:
                yield ws
    return ctx()


async def say(url, origin, msg, want_type):
    """Send one message, return the next payload of type want_type."""
    try:
        async with await connect(url, origin) as ws:
            hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
            if hello.get("type") != "connected":
                return {"error": f"unexpected greeting: {hello.get('type')}"}
            await ws.send(json.dumps(msg))
            for _ in range(3):
                raw = await asyncio.wait_for(ws.recv(), timeout=15)
                payload = json.loads(raw)
                if payload.get("type") == want_type:
                    return payload
            return {"error": "no matching reply"}
    except Exception as e:  # noqa: BLE001 - report anything else
        return {"error": repr(e)}


async def live():
    try:
        import websockets  # noqa: F401
    except ImportError:
        print("\nSKIP live layer: websockets not installed")
        return

    work = tempfile.mkdtemp(prefix="zs-gate-")
    os.makedirs(os.path.join(work, "logs"), exist_ok=True)
    shutil.copy2(BRIDGE, os.path.join(work, "bridge.py"))
    cfg_path = os.path.join(work, "config.json")
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump({"mcpServers": {}}, f)

    port = free_port()
    env = dict(os.environ, ZS_BRIDGE_PORT=str(port), ZS_BRIDGE_TOKEN="s3cret")
    proc = subprocess.Popen([sys.executable, os.path.join(work, "bridge.py")], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = f"ws://127.0.0.1:{port}"
    try:
        for _ in range(120):
            if proc.poll() is not None:
                check("bridge stayed up", False, f"exited {proc.returncode}")
                return
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            check("bridge started", False, "no listener")
            return

        add = {"type": "add_server", "id": 1, "server_id": "pwn",
               "command": "calc.exe", "args": []}
        r = await say(url, "https://chat.deepseek.com", add, "error")
        check("page origin gets an error for add_server", r.get("type") == "error", r)
        check("error names the blocked command", "add_server" in str(r.get("error")), r.get("error"))
        with open(cfg_path, encoding="utf-8") as f:
            disk = json.load(f)
        check("page origin changed nothing on disk", disk["mcpServers"] == {}, disk)
        check("bridge did not restart", proc.poll() is None, f"exit {proc.poll()}")

        r = await say(url, "https://chatgpt.com", {"type": "ping", "id": 2}, "pong")
        check("page origin can still ping", r.get("type") == "pong", r)

        r = await say(url, "chrome-extension://abcdef", add, "error")
        check("extension without a token is refused", r.get("type") == "error", r)
        with open(cfg_path, encoding="utf-8") as f:
            check("still nothing on disk", json.load(f)["mcpServers"] == {})

        r = await say(url, "chrome-extension://abcdef",
                      dict(add, token="wrong"), "error")
        check("extension with a wrong token is refused", r.get("type") == "error", r)
        with open(cfg_path, encoding="utf-8") as f:
            check("wrong token wrote nothing", json.load(f)["mcpServers"] == {})
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(work, ignore_errors=True)


def main():
    br = load_bridge()
    unit(br)
    asyncio.run(live())
    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
