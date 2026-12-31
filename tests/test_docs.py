"""Rendering, search regions and extraction on files made here."""

import base64
import io

import pytest
from PIL import Image

from ple import docs


@pytest.fixture(scope="module")
def sheet(tmp_path_factory):
    """A 36x24 in drawing sheet with one small callout, and rotated copies."""
    import matplotlib
    import pypdfium2 as pdfium

    matplotlib.use("Agg")
    matplotlib.rcParams["pdf.fonttype"] = 42
    import matplotlib.pyplot as plt

    folder = tmp_path_factory.mktemp("pdf")
    fig = plt.figure(figsize=(36, 24))
    fig.text(0.80, 0.25, "FOOTING-F7", fontsize=9)  # right, and 3/4 of the way down
    fig.text(0.05, 0.95, "S-101 FOUNDATION PLAN", fontsize=30)
    fig.savefig(folder / "r0.pdf")
    plt.close(fig)
    for turn in (90, 180, 270):
        pdf = pdfium.PdfDocument(str(folder / "r0.pdf"))
        pdf[0].set_rotation(turn)
        pdf.save(str(folder / f"r{turn}.pdf"))
        pdf.close()
    return folder


def ink(data: str) -> float:
    image = Image.open(io.BytesIO(base64.b64decode(data))).convert("L")
    assert max(image.size) <= 2000
    dark = sum(image.histogram()[:128])
    return dark / (image.width * image.height)


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_search_region_renders_the_callout(sheet, turn):
    path = sheet / f"r{turn}.pdf"
    hit = docs.pdf_search(path, "FOOTING-F7", None)
    region = [float(v) for v in hit.split("[")[1].split("]")[0].split(",")]
    if turn == 0:
        assert 0.79 < region[0] < 0.82 and 0.73 < region[1] < 0.77
    tight = docs.region_of(region)
    data, _, caption = docs.pdf_render(path, 1, tight)
    assert ink(data) > 0.10, "the crop holds the letters"
    assert "dpi" in caption
    x0, y0, x1, y1 = tight
    away = docs.region_of([max(0, x0 - 0.2), max(0, y0 - 0.2), max(0.05, x0 - 0.1), max(0.05, y0 - 0.1)])
    assert ink(docs.pdf_render(path, 1, away)[0]) < 0.01, "a crop elsewhere is blank"


def test_pdf_text_and_info(sheet):
    assert "S-101 FOUNDATION PLAN" in docs.pdf_text(sheet / "r0.pdf", "1")
    assert "36.0x24.0 in" in docs.pdf_info(sheet / "r0.pdf")
    with pytest.raises(docs.DocError, match="out of range"):
        docs.pdf_text(sheet / "r0.pdf", "4")


def test_region_validation():
    assert docs.region_of(None) == docs.FULL
    assert docs.region_of([0.5, 0.6, 0.1, 0.2]) == (0.1, 0.2, 0.5, 0.6)
    for bad in ([0, 0, 200, 300], [0.1, 0.1, 0.1, 0.1], [1, 2], "abcd"):
        with pytest.raises(docs.DocError):
            docs.region_of(bad)


def test_dxf(tmp_path):
    import ezdxf

    doc = ezdxf.new(setup=True)
    doc.header["$INSUNITS"] = 2
    m = doc.modelspace()
    m.add_lwpolyline([(0, 0), (100, 0), (100, 50), (0, 50)], close=True, dxfattribs={"layer": "WALL"})
    m.add_text("DOOR D-12", height=3, dxfattribs={"insert": (75, 5), "layer": "ANNO"})
    doc.saveas(tmp_path / "p.dxf")
    assert "WALL=1" in docs.dxf_info(tmp_path / "p.dxf")
    assert "(75.000, 5.000) [ANNO] DOOR D-12" in docs.dxf_text(tmp_path / "p.dxf", None, "d-12")
    data, _, caption = docs.dxf_render(tmp_path / "p.dxf", None, docs.region_of([0.75, 0.7, 1, 1]))
    assert ink(data) > 0.02, "the label is drawn, not only the lines"
    assert "x 75.00..100.00, y 0.00..15.00" in caption


def test_office_text(tmp_path):
    import docx
    import openpyxl

    d = docx.Document()
    d.add_heading("Findings", 1)
    d.add_paragraph("Settlement is 31 mm.")
    t = d.add_table(rows=1, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "pad", "A"
    d.save(tmp_path / "m.docx")
    text = docs.document_text(tmp_path / "m.docx")
    assert "[Heading 1] Findings" in text and "pad | A" in text

    b = openpyxl.Workbook()
    b.active["A1"], b.active["A2"] = 2, "=A1*3"
    b.save(tmp_path / "c.xlsx")
    assert "A2: =A1*3 -> None" in docs.document_text(tmp_path / "c.xlsx")
    assert "A1: 2" in docs.document_text(tmp_path / "c.xlsx", "Sheet", "A1")
    (tmp_path / "bad.docx").write_bytes(b"nope")
    with pytest.raises(docs.DocError):
        docs.document_text(tmp_path / "bad.docx")


async def test_worker_isolates_crashes(sheet, monkeypatch):
    from ple import worker

    assert "FOOTING-F7" in await worker.call("pdf_text", sheet / "r0.pdf", "1")
    with pytest.raises(docs.DocError, match="out of range"):
        await worker.call("pdf_text", sheet / "r0.pdf", "9")
    with pytest.raises(docs.DocError, match="crashed"):
        await worker.call("no_such_function", sheet / "r0.pdf")
    monkeypatch.setattr(worker, "TIMEOUT_SEC", 0.01)
    with pytest.raises(docs.DocError, match="took over"):
        await worker.call("pdf_info", sheet / "r0.pdf")
