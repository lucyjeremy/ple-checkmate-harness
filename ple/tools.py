"""The tools the model gets, and the harness's own access to the task container."""

from __future__ import annotations

import base64
import json
import os
import pathlib
import posixpath
import re
import shlex
import tempfile
import time
from typing import Any

import taskbridge
from ple import docs, worker
from ple.config import Settings
from ple.llm import Call, image_part, text_part

RESULT_CHARS = 30_000
WORK = os.environ.get("PLE_WORK") or "/tmp/ple"  # scratch in the task container, outside every deliverable path
REGISTER = f"{WORK}/register.md"
READ_CHUNK = 9_000_000
# MCP tools whose names suggest they change something: kept from reviewers.
MUTATING = re.compile(
    r"(^|[_\-.])(create|update|delete|remove|send|write|add|set|edit|move|rename|upload|insert|append|reply|post"
    r"|draft|save|submit|close|complete|assign|patch|put|replace|clear|import|execute|run|cancel|accept|archive)",
    re.I,
)


def spec(name: str, description: str, required: list[str], **props: Any) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "input_schema": {"type": "object", "properties": props, "required": required},
    }


S, I, B = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}
REGION = {
    "type": "array",
    "items": {"type": "number"},
    "description": "Crop [x0, y0, x1, y1] as fractions 0..1 from the top-left corner. Omit for the whole view.",
}

READ_TOOLS = [
    spec(
        "bash",
        "Run a bash command in the task container; returns the exit code and output. Each call is a new shell in the"
        " working directory: only files persist. Output over 30,000 characters is cut in the middle, so send long"
        " output to a file and read the part you need.",
        ["command"],
        command=S,
        timeout_sec={**I, "description": "Default 120, at most 600."},
    ),
    spec(
        "read_file",
        "Read a text file with line numbers.",
        ["path"],
        path=S,
        offset={**I, "description": "First line (default 1)."},
        limit={**I, "description": "Number of lines (default 1500)."},
    ),
    spec(
        "read_document",
        "Extract the text of a docx, xlsx, pptx, eml, csv or pdf file. For xlsx it lists every cell with its formula"
        " and stored value; narrow it with sheet and cells (A1:H40).",
        ["path"],
        path=S,
        sheet=S,
        cells=S,
    ),
    spec(
        "pdf",
        "Inspect a PDF. action=info: page count, sizes, whether pages have a text layer. action=text: text of the"
        " pages. action=search: where a string occurs, as regions you can pass to render. action=render: look at a"
        " page; use region to zoom, because small drawing text is only legible in a crop.",
        ["path", "action"],
        path=S,
        action={"type": "string", "enum": ["info", "text", "search", "render"]},
        pages={**S, "description": "Such as 3, 2-5 or 1,4. render shows one page."},
        query=S,
        region=REGION,
    ),
    spec("view_image", "Look at a PNG, JPEG, GIF, TIFF, WebP or BMP file.", ["path"], path=S, region=REGION),
    spec(
        "dxf",
        "Inspect a DXF drawing. action=info: units, layouts, layers, blocks, extents. action=text: text, attributes"
        " and dimensions with coordinates (query filters). action=render: look at a layout or a region of it.",
        ["path", "action"],
        path=S,
        action={"type": "string", "enum": ["info", "text", "render"]},
        layout={**S, "description": "Layout name; default is model space."},
        query=S,
        region=REGION,
    ),
]
WRITE_TOOLS = [
    spec(
        "write_file",
        "Create or overwrite a text file (parent directories are created); append=true adds to its end.",
        ["path", "content"],
        path=S,
        content=S,
        append=B,
    ),
    spec(
        "edit_file",
        "Replace exact text in a file. old_text must occur exactly once unless replace_all is true.",
        ["path", "old_text", "new_text"],
        path=S,
        old_text=S,
        new_text=S,
        replace_all=B,
    ),
]
MCP_TOOLS = [
    spec(
        "app_find",
        "Show the parameters of the project's application tools (mail, documents, calendars, trackers, CAD, ...)."
        " Search by words or by exact tool name.",
        ["query"],
        query=S,
    ),
    spec(
        "app_call",
        "Run one application tool by its full name, with its arguments.",
        ["tool", "arguments"],
        tool=S,
        arguments={"type": "object"},
    ),
]
FINISH = spec(
    "finish",
    "Submit the deliverables. The files are checked automatically: problems come back for you to fix. The summary"
    " may be graded with the files, so state the conclusions, key numbers with units, and each file's path.",
    ["summary", "deliverables"],
    summary=S,
    deliverables={
        "type": "array",
        "items": S,
        "description": "Absolute path of every file you produced or changed as an output.",
    },
    answers={
        **S,
        "description": "Only after a review: one line per finding number, saying what you changed, or why nothing, with"
        " the source. The next reviewer reads it; it is not part of the submission.",
    },
)
FINDING = {
    "type": "object",
    "properties": {
        "severity": {"type": "string", "enum": ["hard", "major", "minor"]},
        "basis": {
            "type": "string",
            "enum": ["shown", "open"],
            "description": "shown: a governing document settles it, or your calculation without an open assumption."
            " open: neither does.",
        },
        "requirement": {**S, "description": "What is required, and its source (file, page, clause)."},
        "location": {**S, "description": "Where the deliverable falls short."},
        "evidence": {**S, "description": "What you computed or read that shows it, with numbers."},
        "fix": S,
    },
    "required": ["severity", "basis", "requirement", "location", "evidence", "fix"],
}
REPORT = spec(
    "report",
    "Hand in your review. Call it once, at the end.",
    ["requirements_checked", "findings", "objective"],
    requirements_checked={
        "type": "array",
        "items": S,
        "description": "One line per binding requirement: pass, fail or unverifiable, and how you checked it.",
    },
    findings={"type": "array", "items": FINDING},
    objective={
        **S,
        "description": "If the task asks for the cheapest, smallest or best design: the objective, its present value,"
        " and the most promising concrete improvement. Otherwise write none.",
    },
)


