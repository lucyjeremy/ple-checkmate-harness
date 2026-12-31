"""A small stand-in for the evaluator: runs the harness's requests in a folder."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import pathlib
import shutil
import subprocess
from typing import Any

import websockets

BASH = shutil.which("bash") or "bash"
if os.name == "nt":  # System32's bash is WSL; the tests need Git's
    BASH = r"C:\Program Files\Git\bin\bash.exe"


def host_path(path: str) -> pathlib.Path:
    if os.name != "nt":
        return pathlib.Path(path)
    return pathlib.Path(subprocess.run([BASH, "-c", 'cygpath -w "$0"', path], capture_output=True, text=True).stdout.strip())


def posix(path: pathlib.Path) -> str:
    if os.name != "nt":
        return str(path)
    return subprocess.run([BASH, "-c", 'cygpath -u "$0"', str(path)], capture_output=True, text=True).stdout.strip()


async def run_task(
    url: str, instruction: str, workdir: pathlib.Path, seconds: float = 600, cancel_after: float | None = None
) -> dict[str, Any]:
    """Plays one task; returns the closing message, the logs and the usage."""
    cwd = posix(workdir)
    logs: list[str] = []
    usage: list[dict[str, Any]] = []

    async def answer(ws: Any, m: dict[str, Any]) -> None:
        rid, out = m["id"], {}
        if m["type"] == "exec":
            proc = await asyncio.create_subprocess_exec(
                BASH, "-c", m["command"], cwd=str(workdir),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            )
            try:
                data, _ = await asyncio.wait_for(proc.communicate(), m.get("timeout_sec", 120))
                text = data.decode("utf-8", "replace")
                out = {"exit_code": proc.returncode, "output": text[:100_000], "truncated": len(text) > 100_000}
            except asyncio.TimeoutError:
                proc.kill()
                out = {"exit_code": 124, "output": "", "timed_out": True, "truncated": False}
        else:
            path = m["path"] if m["path"].startswith("/") else f"{cwd}/{m['path']}"
            p = await asyncio.to_thread(host_path, path)
            try:
                if m["type"] == "read_file":
                    data = p.read_bytes()
                    out = {
                        "ok": True, "size": len(data), "truncated": len(data) > 10_000_000,
                        "content_b64": base64.b64encode(data[:10_000_000]).decode(),
                    }
                else:
                    p.parent.mkdir(parents=True, exist_ok=True)
                    with p.open("ab" if m.get("append") else "wb") as fh:
                        fh.write(base64.b64decode(m["content_b64"]))
                    out = {"ok": True, "size": p.stat().st_size}
            except OSError as exc:
                out = {"ok": False, "error": str(exc)}
        await ws.send(json.dumps({"type": "result", "id": rid, **out}))

    async with websockets.connect(url, max_size=16 << 20, ping_interval=None) as ws:
        await ws.send(json.dumps({
            "type": "task", "protocol": 1, "session": "t", "instruction": instruction, "workdir": cwd,
            "limits": {"agent_timeout_sec": seconds}, "mcp_servers": [],
        }))

        async def cancel() -> None:
            await asyncio.sleep(cancel_after or 0)
            await ws.send(json.dumps({"type": "cancel", "reason": "timeout"}))

        tasks = {asyncio.create_task(cancel())} if cancel_after else set()
        async for frame in ws:
            m = json.loads(frame)
            if m["type"] in ("done", "error"):
                return {**m, "logs": logs, "usage": usage}
            if m["type"] == "log":
                logs.append(m["text"])
            elif m["type"] == "usage":
                usage.append(m)
            else:
                tasks.add(asyncio.create_task(answer(ws, m)))
    raise AssertionError("the harness closed the socket without done")
