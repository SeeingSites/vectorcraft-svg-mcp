"""Regression tests for failure modes found in review: malformed model replies, silent
VectorCraft failures, hangs, broken pixel scoring, and surprise frontier calls."""

from __future__ import annotations

import dataclasses
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFilter

from vectorcraft_svg_mcp import pipeline as pipeline_mod
from vectorcraft_svg_mcp.analyze import analyze_image_file
from vectorcraft_svg_mcp.backends.vectorcraft_mcp import VectorCraftMcpBackend
from vectorcraft_svg_mcp.config import RuntimeConfig
from vectorcraft_svg_mcp.llm_router import sanitize_overrides
from vectorcraft_svg_mcp.optimizer import optimize_svg_string, score_svg_quality
from vectorcraft_svg_mcp.pipeline import VectorCraftPipeline


def _cairosvg_works() -> bool:
    try:
        import cairosvg  # type: ignore

        cairosvg.svg2png(bytestring=b'<svg xmlns="http://www.w3.org/2000/svg" width="2" height="2"/>')
        return True
    except Exception:
        return False


needs_cairo = pytest.mark.skipif(not _cairosvg_works(), reason="cairosvg/libcairo not available")


def _wide_logo_with_alpha(path: Path) -> None:
    img = Image.new("RGBA", (800, 300), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((20, 20, 780, 280), radius=60, fill=(30, 90, 200, 255))
    d.ellipse((60, 60, 240, 240), fill=(255, 200, 0, 255))
    img.save(path)


def _flat_badge(path: Path) -> None:
    img = Image.new("RGB", (256, 256), (12, 12, 16))
    d = ImageDraw.Draw(img)
    d.ellipse((32, 32, 224, 224), fill=(198, 255, 0))
    img.save(path)


# --- model replies -------------------------------------------------------------------


def test_sanitize_overrides_drops_and_clamps() -> None:
    clean, notes = sanitize_overrides(
        {
            "filter_speckle": "lots",
            "color_precision": 99,
            "layer_difference": -5,
            "corner_threshold": 45.4,
            "path_precision": True,
            "max_iterations": 100000,
            "mode": "polygon",
        }
    )
    assert clean == {"color_precision": 8, "layer_difference": 8, "corner_threshold": 45}
    assert any("max_iterations" in n for n in notes)
    assert any("filter_speckle" in n for n in notes)
    assert sanitize_overrides(["not", "a", "dict"])[0] == {}


def test_malformed_local_model_reply_does_not_break_conversion(tmp_path: Path, fake_llm_factory) -> None:
    llm = fake_llm_factory(
        '```json\n{"overrides": {"filter_speckle": "lots", "color_precision": 99, '
        '"max_iterations": 100000}, "critique": "x"}\n```'
    )
    src = tmp_path / "badge.png"
    _flat_badge(src)
    cfg = dataclasses.replace(RuntimeConfig.from_env(), local_llm_base_url=llm.url)
    res = VectorCraftPipeline(cfg).convert(src, tmp_path / "badge.svg", mode="local", backend="vtracer")
    assert res["ok"] is True
    assert "local" in res["tiers_invoked"]
    assert res["params_used"]["color_precision"] == 8
    assert res["params_used"]["max_iterations"] == 10  # preset value, model can't change it
    assert len(llm.calls) == 1
    # Models get statistics, not where the file is: a path names the user and their folders.
    assert "badge" not in llm.calls[0]["text"] and str(tmp_path) not in llm.calls[0]["text"]


def test_blank_or_bad_numbers_in_the_environment_mean_the_default(monkeypatch) -> None:
    monkeypatch.setenv("HYBRID_QUALITY_THRESHOLD", "")
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "30s")
    monkeypatch.setenv("VECTORCRAFT_TIMEOUT_SECONDS", "45")
    cfg = RuntimeConfig.from_env()
    assert cfg.hybrid_quality_threshold == 0.80
    assert (cfg.llm_timeout_seconds, cfg.vectorcraft_timeout_seconds) == (30.0, 45.0)


def test_no_model_calls_when_backend_is_not_vtracer(tmp_path: Path, fake_llm_factory) -> None:
    pipe = VectorCraftPipeline()
    if not pipe.potrace.is_available():
        pytest.skip("potrace not installed")
    llm = fake_llm_factory('{"overrides": {}, "critique": "x"}')
    src = tmp_path / "badge.png"
    _flat_badge(src)
    cfg = dataclasses.replace(RuntimeConfig.from_env(), local_llm_base_url=llm.url)
    res = VectorCraftPipeline(cfg).convert(src, tmp_path / "b.svg", mode="hybrid", backend="potrace")
    assert llm.calls == []
    assert any("only tunes vtracer" in w for w in res["warnings"])


