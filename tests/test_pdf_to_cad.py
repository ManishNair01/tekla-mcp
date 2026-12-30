"""Tests for converting a PDF drawing to DXF and DWG, on small PDFs made here."""

import asyncio
import math
import os
from unittest.mock import Mock

import pytest

import cad_reader
import pdf_to_cad
import tools

MM = 72 / 25.4      # points in a millimetre
FONT = ("/Font<</F1<</Type/Font/Subtype/Type1/BaseFont/Helvetica"
        "/Encoding/WinAnsiEncoding>>>>")
CIRCLE = ("100 50 m 100 77.614 77.614 100 50 100 c 22.386 100 0 77.614 0 50 c "
          "0 22.386 22.386 0 50 0 c 77.614 0 100 22.386 100 50 c S")


def pdf(path, *pages, extra="", resources="", objects=()):
    """Write a PDF whose pages have this content, 200 x 100 mm in size."""
    bodies = ["<</Type/Catalog/Pages 2 0 R>>", None]
    kids = []
    first = 3 + len(objects)
    bodies += objects
    for number, content in enumerate(pages):
        page = first + 2 * number
        kids.append(f"{page} 0 R")
        bodies.append(f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 {200 * MM} {100 * MM}]{extra}"
                      f"/Contents {page + 1} 0 R/Resources<<{FONT}{resources}>>>>")
        bodies.append(f"<</Length {len(content)}>>stream\n{content}\nendstream")
    bodies[1] = f"<</Type/Pages/Kids[{' '.join(kids)}]/Count {len(kids)}>>"
    data, starts = b"%PDF-1.5\n", []
    for number, body in enumerate(bodies, 1):
        starts.append(len(data))
        data += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    table = len(data)
    data += f"xref\n0 {len(bodies) + 1}\n0000000000 65535 f \n".encode()
    data += b"".join(b"%010d 00000 n \n" % start for start in starts)
    data += f"trailer<</Size {len(bodies) + 1}/Root 1 0 R>>\nstartxref\n{table}\n%%EOF".encode()
    path.write_bytes(data)
    return str(path)


def stream(content, entries=""):
    return f"<<{entries}/Length {len(content)}>>stream\n{content}\nendstream"


def entities(path, **options):
    return pdf_to_cad.read(path, **options)["pages"][0]["entities"]


def near(*values):
    return pytest.approx(values, abs=0.01)


def test_a_line_keeps_its_place_colour_and_width(tmp_path):
    source = pdf(tmp_path / "a.pdf",
                 f"1 0 0 RG {0.5 * MM} w {10 * MM} {20 * MM} m {60 * MM} {20 * MM} l S")
    [line] = entities(source)
    assert line["type"] == "line"
    assert line["start"] == near(10, 20) and line["end"] == near(60, 20)
    assert line["colour"] == (255, 0, 0) and line["width"] == 0.5


def test_scale_gives_real_sizes(tmp_path):
    source = pdf(tmp_path / "a.pdf", f"{10 * MM} 0 m {60 * MM} 0 l S")
    [line] = entities(source, scale=50)
    assert math.dist(line["start"], line["end"]) == pytest.approx(2500, abs=0.1)
    assert line["width"] == pytest.approx(0.35, abs=0.01)    # still a pen width on paper


@pytest.mark.parametrize("turn, start", [(90, (20, 190)), (180, (190, 80)), (270, (80, 10))])
def test_a_turned_page_is_converted_as_it_is_shown(tmp_path, turn, start):
    source = pdf(tmp_path / "a.pdf", f"{10 * MM} {20 * MM} m {60 * MM} {20 * MM} l S",
                 extra=f"/Rotate {turn}")
    page = pdf_to_cad.read(source)["pages"][0]
    assert page["entities"][0]["start"] == near(*start)
    assert page["size"] == (near(200, 100) if turn == 180 else near(100, 200))


def test_curves_become_circles_and_arcs(tmp_path):
    quarter = "100 50 m 100 77.614 77.614 100 50 100 c S"
    circle, arc = entities(pdf(tmp_path / "a.pdf", f"{CIRCLE} {quarter}"))
    assert circle["type"] == "circle"
    assert circle["center"] == near(50 / MM, 50 / MM)
    assert circle["radius"] == pytest.approx(50 / MM, abs=0.01)
    assert arc["type"] == "arc"
    assert (arc["start_angle"], arc["end_angle"]) == near(0, math.pi / 2)


