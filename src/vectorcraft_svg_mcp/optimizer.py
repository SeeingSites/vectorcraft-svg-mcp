"""SVG optimization (scour) and structural/perceptual quality metrics."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scour import scour

if TYPE_CHECKING:
    from PIL import Image


@dataclass
class SvgMetrics:
    valid_xml: bool
    bytes: int
    path_count: int
    shape_count: int
    group_count: int
    view_box: str | None
    width: str | None
    height: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class OptimizeResult:
    svg: str
    before: SvgMetrics
    after: SvgMetrics
    reduction_bytes: int
    reduction_pct: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "before": self.before.to_dict(),
            "after": self.after.to_dict(),
            "reduction_bytes": self.reduction_bytes,
            "reduction_pct": self.reduction_pct,
        }


def inspect_svg(svg_text: str) -> SvgMetrics:
    raw_bytes = len(svg_text.encode("utf-8"))
    try:
        root = ET.fromstring(svg_text)
    except ET.ParseError:
        return SvgMetrics(
            valid_xml=False,
            bytes=raw_bytes,
            path_count=0,
            shape_count=0,
            group_count=0,
            view_box=None,
            width=None,
            height=None,
        )

    def _local(tag: str) -> str:
        return tag.split("}", 1)[-1] if "}" in tag else tag

    path_count = 0
    shape_count = 0
    group_count = 0
    shape_tags = {"path", "rect", "circle", "ellipse", "polygon", "polyline", "line"}
    for elem in root.iter():
        tag = _local(elem.tag)
        if tag == "path":
            path_count += 1
        if tag in shape_tags:
            shape_count += 1
        if tag == "g":
            group_count += 1

    return SvgMetrics(
        valid_xml=True,
        bytes=raw_bytes,
        path_count=path_count,
        shape_count=shape_count,
        group_count=group_count,
        view_box=root.attrib.get("viewBox"),
        width=root.attrib.get("width"),
        height=root.attrib.get("height"),
    )


def ensure_viewbox(svg_text: str) -> str:
    """Ensure the root <svg> element has a viewBox if width/height are numeric."""
    try:
        root = ET.fromstring(svg_text)
    except ET.ParseError:
        return svg_text

    if "viewBox" not in root.attrib:
        w = root.attrib.get("width", "")
        h = root.attrib.get("height", "")
        mw = re.match(r"^([0-9]+(?:\.[0-9]+)?)", w.strip())
        mh = re.match(r"^([0-9]+(?:\.[0-9]+)?)", h.strip())
        if mw and mh:
            root.attrib["viewBox"] = f"0 0 {mw.group(1)} {mh.group(1)}"
            ET.register_namespace("", "http://www.w3.org/2000/svg")
            return ET.tostring(root, encoding="unicode")
    return svg_text


def set_intrinsic_size(svg_text: str, width: int, height: int) -> str:
    """Make the SVG's width/height the source image's size in pixels.

    Tracing can run on a downscaled copy (max_dimension), and potrace writes sizes in
    points (600 px -> "600pt", which renders as 800 px). The viewBox keeps the traced
    coordinate system, so only the displayed size changes.
    """
    svg_text = ensure_viewbox(svg_text)
    match = re.search(r"<svg\b[^>]*>", svg_text)
    if not match or "viewBox" not in match.group(0):
        return svg_text
    tag = match.group(0)
    for name, value in (("width", width), ("height", height)):
        pattern = rf'(\s){name}\s*=\s*(["\'])[^"\']*\2'
        if re.search(pattern, tag):
            tag = re.sub(pattern, rf'\g<1>{name}="{value}"', tag, count=1)
        else:
            tag = tag[:4] + f' {name}="{value}"' + tag[4:]
    return svg_text[: match.start()] + tag + svg_text[match.end():]


def set_root_attribute(svg_text: str, name: str, value: str) -> str:
    """Set (or replace) one attribute on the root <svg> element."""
    match = re.search(r"<svg\b[^>]*>", svg_text)
    if not match:
        return svg_text
    tag = match.group(0)
    pattern = rf'(\s){re.escape(name)}\s*=\s*(["\'])[^"\']*\2'
    if re.search(pattern, tag):
        tag = re.sub(pattern, lambda m: f'{m.group(1)}{name}="{value}"', tag, count=1)
    else:
        tag = tag[:4] + f' {name}="{value}"' + tag[4:]
    return svg_text[: match.start()] + tag + svg_text[match.end():]


def _plain_number(token: str) -> str:
    """'1e3' -> '1000', '2.5e2' -> '250': scour writes exponents, which some SVG consumers
    (older design tools, some parsers) reject in width/height/viewBox."""
    try:
        value = float(token)
    except ValueError:
        return token
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return text if text not in ("", "-0") else "0"


def plain_root_numbers(svg_text: str) -> str:
    """Write the root element's width, height and viewBox without exponent notation."""
    match = re.search(r"<svg\b[^>]*>", svg_text)
    if not match or not re.search(r"\d[eE][+-]?\d", match.group(0)):
        return svg_text
    tag = match.group(0)

    def fix(m: re.Match) -> str:
        name, quote, value = m.group(1), m.group(2), m.group(3)
        value = re.sub(r"-?\d*\.?\d+[eE][+-]?\d+", lambda n: _plain_number(n.group(0)), value)
        return f"{name}={quote}{value}{quote}"

    tag = re.sub(r'\b(width|height|viewBox)=(["\'])([^"\']*)\2', fix, tag)
    return svg_text[: match.start()] + tag + svg_text[match.end():]