def clip(text: str, limit: int = RESULT_CHARS) -> str:
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    return f"{text[:head]}\n[... {len(text) - limit} characters cut ...]\n{text[-(limit - head):]}"


class Toolbox:
    """Runs tool calls for one task."""

    PARALLEL = {"read_file", "read_document", "pdf", "view_image", "dxf", "app_find"}

    def __init__(self, session: taskbridge.Session, cfg: Settings):
        self.s, self.cfg = session, cfg
        self.cache = pathlib.Path(tempfile.mkdtemp(prefix="ple-"))
        self.apps: dict[str, tuple[taskbridge.MCPClient, dict[str, Any]]] = {}
        self._n = 0

    # -- container access -------------------------------------------------
    async def sh(self, command: str, timeout: int = 120) -> str:
        return (await self.s.exec(command, timeout))["output"]

    def abspath(self, path: str) -> str:
        return posixpath.normpath(posixpath.join(self.s.workdir, str(path)))

    async def fetch(self, path: str) -> bytes:
        """Reads a file of any size (the protocol returns at most 10 MB a read)."""
        path = self.abspath(path)
        got = await self.s.read_result(path)
        if not got.get("ok"):
            raise taskbridge.TaskError(got.get("error"))
        if not got.get("truncated"):
            return base64.b64decode(got["content_b64"])
        self._n += 1
        part, out = f"{WORK}/part{self._n}", []
        for i in range(int(got.get("size") or 0) // READ_CHUNK + 1):
            await self.s.exec(
                f"mkdir -p {WORK}; dd if={shlex.quote(path)} of={part} bs={READ_CHUNK} skip={i} count=1 2>/dev/null"
            )
            out.append(await self.s.read_file(part))
        await self.s.exec(f"rm -f {part}")
        return b"".join(out)

    async def local(self, path: str) -> pathlib.Path:
        """Copies a container file here, reusing the copy while it is unchanged."""
        path = self.abspath(path)
        stamp = (await self.sh(f"stat -L -c '%s-%Y-%i' {shlex.quote(path)} 2>&1")).strip()
        if not re.fullmatch(r"\d+-\d+-\d+", stamp):
            raise taskbridge.TaskError(f"no such file: {path}")
        if int(stamp.split("-")[0]) > 300_000_000:
            raise taskbridge.TaskError("the file is over 300 MB; work on it with bash")
        folder = self.cache / re.sub(r"\W", "_", f"{path}-{stamp}")[-150:]
        copy = folder / posixpath.basename(path)
        if not copy.exists():
            if sum(f.stat().st_size for f in self.cache.rglob("*") if f.is_file()) > 600_000_000:
                for old in [f for f in self.cache.rglob("*") if f.is_file()]:
                    old.unlink(missing_ok=True)
            data = await self.fetch(path)
            folder.mkdir(parents=True, exist_ok=True)
            tmp = folder / f".{time.monotonic_ns()}"
            tmp.write_bytes(data)
            tmp.replace(copy)
        return copy

    async def list_path(self, path: str) -> tuple[str, list[tuple[str, int, bool]]]:
        """Returns (kind, [(file, size, changed since the task started)])."""
        p = shlex.quote(self.abspath(path))
        out = await self.sh(
            f"if [ -L {p} ]; then echo link; elif [ -d {p} ]; then echo dir; elif [ -f {p} ]; then echo file;"
            f" else echo missing; fi; [ -L {p} ] || {{ find {p} -type f -newer {WORK}/start -printf '1 %s %p\\n';"
            f" find {p} -type f ! -newer {WORK}/start -printf '0 %s %p\\n'; }} 2>/dev/null | head -400"
        )
        lines = out.splitlines()
        files = []
        for line in lines[1:]:
            new, size, name = line.split(" ", 2)
            files.append((name, int(size), new == "1"))
        return (lines[0] if lines else "missing"), files

    async def digest(self, files: list[str]) -> str:
        if not files:
            return ""
        try:
            return await self.sh("sha256sum " + " ".join(map(shlex.quote, files)) + " 2>&1")
        except taskbridge.TaskError as exc:
            return f"unknown: {exc}"

    async def snapshot(self, name: str, files: list[str]) -> bool:
        """Saves the deliverables so that a later round can be undone."""
        try:
            await self.s.write_file(f"{WORK}/{name}.lst", "\n".join(files) + "\n")
            got = await self.s.exec(f"tar -cPf {WORK}/{name}.tar -T {WORK}/{name}.lst", 300)
        except taskbridge.TaskError:
            return False
        return got["exit_code"] in (0, 1)  # 1: a file was still being written; the archive is complete

    async def restore(self, name: str) -> bool:
        try:
            return (await self.s.exec(f"tar -xPf {WORK}/{name}.tar", 300))["exit_code"] == 0
        except taskbridge.TaskError:
            return False

    # -- start-up ---------------------------------------------------------
    async def survey(self) -> str:
        """Describes the container once, so the model need not spend turns on it."""
        script = f"""mkdir -p {WORK}; touch {WORK}/start
echo "user: $(id -un)  cwd: $(pwd)  cpus: $(nproc)  memory: $(free -m 2>/dev/null | awk '/Mem/{{print $2" MB"}}')"
echo "tools: $(for t in python3 node soffice libreoffice pdftotext pdftoppm tesseract gcc jq zip git java; do command -v $t >/dev/null && printf '%s ' $t; done)"
python3 - <<'PY' 2>/dev/null
import sys, importlib.util as u
names = "numpy scipy pandas sympy shapely networkx openpyxl xlsxwriter docx pptx lxml reportlab matplotlib PIL pypdf pdfplumber fitz ezdxf ifcopenshell trimesh ortools pulp cvxpy pint".split()
print("python", sys.version.split()[0], "with:", " ".join(n for n in names if u.find_spec(n)))
PY
echo "files under $(pwd):"
find . -type f -not -path '*/.git/*' -not -path '*/node_modules/*' -printf '%s\\t%P\\n' 2>/dev/null | sort -k2 | head -400
echo "total files: $(find . -type f -not -path '*/.git/*' 2>/dev/null | wc -l)"
"""
        try:
            return clip(await self.sh(script, 120), 24_000)
        except taskbridge.TaskError as exc:
            return f"(survey failed: {exc})"

    async def connect_apps(self) -> str:
        """Opens the task's MCP servers and returns a catalogue of their tools."""
        lines = []
        for server in self.s.mcp_servers:
            try:
                client = taskbridge.MCPClient(self.s, server["url"], client="ple-harness")
                await client.initialize()
                found = await client.list_tools()
            except (taskbridge.TaskError, taskbridge.MCPError) as exc:
                await self.s.log(f"MCP server {server.get('name')}: {exc}")
                lines.append(f"{server.get('name')}: not reachable ({str(exc)[:200]})")
                continue
            for t in found:
                full = f"{server['name']}.{t['name']}"
                self.apps[full] = (client, t)
                about = " ".join(t["description"].split())
                lines.append(f"{full}: {about[:140]}")
        text = "\n".join(lines)
        if len(text) > 24_000:  # hundreds of tools: list the names alone
            text = " ".join(self.apps)
        return clip(text, 24_000)

    # -- calls --------------------------------------------------------------
    async def run(self, call: Call, read_only: bool = False, max_sec: int = 600) -> tuple[list[dict[str, Any]], bool]:
        """Runs one call; every failure becomes text the model can act on. A command may take `max_sec`."""
        if call.error:
            return [text_part(call.error)], True
        handler = getattr(self, f"_t_{call.name}", None)
        if handler is None:
            return [text_part(f"there is no tool named {call.name}")], True
        try:
            extra = {"app_call": (read_only,), "bash": (max_sec,)}.get(call.name, ())
            return await handler(call.args, *extra), False
        except KeyError as exc:
            return [text_part(f"missing argument {exc}")], True
        except (taskbridge.TaskError, taskbridge.MCPError, docs.DocError, TypeError, ValueError, OSError) as exc:
            return [text_part(f"{type(exc).__name__}: {str(exc)[:2000]}")], True

    async def _t_bash(self, a: dict[str, Any], max_sec: int) -> list[dict[str, Any]]:
        r = await self.s.exec(a["command"], min(int(a.get("timeout_sec") or 120), max_sec))
        late = " (timed out)" if r.get("timed_out") else ""
        return [text_part(clip(f"exit code {r['exit_code']}{late}\n{r['output']}"))]

    async def _t_read_file(self, a: dict[str, Any]) -> list[dict[str, Any]]:
        lines = (await self.fetch(a["path"])).decode("utf-8", "replace").splitlines()
        first = max(1, int(a.get("offset") or 1))
        chosen = lines[first - 1 : first - 1 + int(a.get("limit") or 1500)]
        body = "\n".join(f"{n}\t{line}" for n, line in enumerate(chosen, first))
        return [text_part(clip(f"[{len(lines)} lines]\n{body}"))]

    async def _t_write_file(self, a: dict[str, Any]) -> list[dict[str, Any]]:
        path = self.abspath(a["path"])
        size = await self.s.write_file(path, a["content"], bool(a.get("append")))
        return [text_part(f"{path} is now {size} bytes")]

    async def _t_edit_file(self, a: dict[str, Any]) -> list[dict[str, Any]]:
        path, old, new = self.abspath(a["path"]), a["old_text"], a["new_text"]
        text = (await self.fetch(path)).decode("utf-8")
        n = text.count(old) if old else 0
        if n == 0:
            raise ValueError("old_text was not found")
        if n > 1 and not a.get("replace_all"):
            raise ValueError(f"old_text occurs {n} times; add context or set replace_all")
        await self.s.write_file(path, text.replace(old, new))
        return [text_part(f"replaced {n} occurrence(s) in {path}")]

    async def _t_read_document(self, a: dict[str, Any]) -> list[dict[str, Any]]:
        path = await self.local(a["path"])
        return [text_part(clip(await worker.call("document_text", path, a.get("sheet"), a.get("cells"))))]

    def _picture(self, got: tuple[str, str, str]) -> list[dict[str, Any]]:
        data, media, caption = got
        return [text_part(caption), image_part(data, media)]

    def _need_vision(self) -> None:
        if not self.cfg.vision:
            raise docs.DocError("this model cannot see images; use the text and search actions")

    async def _t_pdf(self, a: dict[str, Any]) -> list[dict[str, Any]]:
        action = a["action"]
        path = await self.local(a["path"])
        if action == "info":
            return [text_part(clip(await worker.call("pdf_info", path)))]
        if action == "text":
            return [text_part(clip(await worker.call("pdf_text", path, a.get("pages"))))]
        if action == "search":
            return [text_part(clip(await worker.call("pdf_search", path, a.get("query"), a.get("pages"))))]
        if action == "render":
            self._need_vision()
            region = docs.region_of(a.get("region"))
            return self._picture(await worker.call("pdf_render", path, a.get("pages") or 1, region))
        raise ValueError("action is info, text, search or render")

    async def _t_view_image(self, a: dict[str, Any]) -> list[dict[str, Any]]:
        self._need_vision()
        path = await self.local(a["path"])
        return self._picture(await worker.call("image_view", path, docs.region_of(a.get("region"))))

    async def _t_dxf(self, a: dict[str, Any]) -> list[dict[str, Any]]:
        action = a["action"]
        path = await self.local(a["path"])
        if action == "info":
            return [text_part(clip(await worker.call("dxf_info", path)))]
        if action == "text":
            return [text_part(clip(await worker.call("dxf_text", path, a.get("layout"), a.get("query"))))]
        if action == "render":
            self._need_vision()
            region = docs.region_of(a.get("region"))
            return self._picture(await worker.call("dxf_render", path, a.get("layout"), region))
        raise ValueError("action is info, text or render")

    async def _t_app_find(self, a: dict[str, Any]) -> list[dict[str, Any]]:
        query = str(a["query"]).lower()
        if exact := [n for n in self.apps if n.lower() == query or n.lower().endswith("." + query)]:
            hits = exact
        else:
            words = re.findall(r"[a-z0-9]+", query)
            score = {
                n: sum(3 * (w in n.lower()) + (w in t["description"].lower()) for w in words)
                for n, (_, t) in self.apps.items()
            }
            hits = [n for n in sorted(score, key=lambda n: -score[n]) if score[n]][:8]
        rows = [
            f"{n}\n  {self.apps[n][1]['description'][:1500]}\n  parameters: "
            + json.dumps(self.apps[n][1]["inputSchema"], ensure_ascii=False)[:5000]
            for n in hits
        ]
        return [text_part(clip("\n\n".join(rows) or "no tool matches"))]

    async def _t_app_call(self, a: dict[str, Any], read_only: bool) -> list[dict[str, Any]]:
        name = str(a["tool"])
        if name not in self.apps:
            close = [n for n in self.apps if n.endswith("." + name)]
            if len(close) != 1:
                raise ValueError(f"no application tool {name!r}; use app_find")
            name = close[0]
        client, info = self.apps[name]
        hints = info.get("annotations") if isinstance(info.get("annotations"), dict) else {}
        if read_only and not hints.get("readOnlyHint") and MUTATING.search(info["name"]):
            raise ValueError("a reviewer may not change anything; this tool looks like it writes")
        result = await client.call_tool(info["name"], a.get("arguments") or {})
        parts: list[dict[str, Any]] = []
        for item in result.get("content") or []:
            if item.get("type") == "text":
                parts.append(text_part(clip(str(item.get("text", "")))))
            elif item.get("type") == "image" and self.cfg.vision and item.get("data"):
                parts.append(image_part(*self._resized(item["data"])))
            else:
                parts.append(text_part(clip(json.dumps(item, ensure_ascii=False), 8000)))
        if not parts:
            parts = [text_part(clip(json.dumps(result.get("structuredContent"), ensure_ascii=False)))]
        if result.get("isError"):
            raise ValueError("\n".join(p.get("text", "") for p in parts)[:4000])
        return parts

    @staticmethod
    def _resized(data_b64: str) -> tuple[str, str]:
        import io

        from PIL import Image

        return docs.encode(Image.open(io.BytesIO(base64.b64decode(data_b64))))