def test_a_clockwise_arc_is_turned_round(tmp_path):
    [arc] = entities(pdf(tmp_path / "a.pdf", "50 100 m 77.614 100 100 77.614 100 50 c S"))
    assert (arc["start_angle"], arc["end_angle"]) == near(0, math.pi / 2)


def test_a_many_sided_polygon_is_a_circle_but_a_hexagon_is_not(tmp_path):
    def polygon(sides):
        points = [f"{100 + 50 * math.cos(2 * math.pi * i / sides):.4f} "
                  f"{100 + 50 * math.sin(2 * math.pi * i / sides):.4f}" for i in range(sides)]
        return f"{points[0]} m {' '.join(p + ' l' for p in points[1:])} h S"
    found = entities(pdf(tmp_path / "a.pdf", f"{polygon(24)} {polygon(6)}"))
    assert [entity["type"] for entity in found] == ["circle", "polyline"]
    assert found[1]["closed"] and len(found[1]["points"]) == 6


def test_a_rounded_corner_stays_one_polyline(tmp_path):
    [run] = entities(pdf(tmp_path / "a.pdf",
                         "0 50 m 50 50 l 77.614 50 100 27.614 100 0 c S"))
    assert run["type"] == "polyline" and len(run["points"]) == 3
    assert run["bulges"] == near(0, -math.tan(math.pi / 8), 0)


def test_dashes_are_kept_and_an_odd_pattern_is_doubled(tmp_path):
    first, second, full = entities(pdf(
        tmp_path / "a.pdf",
        f"[{4 * MM} {2 * MM}] 0 d 0 0 m 99 0 l S [{3 * MM}] 0 d 0 9 m 99 9 l S "
        "[] 0 d 0 5 m 99 5 l S"))
    assert first["dashes"] == near(4, 2)
    assert second["dashes"] == near(3, 3)
    assert full["dashes"] == ()


def test_fills(tmp_path):
    source = pdf(tmp_path / "a.pdf",
                 "10 10 m 20 10 l 15 20 l f "            # an arrow head
                 "50 50 100 0.5 re f "                   # a line drawn as a thin box
                 "1 1 1 rg 0 0 300 200 re f")            # white, which only hides
    page = pdf_to_cad.read(source)["pages"][0]
    assert [entity["type"] for entity in page["entities"]] == ["fill", "line"]
    line = page["entities"][1]
    assert math.dist(line["start"], line["end"]) == pytest.approx(100 / MM, abs=0.01)
    assert page["skipped"] == {"white shape(s)": 1}


def test_only_what_shows_through_a_clip_is_kept(tmp_path):
    [line] = entities(pdf(tmp_path / "a.pdf",
                          f"{50 * MM} 0 {50 * MM} {50 * MM} re W n "
                          f"0 {20 * MM} m {200 * MM} {20 * MM} l S "
                          f"0 {80 * MM} m {200 * MM} {80 * MM} l S"))
    assert line["start"] == near(50, 20) and line["end"] == near(100, 20)


def test_a_form_inside_a_form_is_put_in_place(tmp_path):
    inner = stream("0 0 m 10 0 l S",
                   "/Type/XObject/Subtype/Form/BBox[0 0 500 500]/Matrix[2 0 0 2 0 0]")
    outer = stream("q 1 0 0 1 100 0 cm /In Do Q",
                   "/Type/XObject/Subtype/Form/BBox[0 0 500 500]"
                   "/Resources<</XObject<</In 3 0 R>>>>")
    [line] = entities(pdf(tmp_path / "a.pdf", "q 1 0 0 1 0 50 cm /Out Do Q",
                          resources="/XObject<</Out 4 0 R>>", objects=(inner, outer)))
    assert line["start"] == near(100 / MM, 50 / MM)
    assert line["end"] == near(120 / MM, 50 / MM)


