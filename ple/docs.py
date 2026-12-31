"""Reads drawings and office files for the model, on the harness side.

The task container may lack poppler, LibreOffice or CAD libraries, so the bytes
are copied here and rendered or extracted with libraries the bundle carries.
Every function is synchronous and works on a local copy; `tools.py` runs them
in a thread. Regions are fractions of the page (0..1) from the top-left corner,
the same convention for PDF, images and DXF, so a hit from `pdf_search` can be
passed straight back as a crop.
"""

from __future__ import annotations

import base64
import csv
import email
import email.policy
import io
import pathlib
import threading
from typing import Any

# A request with many images refuses any image over 2000 px on a side.
MAX_EDGE = 1992
MAX_IMAGE_BYTES = 3_500_000
Region = tuple[float, float, float, float]
FULL: Region = (0.0, 0.0, 1.0, 1.0)

_PDFIUM = threading.Lock()  # pdfium is not thread-safe
_PLOT = threading.Lock()  # nor is matplotlib's state


class DocError(Exception):
    """A problem to report to the model as the tool's result."""


def region_of(value: Any) -> Region:
    """Validates a `[x0, y0, x1, y1]` crop given as page fractions."""
    if value in (None, [], ""):
        return FULL
    try:
        x0, y0, x1, y1 = (float(v) for v in value)
    except (TypeError, ValueError):
        raise DocError("region must be [x0, y0, x1, y1]") from None
    if max(x0, y0, x1, y1) > 1.0001:
        raise DocError("region values are fractions of the page between 0 and 1, from the top-left corner")
    x0, x1 = sorted((max(0.0, x0), min(1.0, x1)))
    y0, y1 = sorted((max(0.0, y0), min(1.0, y1)))
    if x1 - x0 < 0.002 or y1 - y0 < 0.002:
        raise DocError("region is empty or too small")
    return x0, y0, x1, y1


def encode(image: Any) -> tuple[str, str]:
    """Shrinks a PIL image to the API's limits; returns (base64, media type)."""
    from PIL import Image

    if image.mode not in ("RGB", "L"):
        if image.mode in ("RGBA", "LA", "P"):
            rgba = image.convert("RGBA")
            image = Image.new("RGB", rgba.size, "white")
            image.paste(rgba, mask=rgba.split()[-1])
        else:
            image = image.convert("RGB")
    if max(image.size) > MAX_EDGE:
        k = MAX_EDGE / max(image.size)
        image = image.resize((max(1, round(image.width * k)), max(1, round(image.height * k))), Image.LANCZOS)
    buf = io.BytesIO()
    image.save(buf, "PNG", optimize=False)
    if buf.tell() <= MAX_IMAGE_BYTES:
        return base64.b64encode(buf.getvalue()).decode(), "image/png"
    for quality in (88, 75, 60):
        buf = io.BytesIO()
        image.convert("RGB").save(buf, "JPEG", quality=quality)
        if buf.tell() <= MAX_IMAGE_BYTES:
            break
    return base64.b64encode(buf.getvalue()).decode(), "image/jpeg"


# -- PDF ----------------------------------------------------------------


def _open_pdf(path: pathlib.Path) -> Any:
    import pypdfium2 as pdfium

    try:
        return pdfium.PdfDocument(str(path))
    except pdfium.PdfiumError as exc:
        raise DocError(f"cannot open the PDF: {exc}") from None


def pages_of(spec: Any, count: int) -> list[int]:
    """Turns `3`, `"2-5"` or `"1,4,7-9"` into zero-based page indexes."""
    if spec in (None, ""):
        return list(range(count))
    out: list[int] = []
    try:
        for chunk in str(spec).split(","):
            a, _, b = chunk.strip().partition("-")
            out += range(int(a) - 1, int(b or a))
    except ValueError:
        raise DocError("pages must look like 3, 2-5 or 1,4,7-9") from None
    bad = [p + 1 for p in out if not 0 <= p < count]
    if bad or not out:
        raise DocError(f"page out of range: the file has {count} page(s)")
    return out


