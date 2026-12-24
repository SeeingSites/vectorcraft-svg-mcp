"""Unit and integration tests for analysis, optimization, and conversion pipeline."""

from __future__ import annotations

import re
from pathlib import Path

from PIL import Image, ImageDraw

from vectorcraft_svg_mcp.optimizer import optimize_svg_string
from vectorcraft_svg_mcp.pipeline import VectorCraftPipeline


def _create_badge_png(path: Path) -> None:
    img = Image.new("RGBA", (256, 256), (12, 12, 16, 255))
    d = ImageDraw.Draw(img)
    d.ellipse((32, 32, 224, 224), fill=(198, 255, 0, 255))
    d.rectangle((92, 92, 164, 164), fill=(12, 12, 16, 255))
    img.save(path, format="PNG")


def _create_mono_png(path: Path) -> None:
    img = Image.new("L", (200, 200), 255)
    d = ImageDraw.Draw(img)
    d.polygon([(100, 20), (180, 175), (20, 175)], fill=0)
    img.save(path, format="PNG")


def test_analyze_and_convert_vtracer(tmp_path: Path) -> None:
    src = tmp_path / "badge.png"
    out = tmp_path / "badge.svg"
    _create_badge_png(src)

    pipe = VectorCraftPipeline()
    analysis = pipe.analyze(src)
    assert analysis["width"] == 256
    assert analysis["height"] == 256
    assert analysis["recommended_preset"] in {"logo", "icon"}

    res = pipe.convert(src, out, mode="deterministic", preset="auto", backend="vtracer", optimize=True)
    assert res["ok"] is True
    assert out.is_file()
    assert res["final_metrics"]["valid_xml"] is True
    assert res["final_metrics"]["path_count"] >= 1
    assert res["frontier_escalated"] is False


def test_potrace_monochrome(tmp_path: Path) -> None:
    pipe = VectorCraftPipeline()
    if not pipe.potrace.is_available():
        return
    src = tmp_path / "triangle.png"
    out = tmp_path / "triangle.svg"
    _create_mono_png(src)

    res = pipe.convert(src, out, mode="deterministic", preset="icon", backend="potrace", optimize=True)
    assert res["ok"] is True
    assert out.is_file()
    assert res["backend_used"] == "potrace"
    assert res["final_metrics"]["valid_xml"] is True
    assert res["final_metrics"]["path_count"] >= 1


def test_optimize_svg_reduces_size() -> None:
    messy_svg = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!-- generated comment to strip -->\n'
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">\n'
        '  <metadata>extra metadata</metadata>\n'
        '  <g id="unused-group-wrapper">\n'
        '    <path d="M 10.00000 10.00000 L 90.00000 10.00000 L 90.00000 90.00000 Z" fill="#ffffff"/>\n'
        '  </g>\n'
        '</svg>\n'
    )
    opt = optimize_svg_string(messy_svg, digits=2)
    assert opt.after.valid_xml is True
    assert opt.after.bytes < opt.before.bytes
    assert opt.reduction_pct > 0


def test_batch_convert(tmp_path: Path) -> None:
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    in_dir.mkdir()
    _create_badge_png(in_dir / "a.png")
    _create_mono_png(in_dir / "b.png")

    pipe = VectorCraftPipeline()
    report = pipe.batch_convert(in_dir, out_dir, mode="deterministic", preset="auto", backend="auto")
    assert report["total_files"] == 2
    assert report["succeeded"] == 2
    assert report["failed"] == 0
    assert (out_dir / "a.svg").is_file()
    assert (out_dir / "b.svg").is_file()