def test_the_pdfs_own_layers_are_used(tmp_path):
    source = pdf(tmp_path / "a.pdf", "/OC /MC0 BDC 0 0 m 99 0 l S EMC 0 9 m 99 9 l S",
                 resources="/Properties<</MC0 3 0 R>>",
                 objects=("<</Type/OCG/Name(S-BEAM)>>",))
    first, second = entities(source)
    assert pdf_to_cad._layer_name(first) == "S-BEAM"
    assert pdf_to_cad._layer_name(second) == "PDF_LINE_000000_0.35"


def test_a_pdf_layer_called_0_and_the_layer_of_every_entity(tmp_path):
    source = pdf(tmp_path / "a.pdf", "/OC /MC0 BDC 0 0 m 99 0 l S EMC",
                 resources="/Properties<</MC0 3 0 R>>", objects=("<</Type/OCG/Name(0)>>",))
    pdf_to_cad.convert({"path": source})
    lines = [line.strip() for line in (tmp_path / "a.dxf").read_text("utf-8").splitlines()]
    pairs = list(zip(lines[::2], lines[1::2]))
    entities = pairs[pairs.index(("2", "ENTITIES")):]
    entities = entities[:entities.index(("0", "ENDSEC"))]
    kinds = [value for code, value in entities if code == "0"]
    assert sorted(kinds) == ["LINE", "VIEWPORT"]
    assert sorted(v for code, v in entities if code == "8") == ["PDF_0", "PDF_VIEWPORT"]


def test_text_position_size_and_angle(tmp_path):
    [text] = entities(pdf(tmp_path / "a.pdf",
                          f"BT /F1 20 Tf 0 1 -1 0 {30 * MM} {10 * MM} Tm (ISMB300) Tj ET"))
    assert text["text"] == "ISMB300" and text["point"] == near(30, 10)
    assert text["size"] == pytest.approx(20 / MM, abs=0.01)
    assert text["angle"] == pytest.approx(math.pi / 2)


def test_a_negative_font_size_is_not_upside_down(tmp_path):
    """Tekla's own PDFs write text this way."""
    [text] = entities(pdf(tmp_path / "a.pdf",
                          "BT /F1 -10 Tf -1.5 0 0 -1 90 90 Tm (GA) Tj ET"))
    assert math.cos(text["angle"]) == pytest.approx(1)
    assert text["stretch"] == pytest.approx(1.5)


def test_letters_placed_one_by_one_are_joined(tmp_path):
    # Helvetica: I is 0.278 wide, S 0.667, M 0.833
    found = entities(pdf(tmp_path / "a.pdf",
                         "BT /F1 10 Tf 1 0 0 1 50 50 Tm (I) Tj 1 0 0 1 52.78 50 Tm (S) Tj "
                         "1 0 0 1 59.45 50 Tm (M) Tj 1 0 0 1 120 50 Tm (FAR) Tj ET"))
    assert [text["text"] for text in found] == ["ISM", "FAR"]


def test_hidden_words_go_on_a_layer_that_is_off(tmp_path):
    source = pdf(tmp_path / "a.pdf", "0 0 m 99 0 l S BT 3 Tr /F1 10 Tf 50 50 Td (B12) Tj ET")
    line, text = entities(source)
    assert text["text"] == "B12"
    assert pdf_to_cad._layer_name(text) == "PDF_TEXT_HIDDEN"
    assert "switched off" in pdf_to_cad.convert({"path": source})


@pytest.mark.parametrize("kind", ["dxf", "dwg"])
def test_the_file_reads_back(tmp_path, kind):
    source = pdf(tmp_path / "plan.pdf",
                 f"1 0 0 RG [{4 * MM} {2 * MM}] 0 d {10 * MM} {20 * MM} m {60 * MM} {20 * MM} l S "
                 f"[] 0 d {CIRCLE} 0 50 m 50 50 l 50 90 l S 10 10 m 20 10 l 15 20 l f "
                 f"BT /F1 10 Tf 1 0 0 1 {30 * MM} {40 * MM} Tm (\\330 20 \\261) Tj ET")
    reply = pdf_to_cad.convert({"path": source, "format": kind, "scale": 10})
    written = tmp_path / f"plan.{kind}"
    assert str(written) in reply

    drawing = cad_reader.read(str(written))
    assert drawing["units"] == {"drawing": "mm", "millimetres_per_unit": 1.0, "assumed": False}
    assert drawing["skipped"] == {"Hatch": 1}
    line, circle, run, text = drawing["entities"]
    assert line["start"] == near(100, 200) and line["end"] == near(600, 200)
    assert circle["radius"] == pytest.approx(500 / MM, abs=0.05)
    assert len(run["points"]) == 3 and not run["closed"]
    assert text["text"] == "\u00d8 20 \u00b1" and text["point"] == near(300, 400)
    assert text["height"] == pytest.approx(100 / MM * 0.716, abs=0.01)
    assert [name.name for name in tmp_path.iterdir()].count("plan." + kind) == 1
    assert not [name for name in tmp_path.iterdir() if name.name.startswith("~")]