def pdf_info(path: pathlib.Path) -> str:
    with _PDFIUM:
        doc = _open_pdf(path)
        try:
            lines = [f"{len(doc)} page(s)"]
            for i in range(min(len(doc), 200)):
                page = doc[i]
                w, h = page.get_size()
                text = page.get_textpage().get_text_range()
                first = " | ".join(t.strip() for t in text.splitlines() if t.strip())[:110]
                note = "" if len(text.strip()) > 20 else "  [no text layer: render it]"
                lines.append(f"p{i + 1}: {w / 72:.1f}x{h / 72:.1f} in, {len(text)} chars{note}  {first}")
            return "\n".join(lines)
        finally:
            doc.close()


def pdf_text(path: pathlib.Path, pages: Any) -> str:
    with _PDFIUM:
        doc = _open_pdf(path)
        try:
            out = []
            for i in pages_of(pages, len(doc)):
                text = doc[i].get_textpage().get_text_range().replace("\r\n", "\n").strip()
                out.append(f"=== page {i + 1} ===\n{text or '[no text layer: render this page]'}")
            return "\n\n".join(out)
        finally:
            doc.close()


def _to_view(page: Any, box: tuple[float, float, float, float]) -> Region:
    """Maps a PDF-space box to top-left fractions of the page as displayed."""
    left, bottom, right, top = page.get_cropbox()
    w, h = max(right - left, 1e-6), max(top - bottom, 1e-6)
    pts = []
    for x, y in ((box[0], box[1]), (box[2], box[3])):
        u, v = (x - left) / w, (top - y) / h  # unrotated, from the top-left
        turn = page.get_rotation() % 360
        pts.append({0: (u, v), 90: (1 - v, u), 180: (1 - u, 1 - v), 270: (v, 1 - u)}[turn])
    (a, b), (c, d) = pts
    return min(a, c), min(b, d), max(a, c), max(b, d)


def pdf_search(path: pathlib.Path, query: str, pages: Any, limit: int = 60) -> str:
    """Finds text and returns where it is, ready to use as a render region."""
    if not str(query or "").strip():
        raise DocError("query is required")
    with _PDFIUM:
        doc = _open_pdf(path)
        try:
            out: list[str] = []
            for i in pages_of(pages, len(doc)):
                page = doc[i]
                tp = page.get_textpage()
                finder = tp.search(query)
                while (hit := finder.get_next()) is not None:
                    start, n = hit
                    boxes = [tp.get_charbox(k) for k in range(start, start + n)]
                    box = (
                        min(b[0] for b in boxes), min(b[1] for b in boxes),
                        max(b[2] for b in boxes), max(b[3] for b in boxes),
                    )
                    at = _to_view(page, box)
                    around = tp.get_text_range(max(0, start - 60), min(n + 120, 400)).replace("\r\n", " / ")
                    out.append(f"p{i + 1} at [{', '.join(f'{v:.3f}' for v in at)}]: ...{around}...")
                    if len(out) >= limit:
                        return "\n".join(out) + f"\n[stopped at {limit} hits; narrow the query or the pages]"
            return "\n".join(out) or "no match (the page may be scanned, or its text split: try a shorter query)"
        finally:
            doc.close()


def pdf_render(path: pathlib.Path, page_no: int, region: Region) -> tuple[str, str, str]:
    """Renders one page (or a crop of it) as large as the API accepts."""
    with _PDFIUM:
        doc = _open_pdf(path)
        try:
            i = pages_of(page_no, len(doc))[0]
            page = doc[i]
            w, h = page.get_size()
            x0, y0, x1, y1 = region
            edge = max((x1 - x0) * w, (y1 - y0) * h)
            scale = min(MAX_EDGE / edge, 12.0)
            crop = (x0 * w, (1 - y1) * h, (1 - x1) * w, y0 * h)  # cut from left, bottom, right, top
            image = page.render(scale=scale, crop=crop).to_pil()
        finally:
            doc.close()
    data, media = encode(image)
    return data, media, f"page {i + 1} of {path.name}, region {[round(v, 3) for v in region]}, {scale * 72:.0f} dpi"


