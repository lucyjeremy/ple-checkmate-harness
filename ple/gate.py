"""Deterministic checks on the declared deliverables, before any model reviews them.

A quarter of the benchmark's zero scores have no gradable deliverable at all, so
"does the file exist, open and hold what its extension promises" is settled by
code. `blockers` send the agent back to work; `warnings` are shown once.
"""

from __future__ import annotations

import ast
import dataclasses
import io
import json
import pathlib
import re
import xml.etree.ElementTree as ET
import zipfile
from typing import Any

from ple import docs, worker

MAX_CHECK_BYTES = 60_000_000
PLACEHOLDER = re.compile(r"\b(TODO|TBD|FIXME|XXX|lorem ipsum)\b|\[(insert|placeholder)[^\]]*\]", re.I)
ERROR_CELLS = ("#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!", "#NULL!")
# A path with a file extension, as an instruction would write it.
PATH_RE = re.compile(r"(?<![\w/.:-])((?:/|\./)?(?:[\w.-]+/)+[\w.-]+\.[A-Za-z][A-Za-z0-9]{1,5})(?![\w/])")


@dataclasses.dataclass
class Report:
    blockers: list[str] = dataclasses.field(default_factory=list)
    warnings: list[str] = dataclasses.field(default_factory=list)
    files: list[str] = dataclasses.field(default_factory=list)

    def text(self) -> str:
        out = [f"BLOCKER: {b}" for b in self.blockers] + [f"warning: {w}" for w in self.warnings]
        return "\n".join(out)


def paths_named(instruction: str) -> list[str]:
    """File paths the instruction mentions, in order, without repeats."""
    return list(dict.fromkeys(m.group(1) for m in PATH_RE.finditer(instruction)))


def _xlsx(data: bytes, name: str, rep: Report) -> None:
    import openpyxl

    formulas = openpyxl.load_workbook(io.BytesIO(data))
    values = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    total = uncached = 0
    bad: list[str] = []
    for ws in formulas.worksheets:
        vs = values[ws.title]
        for row in ws.iter_rows():
            for c in row:
                if c.value is None:
                    continue
                shown = c.value
                if c.data_type == "f":
                    total += 1
                    shown = vs[c.coordinate].value
                    uncached += shown is None
                if isinstance(shown, str) and shown in ERROR_CELLS:
                    bad.append(f"{ws.title}!{c.coordinate}={shown}")
    if bad:
        rep.blockers.append(f"{name}: error values in cells {', '.join(bad[:12])}")
    if total and uncached > total * 0.5:
        rep.warnings.append(
            f"{name}: {uncached} of {total} formulas have no stored value, so a reader that does not recalculate"
            " sees empty cells. Recalculate with LibreOffice if the container has it"
            " (soffice --headless --convert-to xlsx), or confirm every key result is also readable as a value."
        )


def check_bytes(name: str, data: bytes, rep: Report) -> None:
    """Checks that `data` really is a file of the kind its name says."""
    ext = pathlib.PurePosixPath(name).suffix.lower()
    text = ""
    try:
        if ext == ".docx":
            import docx

            doc = docx.Document(io.BytesIO(data))
            text = "\n".join(p.text for p in doc.paragraphs)
            if not text.strip() and not doc.tables:
                rep.blockers.append(f"{name}: the document has no text")
        elif ext in (".xlsx", ".xlsm"):
            _xlsx(data, name, rep)
        elif ext == ".pptx":
            import pptx

            if not len(pptx.Presentation(io.BytesIO(data)).slides):
                rep.blockers.append(f"{name}: the deck has no slides")
        elif ext == ".pdf":
            import pypdfium2 as pdfium

            pdf = pdfium.PdfDocument(data)
            pages = len(pdf)
            pdf.close()
            if not pages:
                rep.blockers.append(f"{name}: the PDF has no pages")
        elif ext == ".json":
            json.loads(data.decode("utf-8-sig"))
        elif ext == ".py":
            ast.parse(data.decode("utf-8-sig"))
        elif ext == ".xml":
            if b"<!ENTITY" not in data:  # never expand entities
                ET.fromstring(data)
        elif ext == ".zip":
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                broken = z.testzip()
                if broken or not z.namelist():
                    rep.blockers.append(f"{name}: the archive is {'corrupt at ' + broken if broken else 'empty'}")
        elif ext == ".ifc":
            head, tail = data[:200].decode("latin-1"), data[-200:].decode("latin-1")
            if "ISO-10303-21" not in head or "END-ISO-10303-21" not in tail:
                rep.blockers.append(f"{name}: not a complete IFC (STEP) file")
        elif ext in (".md", ".txt", ".csv", ".html", ".yaml", ".yml"):
            text = data.decode("utf-8")
    except Exception as exc:  # any failure to open is the finding itself
        rep.blockers.append(f"{name}: does not open as {ext}: {type(exc).__name__}: {str(exc)[:200]}")
        return
    if hit := PLACEHOLDER.search(text):
        rep.warnings.append(f"{name}: contains the placeholder {hit.group(0)!r}")


def check_file(path: pathlib.Path, name: str) -> list[list[str]]:
    """Runs `check_bytes` on a local copy (in a worker process)."""
    rep = Report()
    check_bytes(name, path.read_bytes(), rep)
    return [rep.blockers, rep.warnings]


async def check(session: Any, box: Any, paths: list[str], instruction: str) -> Report:
    """Checks the declared deliverables inside the task container."""
    rep = Report()
    if not paths:
        rep.blockers.append("no deliverable paths were declared")
        return rep
    for path in paths:
        kind, files = await box.list_path(path)
        if kind == "missing":
            rep.blockers.append(f"{path}: does not exist")
        elif kind == "link":
            rep.blockers.append(f"{path}: is a symbolic link; graders read regular files only")
        elif kind == "dir" and not files:
            rep.blockers.append(f"{path}: the directory is empty")
        if kind in ("file", "dir") and files and not any(new for _, _, new in files):
            rep.warnings.append(f"{path}: unchanged since the task started")
        for file, size, new in files:
            if not new:  # an input that sits beside the deliverables
                continue
            rep.files.append(file)
            if size == 0:
                rep.blockers.append(f"{file}: is empty")
            elif size <= MAX_CHECK_BYTES and len(rep.files) <= 60:
                try:
                    blockers, warnings = await worker.call("check_file", await box.local(file), file)
                except docs.DocError as exc:  # the checker failed, which says little about the file
                    blockers, warnings = [], [f"{file}: could not be checked: {exc}"]
                rep.blockers += blockers
                rep.warnings += warnings
    named = paths_named(instruction)
    absent = [p for p in named if (await box.list_path(p))[0] == "missing"]
    if absent:
        rep.warnings.append(
            "the task statement names these paths, which do not exist: " + ", ".join(absent[:15])
            + ". If any of them is an output you owe, write it; if it is only an example, go on."
        )
    return rep