def test_pages_go_side_by_side_or_in_their_own_files(tmp_path):
    line = f"0 0 m {10 * MM} 0 l S"
    source = pdf(tmp_path / "set.pdf", line, line, line)
    pdf_to_cad.convert({"path": source, "pages": [1, 3]})
    first, second = cad_reader.read(str(tmp_path / "set.dxf"))["entities"]
    assert first["start"] == near(0, 0) and second["start"] == near(210, 0)

    pdf_to_cad.convert({"path": source, "pages": [1, 3], "separate_files": True})
    assert (tmp_path / "set_page1.dxf").is_file() and (tmp_path / "set_page3.dxf").is_file()
    assert not (tmp_path / "set_page2.dxf").exists()


def test_an_existing_file_is_not_replaced_unasked(tmp_path):
    source = pdf(tmp_path / "a.pdf", "0 0 m 99 0 l S")
    (tmp_path / "a.dxf").write_text("mine")
    with pytest.raises(ValueError, match="already exists"):
        pdf_to_cad.convert({"path": source})
    assert (tmp_path / "a.dxf").read_text() == "mine"
    pdf_to_cad.convert({"path": source, "overwrite": True})
    assert (tmp_path / "a.dxf").read_text() != "mine"


def test_the_reply_names_the_scales_on_the_sheet(tmp_path):
    source = pdf(tmp_path / "a.pdf", "BT /F1 10 Tf 9 9 Td (SCALE 1:50) Tj 0 50 Td (1 : 10) Tj ET")
    reply = pdf_to_cad.convert({"path": source})
    assert "not real sizes" in reply and "1:50" in reply and "1:10" in reply
    reply = pdf_to_cad.convert({"path": source, "scale": 50, "overwrite": True})
    assert "views at another scale" in reply and "Check one known dimension" in reply


def test_a_corrected_scale_is_not_another_scale(tmp_path):
    source = pdf(tmp_path / "a.pdf", "BT /F1 10 Tf 9 9 Td (1:50) Tj ET")
    assert "another scale" not in pdf_to_cad.convert({"path": source, "scale": 48.36})


def test_a_wrong_path_does_not_name_unrelated_pdfs(tmp_path):
    (tmp_path / "resume.pdf").write_text("private")
    (tmp_path / "Floor Plan.pdf").write_text("the one meant")
    with pytest.raises(ValueError) as error:
        pdf_to_cad.read(str(tmp_path / "Floor_Plan.pdf"))
    assert "Floor Plan.pdf" in str(error.value) and "resume" not in str(error.value)


def test_a_scan_is_refused(tmp_path):
    picture = stream("0", "/Type/XObject/Subtype/Image/Width 1/Height 1/BitsPerComponent 8"
                          "/ColorSpace/DeviceGray")
    source = pdf(tmp_path / "scan.pdf",
                 "q 500 0 0 200 0 0 cm /Im Do Q BT 3 Tr /F1 9 Tf (words found by OCR) Tj ET",
                 resources="/XObject<</Im 3 0 R>>", objects=(picture,))
    with pytest.raises(ValueError, match="scan"):
        pdf_to_cad.convert({"path": source})
    assert not (tmp_path / "scan.dxf").exists()