# -- images -------------------------------------------------------------


def image_view(path: pathlib.Path, region: Region) -> tuple[str, str, str]:
    from PIL import Image, ImageOps

    Image.MAX_IMAGE_PIXELS = 400_000_000
    try:
        with Image.open(path) as raw:
            image = ImageOps.exif_transpose(raw)
            w, h = image.size
            x0, y0, x1, y1 = region
            image = image.crop((round(x0 * w), round(y0 * h), max(1, round(x1 * w)), max(1, round(y1 * h))))
            image.load()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise DocError(f"cannot read the image: {exc}") from None
    if max(image.size) < 700:  # small symbols are easier to read enlarged
        k = min(4.0, 1000 / max(image.size))
        image = image.resize((round(image.width * k), round(image.height * k)), Image.LANCZOS)
    data, media = encode(image)
    return data, media, f"{path.name}: {w}x{h} px, region {[round(v, 3) for v in region]}"


# -- DXF ----------------------------------------------------------------


def _load_fonts() -> None:
    """Gives ezdxf the fonts matplotlib ships: the serve container has none."""
    import matplotlib
    from ezdxf.fonts import fonts

    if not fonts.font_manager.has_font("DejaVuSans.ttf"):
        fonts.font_manager.build([str(pathlib.Path(matplotlib.get_data_path()) / "fonts" / "ttf")], support_dirs=False)


def _open_dxf(path: pathlib.Path) -> Any:
    import ezdxf
    from ezdxf import recover

    _load_fonts()
    try:
        return ezdxf.readfile(str(path))
    except (ezdxf.DXFError, UnicodeDecodeError):
        try:
            return recover.readfile(str(path))[0]
        except (ezdxf.DXFError, OSError) as exc:
            raise DocError(f"cannot read the DXF: {exc}") from None
    except OSError as exc:
        raise DocError(f"cannot read the DXF: {exc}") from None


def _layout(doc: Any, name: str | None) -> Any:
    names = doc.layout_names_in_taborder()
    if not name:
        return doc.modelspace()
    if name not in names:
        raise DocError(f"no layout {name!r}; the file has {names}")
    return doc.layout(name)


def dxf_info(path: pathlib.Path) -> str:
    import collections

    from ezdxf import bbox

    doc = _open_dxf(path)
    out = [f"DXF {doc.dxfversion}, $INSUNITS={doc.header.get('$INSUNITS', 0)} (1=in 2=ft 4=mm 6=m)"]
    for name in doc.layout_names_in_taborder():
        space = doc.layout(name)
        kinds = collections.Counter(e.dxftype() for e in space)
        box = bbox.extents(space, fast=True)
        size = f"x {box.extmin.x:.3f}..{box.extmax.x:.3f}, y {box.extmin.y:.3f}..{box.extmax.y:.3f}" if box.has_data else "empty"
        out.append(f"layout {name!r}: {dict(kinds.most_common(12))}; extents {size}")
    layers = collections.Counter(e.dxf.layer for e in doc.modelspace())
    out.append("model-space entities by layer: " + ", ".join(f"{k}={v}" for k, v in layers.most_common(80)))
    inserts = collections.Counter(e.dxf.name for e in doc.modelspace().query("INSERT"))
    if inserts:
        out.append("block inserts: " + ", ".join(f"{k}={v}" for k, v in inserts.most_common(80)))
    return "\n".join(out)