def count_fill_colors(svg_text: str) -> int:
    """Number of distinct fill colours used by the drawing."""
    return len({c.lower() for c in re.findall(r'fill\s*[=:]\s*["\']?\s*(#[0-9a-fA-F]{3,8}|rgb\([^)]*\))', svg_text)})


def _coordinate_extent(metrics: SvgMetrics) -> float:
    """Largest coordinate magnitude the document is drawn in (viewBox, else width/height)."""
    for raw in (metrics.view_box, f"{metrics.width or ''} {metrics.height or ''}"):
        nums = [abs(float(n)) for n in re.findall(r"-?[0-9]*\.?[0-9]+(?:[eE][+-]?[0-9]+)?", raw or "")]
        if nums:
            return max(nums)
    return 10000.0


def significant_digits_for(metrics: SvgMetrics, decimals: int) -> int:
    """scour's precision is in significant digits, not decimal places. With 2 significant
    digits a coordinate of 512.37 becomes 510, which visibly shifts and warps any image
    wider than ~100 px. Keep every integer digit of the coordinate range plus `decimals`."""
    integer_digits = len(str(int(_coordinate_extent(metrics)))) if _coordinate_extent(metrics) >= 1 else 1
    return max(3, min(10, integer_digits + max(0, int(decimals))))


def optimize_svg_string(svg_text: str, digits: int = 3) -> OptimizeResult:
    """Optimize with scour, keeping `digits` decimal places of the drawing's coordinates."""
    normalized = ensure_viewbox(svg_text)
    before = inspect_svg(normalized)

    options = scour.sanitizeOptions(options=None)
    options.digits = significant_digits_for(before, digits)
    options.strip_comments = True
    options.strip_xml_prolog = True
    options.remove_metadata = True
    options.remove_descriptive_elements = True
    # Keep width/height: ensure_viewbox() already added a viewBox, and scour's
    # "viewboxing" would replace the intrinsic size with 100%, which makes the SVG
    # render at the wrong size in <img> tags and most design tools.
    options.enable_viewboxing = False
    options.indent_type = "none"
    options.newlines = False
    options.shorten_ids = True
    options.strip_ids = False
    options.simple_colors = True
    options.group_collapse = True

    optimized = plain_root_numbers(scour.scourString(normalized, options=options))
    after = inspect_svg(optimized)

    # Keep original if scour somehow expanded or broke XML
    if not after.valid_xml or after.bytes > before.bytes:
        optimized = normalized
        after = before

    reduction_bytes = max(0, before.bytes - after.bytes)
    reduction_pct = round((reduction_bytes / before.bytes) * 100.0, 2) if before.bytes > 0 else 0.0

    return OptimizeResult(
        svg=optimized,
        before=before,
        after=after,
        reduction_bytes=reduction_bytes,
        reduction_pct=reduction_pct,
    )


def _flatten_on_white(img: "Image.Image") -> "Image.Image":
    from PIL import Image

    rgba = img.convert("RGBA")
    bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    return Image.alpha_composite(bg, rgba).convert("RGB")


PIXEL_SCORE_SIDE = 512
SSIM_WINDOW = 7


def _box_mean(a, k: int):
    """Mean over k x k windows (valid region) via cumulative sums."""
    import numpy as np  # type: ignore

    c = np.cumsum(np.cumsum(np.pad(a, ((1, 0), (1, 0))), axis=0), axis=1)
    return (c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]) / float(k * k)