@pytest.mark.parametrize("change, message", [
    ({"path": "drawing.dwg"}, "Give a .pdf file"),
    ({"path": "C:/nowhere/drawing.pdf"}, "There is no file"),
    ({"pages": [2]}, "no page 2"),
    ({"format": "dgn"}, "dxf or dwg"),
    ({"scale": -5}, "more than 0"),
    ({"file_path": "../../outside.dxf"}, "only saved in"),
    ({"file_path": "a.dwg"}, "must end in .dxf"),
])
def test_what_cannot_be_used_is_refused(tmp_path, change, message):
    source = pdf(tmp_path / "a.pdf", "0 0 m 99 0 l S")
    with pytest.raises(ValueError, match=message):
        pdf_to_cad.convert({"path": source, **change})


def test_a_file_that_is_not_a_pdf_and_a_long_set(tmp_path):
    (tmp_path / "bad.pdf").write_text("not a PDF")
    with pytest.raises(ValueError, match="Could not read bad.pdf"):
        pdf_to_cad.convert({"path": str(tmp_path / "bad.pdf")})
    long = pdf(tmp_path / "long.pdf", *["0 0 m 99 0 l S"] * 21)
    with pytest.raises(ValueError, match="21 pages"):
        pdf_to_cad.convert({"path": long})


def test_the_tool_saves_in_the_models_exports_folder(tmp_path, monkeypatch):
    source = pdf(tmp_path / "a.pdf", "0 0 m 99 0 l S")
    model = tmp_path / "model"
    model.mkdir()
    tekla = Mock()
    tekla.get_model_info.return_value = {"name": "M.db1", "path": str(model)}
    monkeypatch.setattr(tools, "tekla", tekla)
    asyncio.run(tools.handle_tool_call("export_pdf_to_cad", {"path": source, "format": "dwg"}))
    assert os.listdir(model / "Exports") == ["a.dwg"]


def test_the_tool_works_with_tekla_closed(tmp_path, monkeypatch):
    source = pdf(tmp_path / "a.pdf", "0 0 m 99 0 l S")
    monkeypatch.setattr(tools, "tekla", None)
    monkeypatch.setattr(tools, "TeklaModel", Mock(side_effect=RuntimeError("closed")))
    server = tools.ServerWithTools("test", "nowhere")
    reply = asyncio.run(server.call_tool("export_pdf_to_cad", {"path": source}))
    assert "No Tekla model is open" in reply.content[0].text
    assert (tmp_path / "a.dxf").is_file()
    with pytest.raises(tools.ToolError, match="closed"):
        asyncio.run(server.call_tool("export_to_csv", {}))


# Pages whose printer cut every line into the dots of a 600 dpi page

DOT = 0.12      # points


def dotted(x1, y1, x2, y2, dash=3, gap=1):
    """A line as such a printer draws it: whole dots, in dashes with gaps no one can see."""
    count = round(max(abs(x2 - x1), abs(y2 - y1)) / DOT)
    dots = [(round((x1 + (x2 - x1) * i / count) / DOT) * DOT,
             round((y1 + (y2 - y1) * i / count) / DOT) * DOT) for i in range(count + 1)]
    path = ""
    for first in range(0, count, dash + gap):
        run = dots[first:first + dash + 1]
        path += " ".join(f"{x:.2f} {y:.2f} {'l' if i else 'm'}" for i, (x, y) in enumerate(run))
        path += " "
    return path + "S "


def filler():
    """Enough other lines to show how the page was printed."""
    return "".join(dotted(10, y, 110, y) for y in range(200, 270, 10))


def test_a_line_cut_into_dots_is_one_line_again(tmp_path):
    source = pdf(tmp_path / "a.pdf", filler() + dotted(10, 10, 300, 90))
    page = pdf_to_cad.read(source)["pages"][0]
    assert page["mended"] and len(page["entities"]) == 8
    line = page["entities"][-1]
    assert line["type"] == "line" and line["dashes"] == ()
    assert line["start"] == pytest.approx((10 / MM, 10 / MM), abs=0.06)
    assert line["end"] == pytest.approx((300 / MM, 90 / MM), abs=0.2)