# --- hybrid escalation ------------------------------------------------------------------


def _forced_score(pixel: float | None):
    def fake(svg_text: str, max_recommended_paths: int = 300, source_image_path=None):
        return {"score": 0.1, "method": "test", "pixel_score": pixel, "metrics": {}}

    return fake


def test_hybrid_does_not_pay_for_frontier_without_pixel_comparison(
    tmp_path: Path, fake_llm_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    frontier = fake_llm_factory('{"overrides": {"filter_speckle": 12}, "critique": "x"}')
    monkeypatch.setattr(pipeline_mod, "score_svg_quality", _forced_score(None))
    cfg = dataclasses.replace(
        RuntimeConfig.from_env(), frontier_llm_base_url=frontier.url, frontier_api_key="sk-test"
    )
    src = tmp_path / "badge.png"
    _flat_badge(src)
    res = VectorCraftPipeline(cfg).convert(src, tmp_path / "b.svg", mode="hybrid", backend="vtracer")
    assert frontier.calls == []
    assert res["frontier_escalated"] is False
    assert any("no pixel comparison" in w for w in res["warnings"])


def test_hybrid_escalates_when_pixel_score_is_low(
    tmp_path: Path, fake_llm_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    frontier = fake_llm_factory('{"overrides": {"filter_speckle": 12}, "critique": "x"}')
    monkeypatch.setattr(pipeline_mod, "score_svg_quality", _forced_score(0.2))
    cfg = dataclasses.replace(
        RuntimeConfig.from_env(), frontier_llm_base_url=frontier.url, frontier_api_key="sk-test"
    )
    src = tmp_path / "badge.png"
    _flat_badge(src)
    res = VectorCraftPipeline(cfg).convert(src, tmp_path / "b.svg", mode="hybrid", backend="vtracer")
    assert len(frontier.calls) == 1
    assert frontier.calls[0]["auth"] == "Bearer sk-test"
    assert res["frontier_escalated"] is True
    assert res["params_used"]["filter_speckle"] == 12


# --- scoring and optimization -------------------------------------------------------------


@needs_cairo
def test_pixel_score_handles_transparency_and_aspect_ratio(tmp_path: Path) -> None:
    src = tmp_path / "wide.png"
    _wide_logo_with_alpha(src)
    res = VectorCraftPipeline().convert(src, tmp_path / "wide.svg", mode="deterministic", backend="vtracer")
    # A faithful trace of a wide logo on a transparent background must score as faithful.
    assert res["quality"]["pixel_score"] > 0.9

    blank = '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="300"><path d="M0 0h1v1z"/></svg>'
    assert score_svg_quality(blank, source_image_path=src)["pixel_score"] < 0.6


def test_optimizer_keeps_intrinsic_size() -> None:
    svg = '<svg xmlns="http://www.w3.org/2000/svg" width="320" height="200"><path d="M0 0L10 10Z"/></svg>'
    opt = optimize_svg_string(svg)
    assert opt.after.width == "320"
    assert opt.after.height == "200"
    assert opt.after.view_box == "0 0 320 200"


# --- analysis ----------------------------------------------------------------------


def test_antialiased_line_art_is_routed_as_monochrome(tmp_path: Path) -> None:
    img = Image.new("L", (600, 600), 255)
    d = ImageDraw.Draw(img)
    for i in range(6):
        d.ellipse((50 + i * 80, 50 + i * 60, 200 + i * 60, 200 + i * 70), outline=0, width=12)
    img.filter(ImageFilter.GaussianBlur(1.2)).save(tmp_path / "lines.png")
    a = analyze_image_file(tmp_path / "lines.png", potrace_available=True)
    assert a.complexity == "simple_mono"
    assert a.recommended_backend == "potrace"


def test_unreadable_image_gives_clear_error(tmp_path: Path) -> None:
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"\x89PNG\r\n\x1a\nnot really")
    with pytest.raises(ValueError, match="Could not read bad.png"):
        analyze_image_file(bad)


def test_blank_image_warns(tmp_path: Path) -> None:
    Image.new("RGB", (64, 64), (255, 255, 255)).save(tmp_path / "blank.png")
    res = VectorCraftPipeline().convert(tmp_path / "blank.png", tmp_path / "blank.svg", mode="deterministic")
    assert any("no vector shapes" in w for w in res["warnings"])


# --- VectorCraft bridge -----------------------------------------------------------------


def _vc_pipeline(cli: Path) -> VectorCraftPipeline:
    cfg = dataclasses.replace(RuntimeConfig.from_env(), vectorcraft_cli_path=str(cli))
    return VectorCraftPipeline(cfg)


def test_vectorcraft_raster_only_export_is_an_error(tmp_path: Path, fake_vectorcraft) -> None:
    pipe = _vc_pipeline(fake_vectorcraft("param_error_raster"))
    src = tmp_path / "badge.png"
    _flat_badge(src)
    with pytest.raises(RuntimeError, match="embedded raster"):
        pipe.convert(src, tmp_path / "b.svg", mode="deterministic", backend="vectorcraft")


def test_vectorcraft_failure_falls_back_in_auto_mode(tmp_path: Path, fake_vectorcraft) -> None:
    pipe = _vc_pipeline(fake_vectorcraft("param_error_raster"))
    src = tmp_path / "badge.png"
    _flat_badge(src)
    res = pipe.convert(src, tmp_path / "b.svg", mode="deterministic", backend="auto")
    assert res["backend_used"] == "vtracer"
    assert any("VectorCraft failed" in w for w in res["warnings"])


def test_vectorcraft_param_rejection_retries_with_engine_defaults(tmp_path: Path, fake_vectorcraft) -> None:
    pipe = _vc_pipeline(fake_vectorcraft("ok"))
    src = tmp_path / "badge.png"
    _flat_badge(src)
    res = pipe.convert(src, tmp_path / "b.svg", mode="deterministic", backend="vectorcraft")
    assert res["backend_used"] == "vectorcraft"
    assert res["params_used"] == {}
    assert any("traced with its defaults" in n for n in res["notes"])


def test_vectorcraft_without_trace_command_is_an_error(tmp_path: Path, fake_vectorcraft) -> None:
    pipe = _vc_pipeline(fake_vectorcraft("no_trace"))
    src = tmp_path / "badge.png"
    _flat_badge(src)
    with pytest.raises(RuntimeError, match="no image trace command"):
        pipe.convert(src, tmp_path / "b.svg", mode="deterministic", backend="vectorcraft")


def test_hung_vectorcraft_cli_times_out(tmp_path: Path) -> None:
    cli = tmp_path / "vectorcraft-cli"
    cli.write_text("#!/bin/sh\nexec sleep 600\n")
    cli.chmod(0o755)
    backend = VectorCraftMcpBackend(str(cli), probe_timeout=1.0)
    t0 = time.monotonic()
    status = backend.status()
    assert time.monotonic() - t0 < 10
    assert status["mcp_probe_ok"] is False
    assert "did not answer" in status["mcp_probe_error"]


def test_optimizer_keeps_coordinates_on_large_drawings() -> None:
    # scour's precision is significant digits: at 2 digits, 987.65 became 990 and large
    # images came back shifted and warped. Coordinates must survive to ~0.01.
    import re

    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="900">'
        '<path d="M512.37 900.12L987.65 12.5L1100.25 450.75Z" transform="translate(13.37 7.25)"/></svg>'
    )
    opt = optimize_svg_string(svg, digits=2)
    nums = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", opt.svg.split("<path", 1)[1])]
    for expected in (512.37, 900.12, 13.37):
        assert any(abs(n - expected) < 0.011 for n in nums), (expected, opt.svg)


