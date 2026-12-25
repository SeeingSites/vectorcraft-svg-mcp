"""Accuracy regressions found by tracing ~190 varied images and comparing the rendered SVG
with the source (see benchmarks/README.md): lost small text, gradients flattened to one
colour, white artwork on transparency vanishing, and pixel art smeared into blobs."""

from __future__ import annotations

import io
import re
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageStat

from vectorcraft_svg_mcp.analyze import (
    analyze_image_file,
    detect_pixel_grid,
    is_dithered,
    is_native_pixel_art,
)
from vectorcraft_svg_mcp.optimizer import count_fill_colors, optimize_svg_string, plain_root_numbers
from vectorcraft_svg_mcp.pipeline import VectorCraftPipeline


def _cairosvg_works() -> bool:
    try:
        import cairosvg  # type: ignore

        cairosvg.svg2png(bytestring=b'<svg xmlns="http://www.w3.org/2000/svg" width="2" height="2"/>')
        return True
    except Exception:
        return False


needs_cairo = pytest.mark.skipif(not _cairosvg_works(), reason="cairosvg/libcairo not available")
needs_potrace = pytest.mark.skipif(
    not VectorCraftPipeline().potrace.is_available(), reason="potrace not installed"
)


def _render(svg_path: Path, size: tuple[int, int]) -> Image.Image:
    import cairosvg  # type: ignore

    png = cairosvg.svg2png(url=str(svg_path), output_width=size[0], output_height=size[1])
    return Image.open(io.BytesIO(png)).convert("RGBA")


def _on(img: Image.Image, color: tuple[int, int, int]) -> Image.Image:
    bg = Image.new("RGBA", img.size, color + (255,))
    return Image.alpha_composite(bg, img.convert("RGBA")).convert("RGB")


def _mean_abs_diff(a: Image.Image, b: Image.Image) -> float:
    return sum(ImageStat.Stat(ImageChops.difference(a, b)).mean) / 3.0