def dxf_text(path: pathlib.Path, layout: str | None, query: str | None) -> str:
    doc = _open_dxf(path)
    want = (query or "").lower()
    rows = []
    for e in _layout(doc, layout):
        kind = e.dxftype()
        found: list[tuple[str, Any]] = []
        if kind == "TEXT":
            found = [(e.dxf.text, e.dxf.insert)]
        elif kind == "MTEXT":
            found = [(e.plain_text(), e.dxf.insert)]
        elif kind == "INSERT":
            found = [(f"{a.dxf.tag}={a.dxf.text}", a.dxf.insert) for a in e.attribs]
        elif kind == "DIMENSION":
            found = [(f"dim {e.dxf.get('text') or '<>'} measured {e.get_measurement()}", e.dxf.defpoint)]
        for text, at in found:
            if not want or want in text.lower():
                rows.append(f"({at.x:.3f}, {at.y:.3f}) [{e.dxf.layer}] {text.strip()}")
    return "\n".join(rows) or "no text found"


def dxf_render(path: pathlib.Path, layout: str | None, region: Region) -> tuple[str, str, str]:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from ezdxf import bbox
    from ezdxf.addons.drawing import Frontend, RenderContext, config
    from ezdxf.addons.drawing.matplotlib import MatplotlibBackend
    from PIL import Image

    doc = _open_dxf(path)
    space = _layout(doc, layout)
    box = bbox.extents(space, fast=True)
    if not box.has_data:
        raise DocError("the layout is empty")
    ex0, ey0, ex1, ey1 = box.extmin.x, box.extmin.y, box.extmax.x, box.extmax.y
    w, h = max(ex1 - ex0, 1e-6), max(ey1 - ey0, 1e-6)
    x0, y0, x1, y1 = region
    vx0, vx1, vy0, vy1 = ex0 + x0 * w, ex0 + x1 * w, ey1 - y1 * h, ey1 - y0 * h
    ratio = max(0.1, min(10.0, (vx1 - vx0) / (vy1 - vy0)))
    size = (10.0, 10.0 / ratio) if ratio >= 1 else (10.0 * ratio, 10.0)
    with _PLOT:
        fig = plt.figure(figsize=size)
        try:
            ax = fig.add_axes((0, 0, 1, 1))
            colours = config.Configuration(
                background_policy=config.BackgroundPolicy.WHITE, color_policy=config.ColorPolicy.BLACK
            )
            Frontend(RenderContext(doc), MatplotlibBackend(ax), config=colours).draw_layout(space, finalize=False)
            ax.set_xlim(vx0, vx1)
            ax.set_ylim(vy0, vy1)
            ax.set_axis_off()
            buf = io.BytesIO()
            fig.savefig(buf, dpi=MAX_EDGE / 10, facecolor="white")
        finally:
            plt.close(fig)
    buf.seek(0)
    data, media = encode(Image.open(buf))
    return data, media, f"{path.name}: drawing units x {vx0:.2f}..{vx1:.2f}, y {vy0:.2f}..{vy1:.2f}"


# -- office files -------------------------------------------------------


def docx_text(path: pathlib.Path) -> str:
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = docx.Document(str(path))
    out: list[str] = []

    def cells(row: Any) -> str:
        seen, texts = set(), []
        for c in row.cells:  # a merged cell is listed once per column it spans
            if id(c._tc) not in seen:
                seen.add(id(c._tc))
                texts.append(c.text.strip().replace("\n", " / "))
        return " | ".join(texts)

    for block in doc.iter_inner_content():
        if isinstance(block, Paragraph):
            if block.text.strip():
                style = block.style.name if block.style is not None else ""
                out.append(f"[{style}] {block.text}" if style.startswith(("Heading", "Title", "List")) else block.text)
        elif isinstance(block, Table):
            out.append("<table>\n" + "\n".join(cells(r) for r in block.rows) + "\n</table>")
    for n, s in enumerate(doc.sections, 1):
        for name, part in (("header", s.header), ("footer", s.footer)):
            text = " / ".join(p.text for p in part.paragraphs if p.text.strip())
            if text and not part.is_linked_to_previous:
                out.append(f"[section {n} {name}] {text}")
    xml = doc.part.element.xml
    if "<w:ins " in xml or "<w:del " in xml:
        out.append("[note: the document holds tracked changes; inspect word/document.xml]")
    if doc.inline_shapes:
        out.append(f"[note: {len(doc.inline_shapes)} embedded picture(s); unzip word/media to view them]")
    return "\n".join(out)


