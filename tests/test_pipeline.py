"""Unit and integration tests for analysis, optimization, and conversion pipeline."""

from __future__ import annotations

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