def test_a_circle_cut_into_dots_is_a_circle_again(tmp_path):
    points = [(round((200 + 40 * math.cos(math.radians(a))) / DOT) * DOT,
               round((100 + 40 * math.sin(math.radians(a))) / DOT) * DOT) for a in range(0, 361)]
    ring = "".join(f"{x:.2f} {y:.2f} m {u:.2f} {v:.2f} l "
                   for (x, y), (u, v) in zip(points[::2], points[1::2]))
    page = pdf_to_cad.read(pdf(tmp_path / "a.pdf", filler() + ring + "S"))["pages"][0]
    # Gaps of 0.25 mm can be seen, so those stay; close them and it is a circle
    assert page["mended"]
    ring = f"{points[0][0]:.2f} {points[0][1]:.2f} m " + "".join(
        f"{x:.2f} {y:.2f} l " for x, y in points[1:])
    circle = pdf_to_cad.read(pdf(tmp_path / "b.pdf", filler() + ring + "S"))[
        "pages"][0]["entities"][-1]
    assert circle["type"] == "circle"
    assert circle["center"] == pytest.approx((200 / MM, 100 / MM), abs=0.05)
    assert circle["radius"] == pytest.approx(40 / MM, abs=0.05)


def test_the_dashes_of_a_dashed_line_become_its_pattern(tmp_path):
    # 2 mm dash, 0.5 gap, 0.5 dash, 0.5 gap
    path, x = "", 10.0
    for number in range(24):
        size = (2 if number % 2 == 0 else 0.5) * MM
        path += f"{x:.2f} 50 m {x + size:.2f} 50 l "
        x += size + 0.5 * MM
    line = pdf_to_cad.read(pdf(tmp_path / "a.pdf", filler() + path + "S"))[
        "pages"][0]["entities"][-1]
    assert line["type"] == "line" and line["dashes"] == pytest.approx((2, 0.5, 0.5, 0.5))


def test_an_ordinary_page_is_not_mended(tmp_path):
    source = pdf(tmp_path / "a.pdf", "".join(f"{x} 9 m {x + 0.3} 9 l S " for x in range(600)))
    page = pdf_to_cad.read(source)["pages"][0]
    assert not page["mended"] and len(page["entities"]) == 567    # the rest is off the page


def test_a_sideways_sheet_is_turned_upright(tmp_path):
    words = "".join(f"1 0 0 1 0 0 Tm 0 -1 1 0 {20 * MM * n} {90 * MM} Tm (NOTE {n}) Tj "
                    for n in range(1, 9))
    source = pdf(tmp_path / "a.pdf", f"BT /F1 9 Tf {words} ET {10 * MM} {20 * MM} m "
                                     f"{60 * MM} {20 * MM} l S")
    page = pdf_to_cad.read(source)["pages"][0]
    assert page["turned"] == 90 and page["size"] == near(100, 200)
    text, line = page["entities"][0], page["entities"][-1]
    assert math.cos(text["angle"]) == pytest.approx(1) and text["point"] == near(10, 20)
    assert line["start"] == near(80, 10) and line["end"] == near(80, 60)
    assert "Turned" in pdf_to_cad.convert({"path": source})

    kept = pdf_to_cad.read(source, rotate=0)["pages"][0]
    assert kept["turned"] == 0 and kept["entities"][-1]["start"] == near(10, 20)
    with pytest.raises(ValueError, match="rotate must be"):
        pdf_to_cad.read(source, rotate=45)


def test_a_turned_arc_keeps_its_shape():
    arc = {"type": "arc", "center": (10, 0), "radius": 5, "start_angle": 0.0,
           "end_angle": math.pi / 2}
    turned = pdf_to_cad._turned(arc, 3, (100, 50))
    assert turned["center"] == (0, 90)
    assert (turned["start_angle"], turned["end_angle"]) == near(1.5 * math.pi, 0)


def test_a_text_in_an_unknown_font_keeps_its_width():
    text = {"text": "HHHH", "font": "ISOCPEUR", "stretch": 1.0, "size": 10, "length": 14.44}
    assert pdf_to_cad._width_factor(text) == pytest.approx(0.5)
    assert pdf_to_cad._width_factor({**text, "font": "ArialMT"}) == 1.0


def test_convert_rejects_zero_scale(tmp_path):
    source = pdf(tmp_path / "a.pdf", f"{10 * MM} {10 * MM} m {50 * MM} {10 * MM} l S")
    with pytest.raises(ValueError, match="scale must be more than 0"):
        pdf_to_cad.convert({"path": source, "scale": 0})