def xlsx_text(path: pathlib.Path, sheet: str | None, cells: str | None) -> str:
    """Lists cells with both their formula and the value stored beside it."""
    import openpyxl

    formulas = openpyxl.load_workbook(str(path))
    values = openpyxl.load_workbook(str(path), data_only=True)
    names = formulas.sheetnames
    if sheet and sheet not in names:
        raise DocError(f"no sheet {sheet!r}; the workbook has {names}")
    out = []
    for name in [sheet] if sheet else names:
        ws, vs = formulas[name], values[name]
        if not hasattr(ws, "iter_rows"):
            out.append(f"## {name} (chart sheet)")
            continue
        state = "" if ws.sheet_state == "visible" else f", {ws.sheet_state}"
        out.append(f"## {name} ({ws.dimensions}{state})")
        try:
            rows = ws[cells] if cells else ws.iter_rows()
        except ValueError:
            raise DocError("cells must be a range such as A1:H40") from None
        if not isinstance(rows, tuple) and cells:
            rows = ((rows,),)
        for row in rows:
            line = []
            for c in row if isinstance(row, tuple) else (row,):
                if c.value is None:
                    continue
                text = str(c.value)
                if isinstance(c.value, str) and c.value.startswith("="):
                    text += f" -> {vs[c.coordinate].value!r}"
                if c.comment:
                    text += f" {{comment: {c.comment.text}}}"
                line.append(f"{c.coordinate}: {text}")
            if line:
                out.append(" | ".join(line))
    return "\n".join(out)


def pptx_text(path: pathlib.Path) -> str:
    import pptx

    out = []
    for n, slide in enumerate(pptx.Presentation(str(path)).slides, 1):
        out.append(f"=== slide {n} ===")
        for shape in slide.shapes:
            if shape.has_text_frame and shape.text_frame.text.strip():
                out.append(shape.text_frame.text)
            if getattr(shape, "has_table", False) and shape.has_table:
                out += [" | ".join(c.text for c in r.cells) for r in shape.table.rows]
        if slide.has_notes_slide:
            out.append("[notes] " + slide.notes_slide.notes_text_frame.text)
    return "\n".join(out)


def eml_text(path: pathlib.Path) -> str:
    msg = email.message_from_bytes(path.read_bytes(), policy=email.policy.default)
    out = [f"{k}: {msg[k]}" for k in ("From", "To", "Cc", "Date", "Subject") if msg[k]]
    body = msg.get_body(preferencelist=("plain", "html"))
    out += ["", body.get_content() if body else "(no body)"]
    names = [a.get_filename() for a in msg.iter_attachments()]
    if names:
        out.append(f"[attachments: {names}]")
    return "\n".join(out)


def document_text(path: pathlib.Path, sheet: str | None = None, cells: str | None = None) -> str:
    """Extracts a document's text by its extension."""
    ext = path.suffix.lower()
    try:
        if ext == ".docx":
            return docx_text(path)
        if ext in (".xlsx", ".xlsm"):
            return xlsx_text(path, sheet, cells)
        if ext == ".pptx":
            return pptx_text(path)
        if ext == ".eml":
            return eml_text(path)
        if ext == ".pdf":
            return pdf_text(path, None)
        if ext in (".csv", ".tsv"):
            text = path.read_text("utf-8", "replace")
            rows = sum(1 for _ in csv.reader(io.StringIO(text)))
            return f"[{rows} rows]\n{text}"
        return path.read_text("utf-8", "replace")
    except DocError:
        raise
    except Exception as exc:  # a corrupt file is an answer for the model, not a crash
        raise DocError(f"cannot read {path.name}: {type(exc).__name__}: {exc}") from None
