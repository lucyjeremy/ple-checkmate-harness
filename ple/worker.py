"""Runs one document function in a process of its own.

Drawings come from strangers and the libraries that read them are native code:
a crash, a hang or a memory spike must cost one tool call, not the whole task.

    echo '["pdf_text", "/tmp/a.pdf", "1-3"]' | python -m ple.worker
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import sys
from typing import Any

FUNCTIONS = (
    "pdf_info", "pdf_text", "pdf_search", "pdf_render", "image_view", "dxf_info", "dxf_text", "dxf_render",
    "document_text", "check_file",
)
TIMEOUT_SEC = 240
MEMORY_BYTES = 2_500_000_000  # of the serve container's 4 GB
ROOT = str(pathlib.Path(__file__).resolve().parent.parent)


async def call(function: str, path: pathlib.Path, *args: Any) -> Any:
    """Runs `function(path, *args)` in a worker; raises `DocError` on failure."""
    from ple.docs import DocError

    env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "ple.worker", cwd=ROOT, env=env,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(
            proc.communicate(json.dumps([function, str(path), *args]).encode()), TIMEOUT_SEC
        )
    except asyncio.TimeoutError:
        raise DocError(f"{function} took over {TIMEOUT_SEC} s; try a smaller region or work on the file with bash") from None
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    try:
        reply = json.loads(out.decode("utf-8").rsplit("\n", 1)[-1])
    except ValueError:
        tail = err.decode("utf-8", "replace").strip()[-300:]
        raise DocError(f"{function} crashed (exit {proc.returncode}): {tail}") from None
    if "error" in reply:
        raise DocError(reply["error"])
    return reply["value"]


def main() -> None:
    if sys.platform == "linux":
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))
    from ple import docs, gate

    function, path, *args = json.loads(sys.stdin.buffer.read())
    assert function in FUNCTIONS
    module = gate if function == "check_file" else docs
    try:
        reply = {"value": getattr(module, function)(pathlib.Path(path), *args)}
    except docs.DocError as exc:
        reply = {"error": str(exc)}
    except MemoryError:
        reply = {"error": f"{function} ran out of memory; try a smaller region"}
    sys.stdout.buffer.write(("\n" + json.dumps(reply)).encode("utf-8"))


if __name__ == "__main__":
    main()
