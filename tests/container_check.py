"""Run inside the kit's serve image: do the drawing tools work there?

That image has no fonts, no display and a read-only root, unlike a laptop.
"""

import asyncio
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import ezdxf  # noqa: E402
import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from ple import worker  # noqa: E402


async def main() -> None:
    folder = pathlib.Path(tempfile.mkdtemp())
    drawing = ezdxf.new(setup=True)
    space = drawing.modelspace()
    space.add_line((0, 0), (100, 0))
    drawing.saveas(folder / "bare.dxf")
    space.add_text("DOOR D-12", height=8, dxfattribs={"insert": (10, 5)})
    drawing.saveas(folder / "text.dxf")
    bare = (await worker.call("dxf_render", folder / "bare.dxf", None, [0, 0, 1, 1]))[0]
    text = (await worker.call("dxf_render", folder / "text.dxf", None, [0, 0, 1, 1]))[0]
    assert len(text) > len(bare) + 1000, "text is not drawn: no fonts?"
    matplotlib.rcParams["pdf.fonttype"] = 42
    fig = plt.figure(figsize=(36, 24))
    fig.text(0.5, 0.5, "FOOTING-F7")
    fig.savefig(folder / "a.pdf")
    assert "p1 at [" in await worker.call("pdf_search", folder / "a.pdf", "FOOTING-F7", None)
    data, media, caption = await worker.call("pdf_render", folder / "a.pdf", 1, [0.4, 0.4, 0.6, 0.6])
    print("ok:", caption, media, len(data))


asyncio.run(main())