def _ssim(x, y) -> float:
    """Mean structural similarity of two 0..255 luminance arrays (7x7 uniform window)."""
    k = min(SSIM_WINDOW, x.shape[0], x.shape[1])
    if k < 2:
        return 1.0 if abs(float(x.mean()) - float(y.mean())) < 1 else 0.0
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    mx, my = _box_mean(x, k), _box_mean(y, k)
    vx = _box_mean(x * x, k) - mx * mx
    vy = _box_mean(y * y, k) - my * my
    cxy = _box_mean(x * y, k) - mx * my
    s = ((2 * mx * my + c1) * (2 * cxy + c2)) / ((mx * mx + my * my + c1) * (vx + vy + c2))
    return float(s.mean())


def _pixel_similarity(svg_text: str, source_image_path: str | Path, side: int = PIXEL_SCORE_SIDE) -> float:
    """Render the SVG and compare it with the source raster.

    Both images are flattened onto white (so a transparent background does not count as
    a difference) and compared at the source's own aspect ratio (so tall or wide images
    are not letterboxed against a stretched source), at up to `side` px on the long side.

    The score is the lower of two checks, because each misses what the other catches:
    structural similarity (SSIM) of luminance, which drops when small text, faces or thin
    lines are lost, and mean colour difference, which drops when a gradient is flattened
    to one colour. Without numpy only the colour difference is used.
    """
    import io

    import cairosvg  # type: ignore
    from PIL import Image, ImageChops, ImageStat

    with Image.open(source_image_path) as src_raw:
        sw, sh = src_raw.size
        scale = min(1.0, side / max(sw, sh))
        size = (max(1, round(sw * scale)), max(1, round(sh * scale)))
        src = _flatten_on_white(src_raw)
        if src.size != size:
            src = src.resize(size, Image.Resampling.LANCZOS)

    png_bytes = cairosvg.svg2png(
        bytestring=svg_text.encode("utf-8"), output_width=size[0], output_height=size[1]
    )
    with Image.open(io.BytesIO(png_bytes)) as ren_raw:
        ren = _flatten_on_white(ren_raw)
        if ren.size != size:
            ren = ren.resize(size, Image.Resampling.LANCZOS)

    diff = ImageChops.difference(src, ren)
    mae = sum(ImageStat.Stat(diff).mean) / (3.0 * 255.0)
    colour_score = max(0.0, min(1.0, 1.0 - mae * 2.2))
    try:
        import numpy as np  # type: ignore
    except ImportError:
        return round(colour_score, 4)
    lum = lambda im: np.asarray(im.convert("L"), dtype=np.float64)
    structure = max(0.0, min(1.0, _ssim(lum(src), lum(ren))))
    return round(min(colour_score, structure), 4)


def score_svg_quality(
    svg_text: str,
    max_recommended_paths: int = 300,
    source_image_path: str | Path | None = None,
) -> dict[str, Any]:
    """Compute a 0..1 quality score using structural heuristics and optional raster SSIM/MAE."""
    metrics = inspect_svg(svg_text)
    if not metrics.valid_xml or metrics.shape_count == 0:
        return {
            "score": 0.0,
            "method": "structural",
            "reason": "Invalid XML or zero vector shapes produced.",
            "metrics": metrics.to_dict(),
        }

    # Structural score: penalize severe path bloat or oversized output
    path_ratio = metrics.shape_count / max(1, max_recommended_paths)
    if path_ratio <= 1.0:
        structural_score = 0.92
    elif path_ratio <= 2.0:
        structural_score = 0.85 - 0.10 * (path_ratio - 1.0)
    else:
        structural_score = max(0.45, 0.75 - 0.08 * (path_ratio - 2.0))

    if not metrics.view_box:
        structural_score -= 0.05

    # Optional pixel comparison if cairosvg is installed
    pixel_score: float | None = None
    pixel_error: str | None = None
    if source_image_path is not None:
        try:
            pixel_score = _pixel_similarity(svg_text, source_image_path)
        except Exception as exc:  # cairosvg missing, libcairo missing, or render failure
            pixel_score = None
            pixel_error = f"{type(exc).__name__}: {exc}"[:200]

    if pixel_score is not None:
        final_score = round(0.7 * pixel_score + 0.3 * structural_score, 4)
        method = "hybrid_pixel_structural"
    else:
        final_score = round(max(0.0, min(1.0, structural_score)), 4)
        method = "structural"

    return {
        "score": final_score,
        "method": method,
        "structural_score": round(structural_score, 4),
        "pixel_score": pixel_score,
        "pixel_error": pixel_error,
        "metrics": metrics.to_dict(),
    }