def _two_colour(size: tuple[int, int] = (300, 200)) -> Image.Image:
    img = Image.new("RGB", size, (240, 240, 240))
    ImageDraw.Draw(img).rectangle((0, 0, size[0] // 4, size[1]), fill=(220, 30, 30))
    return img


def _fills(svg: Path) -> set[str]:
    found = re.findall(r'fill="#([0-9a-f]{6}|[0-9a-f]{3})"', svg.read_text().lower())
    return {"#" + (c if len(c) == 6 else "".join(ch * 2 for ch in c)) for c in found}


def test_grey_artwork_keeps_its_shades(tmp_path: Path) -> None:
    """potrace only knows ink and paper: grey art must not come back black, or not at all."""
    for name, inks in {"mid": [119], "light": [190], "both": [30, 200]}.items():
        img = Image.new("RGB", (1600, 800), (255, 255, 255))
        for i, v in enumerate(inks):
            ImageDraw.Draw(img).ellipse((100 + i * 500, 200, 500 + i * 500, 600), fill=(v, v, v))
        img.resize((400, 200), Image.Resampling.LANCZOS).save(tmp_path / f"{name}.png")
        VectorCraftPipeline().convert(
            tmp_path / f"{name}.png", tmp_path / f"{name}.svg", mode="deterministic"
        )
        shades = [int(c[1:3], 16) for c in _fills(tmp_path / f"{name}.svg")]
        for ink in inks:
            assert any(abs(s - ink) <= 8 for s in shades), (name, ink, shades)


def test_photo_with_rotation_tag_is_traced_upright(tmp_path: Path) -> None:
    exif = Image.Exif()
    exif[0x0112] = 6  # stored lying on its side; shown turned 90 degrees clockwise
    _two_colour().save(tmp_path / "phone.jpg", exif=exif)
    for cap in (1024, 150, 0):
        res = VectorCraftPipeline().convert(
            tmp_path / "phone.jpg", tmp_path / "phone.svg", mode="deterministic", max_dimension=cap
        )
        metrics = res["final_metrics"]
        assert (metrics["width"], metrics["height"]) == ("200", "300")
        x, y, w, h = map(float, metrics["view_box"].split())
        assert h > w


def test_sixteen_bit_scan_keeps_its_shades(tmp_path: Path) -> None:
    img = Image.new("I;16", (300, 200), 50000)
    img.paste(9000, (40, 40, 160, 160))
    img.save(tmp_path / "scan.png")
    res = VectorCraftPipeline().convert(
        tmp_path / "scan.png", tmp_path / "scan.svg", mode="deterministic", backend="vtracer"
    )
    # 9000 and 50000 of 65535 are shades 35 and 195 of 255; vtracer rounds colours a little.
    shades = sorted(int(c[1:3], 16) for c in _fills(tmp_path / "scan.svg"))
    assert res["final_metrics"]["shape_count"] == 2
    assert abs(shades[0] - 35) <= 8 and abs(shades[1] - 195) <= 8, shades


def test_batch_keeps_every_result(tmp_path: Path) -> None:
    for name in ("logo.png", "logo.jpg", "LOGO.webp", "logo-png.bmp", "other.png"):
        _two_colour((80, 60)).save(tmp_path / name)
    rep = VectorCraftPipeline().batch_convert(tmp_path, mode="deterministic")
    outputs = [r["output"] for r in rep["results"]]
    assert rep["succeeded"] == 5
    assert len({o.lower() for o in outputs}) == 5
    assert sorted(p.name for p in (tmp_path / "svg_out").iterdir()) == [
        "LOGO-webp.svg", "logo-jpg.svg", "logo-png-2.svg", "logo-png.svg", "other.svg",
    ]


def test_existing_svg_is_not_replaced_unless_named(tmp_path: Path) -> None:
    _two_colour().save(tmp_path / "logo.png")
    pipe = VectorCraftPipeline()
    assert pipe.convert(tmp_path / "logo.png", mode="deterministic")["output_path"].endswith("logo.svg")
    (tmp_path / "logo.svg").write_text("<svg>original artwork</svg>")
    res = pipe.convert(tmp_path / "logo.png", mode="deterministic")
    assert res["output_path"].endswith("logo.traced.svg")
    assert any("logo.svg already exists" in w for w in res["warnings"])
    assert "original artwork" in (tmp_path / "logo.svg").read_text()
    pipe.convert(tmp_path / "logo.png", tmp_path / "logo.svg", mode="deterministic")
    assert "original artwork" not in (tmp_path / "logo.svg").read_text()