def _font(size: int) -> ImageFont.ImageFont:
    for name in ("DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "Arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


# --- white / single-colour artwork on a transparent background ---------------------


@needs_potrace
def test_white_artwork_on_transparency_is_kept(tmp_path: Path) -> None:
    img = Image.new("RGBA", (300, 120), (0, 0, 0, 0))
    ImageDraw.Draw(img).rounded_rectangle((20, 20, 280, 100), 30, fill=(255, 255, 255, 255))
    img.save(tmp_path / "white.png")
    res = VectorCraftPipeline().convert(tmp_path / "white.png", tmp_path / "white.svg", mode="deterministic")
    svg = (tmp_path / "white.svg").read_text()
    assert res["final_metrics"]["shape_count"] >= 1, res["warnings"]
    assert not any("no vector shapes" in w for w in res["warnings"])
    assert re.search(r'fill="#(fff|ffffff)"', svg, re.I), svg[:300]


@needs_potrace
@needs_cairo
def test_single_colour_transparent_icon_keeps_shape_and_colour(tmp_path: Path) -> None:
    # Thin anti-aliased grey strokes on transparency, like an outline UI icon.
    big = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    for i in range(5):
        d.ellipse((100 + i * 60, 100 + i * 40, 900 - i * 40, 900 - i * 60), outline=(68, 68, 68, 255), width=16)
    img = big.resize((256, 256), Image.Resampling.LANCZOS)
    img.save(tmp_path / "icon.png")
    res = VectorCraftPipeline().convert(
        tmp_path / "icon.png", tmp_path / "icon.svg", mode="deterministic", backend="potrace"
    )
    assert res["backend_used"] == "potrace"
    svg = (tmp_path / "icon.svg").read_text()
    assert re.search(r'fill="#4[0-9a-f]4[0-9a-f]4[0-9a-f]"', svg, re.I), "artwork colour not kept"
    ren = _render(tmp_path / "icon.svg", img.size)
    # Opaque areas match (alpha), and the strokes stay strokes on a dark background too.
    src_mask = img.getchannel("A").point(lambda a: 255 if a >= 128 else 0)
    ren_mask = ren.getchannel("A").point(lambda a: 255 if a >= 128 else 0)
    assert _mean_abs_diff(src_mask.convert("RGB"), ren_mask.convert("RGB")) < 255 * 0.03
    assert _mean_abs_diff(_on(img, (0, 0, 0)), _on(ren, (0, 0, 0))) < 6


# --- pixel art ---------------------------------------------------------------------


def _sprite(scale: int) -> Image.Image:
    pal = [(0, 0, 0, 0), (34, 32, 52, 255), (217, 87, 99, 255), (251, 242, 54, 255), (99, 155, 255, 255)]
    rows = ["0011221100", "0122332210", "1233443321", "1234004321", "1234004321",
            "1233443321", "0122332210", "0011221100", "0004114000", "0040000400"]
    small = Image.new("RGBA", (10, 10))
    small.putdata([pal[int(c)] for row in rows for c in row])
    return small.resize((10 * scale, 10 * scale), Image.Resampling.NEAREST)


def test_pixel_grid_detection() -> None:
    assert detect_pixel_grid(_sprite(12)) == 12
    assert detect_pixel_grid(_sprite(1)) == 1  # native size: nothing to detect
    assert detect_pixel_grid(Image.new("RGB", (64, 64), "white")) == 1  # blank
    aa = _sprite(12).resize((121, 121), Image.Resampling.LANCZOS)
    assert detect_pixel_grid(aa) == 1  # anti-aliased: not pixel art


@needs_cairo
def test_pixel_art_is_traced_exactly(tmp_path: Path) -> None:
    img = _sprite(16)
    img.save(tmp_path / "sprite.png")
    analysis = analyze_image_file(tmp_path / "sprite.png")
    assert analysis.pixel_grid == 16 and analysis.recommended_preset == "pixel"
    res = VectorCraftPipeline().convert(tmp_path / "sprite.png", tmp_path / "sprite.svg", mode="hybrid")
    assert res["preset_used"] == "pixel"
    assert not res["llm_trace"], "pixel art needs no model tuning"
    svg = (tmp_path / "sprite.svg").read_text()
    assert 'width="160"' in svg and 'height="160"' in svg
    assert 'shape-rendering="crispEdges"' in svg
    ren = _render(tmp_path / "sprite.svg", img.size)
    assert _mean_abs_diff(_on(img, (255, 255, 255)), _on(ren, (255, 255, 255))) < 2


# --- smooth gradients -------------------------------------------------------------


@needs_cairo
def test_gradient_is_not_flattened_to_one_colour(tmp_path: Path) -> None:
    w, h = 400, 200
    img = Image.new("RGB", (w, h))
    img.putdata([(int(255 - 215 * x / w), int(94 - 34 * x / w), int(58 + 142 * x / w)) for _ in range(h) for x in range(w)])
    img.save(tmp_path / "grad.png")
    res = VectorCraftPipeline().convert(tmp_path / "grad.png", tmp_path / "grad.svg", mode="deterministic")
    svg = (tmp_path / "grad.svg").read_text()
    assert count_fill_colors(svg) >= 8, svg[:400]
    assert any("colour copy" in n for n in res["notes"])
    ren = _render(tmp_path / "grad.svg", img.size)
    assert _mean_abs_diff(img, _on(ren, (255, 255, 255))) < 6  # was ~60 with one flat colour


# --- fine detail in screenshots and photos ------------------------------------------


@needs_cairo
def test_small_text_in_a_screenshot_survives(tmp_path: Path) -> None:
    img = Image.new("RGB", (700, 300), (252, 249, 240))
    d = ImageDraw.Draw(img)
    for i in range(8):
        d.text((20, 15 + i * 34), "Lorem ipsum dolor sit amet, consectetur adipiscing.", fill=(40, 30, 20), font=_font(18))
    # A photo-like strip pushes the image into the photo preset, as real screenshots are.
    for x in range(0, 700, 2):
        d.line((x, 290, x, 300), fill=((x * 37) % 255, (x * 91) % 255, (x * 53) % 255))
    img.save(tmp_path / "shot.png")
    res = VectorCraftPipeline().convert(
        tmp_path / "shot.png", tmp_path / "shot.svg", mode="deterministic", preset="photo"
    )
    ren = _on(_render(tmp_path / "shot.svg", img.size), (255, 255, 255)).convert("L")
    dark = lambda im: sum(im.crop((0, 0, 700, 285)).point(lambda p: 255 if p < 120 else 0).histogram()[255:])
    src_dark = dark(img.convert("L"))
    assert dark(ren) > 0.6 * src_dark, f"text ink kept: {dark(ren)} of {src_dark} px ({res['params_used']})"


# --- SVG size attributes --------------------------------------------------------------


def test_root_size_is_written_without_exponents() -> None:
    svg = '<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="3000" viewBox="0 0 1000 3000"><rect width="1000" height="3000"/></svg>'
    out = optimize_svg_string(svg).svg
    root = re.search(r"<svg\b[^>]*>", out).group(0)
    assert 'width="1000"' in root and 'height="3000"' in root and 'viewBox="0 0 1000 3000"' in root
    assert plain_root_numbers('<svg width="2.5e2" height="1E3" viewBox="0 0 2.5e2 1e3">') == (
        '<svg width="250" height="1000" viewBox="0 0 250 1000">'
    )


# --- single-colour logos and icons on transparency ------------------------------------


def _teal_mark(size: int) -> Image.Image:
    big = Image.new("RGBA", (size * 8, size * 8), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    s = size * 8
    d.polygon([(s // 2, 0), (s, s // 2), (s // 2, s), (0, s // 2)], fill=(0, 140, 153, 255))
    d.ellipse((s * 3 // 8, s * 3 // 8, s * 5 // 8, s * 5 // 8), fill=(0, 0, 0, 0))
    return big.resize((size, size), Image.Resampling.LANCZOS)


def test_single_colour_detection() -> None:
    from vectorcraft_svg_mcp.analyze import single_ink_colour

    assert single_ink_colour(_teal_mark(64)) == "#008c99"
    two = _teal_mark(64)
    ImageDraw.Draw(two).rectangle((0, 0, 20, 20), fill=(255, 200, 0, 255))
    assert single_ink_colour(two) is None  # two colours
    assert single_ink_colour(_teal_mark(64).convert("RGB")) is None  # no transparency
    shadow = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).ellipse((10, 10, 54, 54), fill=(0, 0, 0, 90))
    ImageDraw.Draw(shadow).ellipse((20, 20, 44, 44), fill=(255, 220, 0, 255))
    assert single_ink_colour(shadow) is None  # soft shadow in another colour


@needs_potrace
@needs_cairo
def test_small_single_colour_logo_is_traced_in_its_colour(tmp_path: Path) -> None:
    img = _teal_mark(64)
    img.save(tmp_path / "mark.png")
    res = VectorCraftPipeline().convert(tmp_path / "mark.png", tmp_path / "mark.svg", mode="hybrid")
    assert res["backend_used"] == "potrace", res["analysis"]["reasoning"]
    assert "#008c99" in (tmp_path / "mark.svg").read_text().lower()
    ren = _render(tmp_path / "mark.svg", img.size)
    assert _mean_abs_diff(_on(img, (255, 255, 255)), _on(ren, (255, 255, 255))) < 4
    assert _mean_abs_diff(_on(img, (0, 0, 0)), _on(ren, (0, 0, 0))) < 4


# --- quality score ---------------------------------------------------------------------


@needs_cairo
def test_quality_score_catches_lost_text_and_flattened_gradients(tmp_path: Path) -> None:
    pytest.importorskip("numpy")
    from vectorcraft_svg_mcp.optimizer import score_svg_quality

    text = Image.new("RGB", (600, 200), (252, 249, 240))
    d = ImageDraw.Draw(text)
    for i in range(6):
        d.text((10, 8 + i * 30), "Lorem ipsum dolor sit amet, consectetur adipiscing elit.", fill=(30, 30, 30), font=_font(16))
    text.save(tmp_path / "text.png")
    background_only = '<svg xmlns="http://www.w3.org/2000/svg" width="600" height="200"><rect width="600" height="200" fill="#fcf9f0"/></svg>'
    assert score_svg_quality(background_only, source_image_path=tmp_path / "text.png")["pixel_score"] < 0.75

    w, h = 400, 200
    grad = Image.new("RGB", (w, h))
    grad.putdata([(int(255 - 215 * x / w), 80, int(58 + 142 * x / w)) for _ in range(h) for x in range(w)])
    grad.save(tmp_path / "grad.png")
    flat = '<svg xmlns="http://www.w3.org/2000/svg" width="400" height="200"><rect width="400" height="200" fill="#94507f"/></svg>'
    assert score_svg_quality(flat, source_image_path=tmp_path / "grad.png")["pixel_score"] < 0.75


# --- soft transparency -----------------------------------------------------------------


def _card_with_shadow() -> Image.Image:
    from PIL import ImageFilter

    img = Image.new("RGBA", (400, 260), (0, 0, 0, 0))
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle((50, 60, 360, 220), 30, fill=(0, 0, 0, 140))
    img = Image.alpha_composite(img, shadow.filter(ImageFilter.GaussianBlur(14)))
    ImageDraw.Draw(img).rounded_rectangle((40, 40, 350, 200), 30, fill=(250, 120, 40, 255))
    return img


@needs_cairo
def test_soft_shadow_keeps_its_transparency(tmp_path: Path) -> None:
    img = _card_with_shadow()
    img.save(tmp_path / "card.png")
    res = VectorCraftPipeline().convert(tmp_path / "card.png", tmp_path / "card.svg", mode="deterministic")
    assert any("opacity bands" in n for n in res["notes"]), res["notes"]
    assert 'opacity="' in (tmp_path / "card.svg").read_text()
    ren = _render(tmp_path / "card.svg", img.size)
    # Was ~35 grey levels off on white (the shadow came out solid black).
    assert _mean_abs_diff(_on(img, (255, 255, 255)), _on(ren, (255, 255, 255))) < 6
    assert _mean_abs_diff(img.getchannel("A").convert("RGB"), ren.getchannel("A").convert("RGB")) < 8


def test_crisp_edged_logo_is_not_traced_in_bands(tmp_path: Path) -> None:
    from vectorcraft_svg_mcp.analyze import SOFT_ALPHA_MIN_RATIO, soft_alpha_ratio

    big = Image.new("RGBA", (1600, 1600), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    d.ellipse((100, 100, 1500, 1500), fill=(30, 90, 200, 255))
    d.rectangle((600, 300, 1000, 1300), fill=(255, 200, 0, 255))
    logo = big.resize((200, 200), Image.Resampling.LANCZOS)  # anti-aliased edges only
    assert soft_alpha_ratio(logo) < SOFT_ALPHA_MIN_RATIO
    assert soft_alpha_ratio(_card_with_shadow()) >= SOFT_ALPHA_MIN_RATIO


# --- tiny icons, native-size pixel art and dithered pictures --------------------------


def _tiny_icon(side: int) -> Image.Image:
    """A soft-edged icon in three flat colours, drawn large and shrunk."""
    big = Image.new("RGBA", (side * 16, side * 16), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    s = side * 16
    d.ellipse((s * 0.05, s * 0.05, s * 0.95, s * 0.95), fill=(255, 204, 77, 255))
    for x in (0.33, 0.67):
        d.ellipse((s * (x - 0.05), s * 0.3, s * (x + 0.05), s * 0.45), fill=(102, 69, 0, 255))
    d.arc((s * 0.25, s * 0.3, s * 0.75, s * 0.78), 20, 160, fill=(221, 46, 68, 255), width=s // 16)
    return big.resize((side, side), Image.Resampling.LANCZOS)


@needs_cairo
@pytest.mark.parametrize("side", [24, 32, 64])
def test_tiny_icons_keep_thin_strokes(tmp_path: Path, side: int) -> None:
    img = _tiny_icon(side)
    img.save(tmp_path / "icon.png")
    res = VectorCraftPipeline().convert(
        tmp_path / "icon.png", tmp_path / "icon.svg", mode="deterministic", backend="vtracer"
    )
    assert res["preset_used"] != "pixel"
    assert any("tiny" in n for n in res["notes"])
    assert _mean_abs_diff(_on(img, (255, 255, 255)), _on(_render(tmp_path / "icon.svg", img.size), (255, 255, 255))) < 6
    # Enlarged, it is the drawing: sharp shapes, not blobs or blocks.
    truth = _on(_tiny_icon(256), (255, 255, 255))
    assert _mean_abs_diff(truth, _on(_render(tmp_path / "icon.svg", (256, 256)), (255, 255, 255))) < 9
    assert (tmp_path / "icon.svg").stat().st_size < 20_000


def test_native_pixel_art_is_told_from_icons_and_blanks() -> None:
    assert is_native_pixel_art(_sprite(1))
    assert not is_native_pixel_art(_tiny_icon(24))
    assert not is_native_pixel_art(Image.new("RGB", (16, 16), "white"))
    assert not is_native_pixel_art(Image.new("RGB", (200, 200), "white"))


@needs_cairo
def test_native_size_sprite_is_traced_exactly(tmp_path: Path) -> None:
    img = _sprite(1)
    img.save(tmp_path / "s.png")
    res = VectorCraftPipeline().convert(tmp_path / "s.png", tmp_path / "s.svg", mode="deterministic")
    assert res["preset_used"] == "pixel"
    big = _on(img.resize((160, 160), Image.Resampling.NEAREST), (255, 255, 255))
    assert _mean_abs_diff(big, _on(_render(tmp_path / "s.svg", (160, 160)), (255, 255, 255))) < 1


@needs_cairo
def test_dithered_shades_become_tones_not_specks(tmp_path: Path) -> None:
    shades = Image.radial_gradient("L")
    shades.convert("1").save(tmp_path / "d.png")
    assert is_dithered(shades.convert("1"))
    assert not is_dithered(shades) and not is_dithered(_sprite(8)) and not is_dithered(_tiny_icon(64))
    res = VectorCraftPipeline().convert(tmp_path / "d.png", tmp_path / "d.svg", mode="deterministic")
    assert any("Dithered" in n for n in res["notes"])
    assert res["final_metrics"]["shape_count"] < 600
    out = _on(_render(tmp_path / "d.svg", shades.size), (255, 255, 255))
    assert _mean_abs_diff(shades.convert("RGB"), out) < 16
