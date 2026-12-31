import io

import openpyxl

from ple import gate


def run(name, data):
    rep = gate.Report()
    gate.check_bytes(name, data, rep)
    return rep


def book(**cells):
    b = openpyxl.Workbook()
    for k, v in cells.items():
        b.active[k] = v
    out = io.BytesIO()
    b.save(out)
    return out.getvalue()


def test_broken_files_block():
    for name, data in {
        "a.json": b"{", "a.py": b"def f(:", "a.docx": b"x", "a.pdf": b"%PDF-", "a.zip": b"PK", "m.ifc": b"ISO-10303-21;\nDATA;",
        "a.xml": b"<a>", "a.csv": b"\xff\xfe\x00",
    }.items():
        assert run(name, data).blockers, name


def test_good_files_pass():
    for name, data in {
        "a.json": b"{}", "a.py": b"x = 1\n", "m.ifc": b"ISO-10303-21;\nDATA;\nEND-ISO-10303-21;\n", "a.xml": b"<a/>",
        "a.md": "31 mm ≤ 40 mm".encode(), "a.xlsx": book(A1=1), "a.dwg": b"anything",
    }.items():
        rep = run(name, data)
        assert not rep.blockers and not rep.warnings, (name, rep)


def test_workbook_errors_and_uncached_formulas():
    assert "Sheet!B2=#REF!" in run("a.xlsx", book(B2="#REF!")).blockers[0]
    assert "no stored value" in run("a.xlsx", book(A1=1, A2="=A1*2")).warnings[0]


def test_placeholder_warns():
    assert run("a.md", b"Load: TODO kN").warnings


def test_paths_named():
    text = "Write `/app/out/memo.docx` and output/calc.xlsx, not e.g. v1.2 or https://x.org/a/b.html. See /app/out/memo.docx."
    assert gate.paths_named(text) == ["/app/out/memo.docx", "output/calc.xlsx"]