def test_unreachable_local_model_is_reported(tmp_path: Path) -> None:
    src = tmp_path / "badge.png"
    _flat_badge(src)
    res = VectorCraftPipeline().convert(src, tmp_path / "b.svg", mode="local", backend="vtracer")
    assert res["tiers_invoked"] == ["deterministic"]
    assert any("Local model tuning did not run" in w for w in res["warnings"])


def test_svg_keeps_the_source_pixel_size(tmp_path: Path) -> None:
    # Large images are traced on a downscaled copy; the SVG must still be the source's size.
    src = tmp_path / "wide.png"
    img = Image.new("RGB", (1500, 600), (10, 10, 11))
    ImageDraw.Draw(img).ellipse((100, 100, 500, 500), fill=(198, 255, 0))
    img.save(src)
    res = VectorCraftPipeline().convert(src, tmp_path / "wide.svg", mode="deterministic", backend="vtracer")
    assert (res["final_metrics"]["width"], res["final_metrics"]["height"]) == ("1500", "600")


def test_potrace_svg_size_is_in_pixels_not_points(tmp_path: Path) -> None:
    pipe = VectorCraftPipeline()
    if not pipe.potrace.is_available():
        pytest.skip("potrace not installed")
    src = tmp_path / "tri.png"
    img = Image.new("L", (300, 200), 255)
    ImageDraw.Draw(img).polygon([(150, 20), (280, 180), (20, 180)], fill=0)
    img.save(src)
    res = pipe.convert(src, tmp_path / "tri.svg", mode="deterministic", backend="potrace")
    assert (res["final_metrics"]["width"], res["final_metrics"]["height"]) == ("300", "200")
