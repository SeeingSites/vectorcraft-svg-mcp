"""Image analysis and routing recommendations (preset, backend, local vs frontier)."""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from itertools import combinations
from math import dist, gcd
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageFilter, ImageOps, ImageStat, UnidentifiedImageError

# Share of pixels (after flattening onto white) whose gray level is a mid-tone.
# Anti-aliased black-on-white art sits well under this; photos and color art sit well above.
MONO_MIDTONE_MAX = 0.12

EXIF_ORIENTATION = 0x0112


def needs_normalizing(img: Image.Image) -> bool:
    """True when the stored pixels are not what a viewer shows: phone photos carry a
    rotation tag, and 16-bit greyscale scans lose everything but their darkest shades
    when read as 8-bit."""
    return img.getexif().get(EXIF_ORIENTATION, 1) != 1 or img.mode.startswith("I")


def normalized(img: Image.Image) -> Image.Image:
    """The image as a viewer shows it: turned upright, at most 8 bits per channel."""
    img = ImageOps.exif_transpose(img)
    if img.mode.startswith("I"):
        deep = img.convert("I")
        if img.mode != "I" or deep.getextrema()[1] > 255:
            deep = deep.point(lambda v: v * (1 / 257))
        img = deep.convert("L")
    return img


# potrace sees ink (darker than INK_THRESHOLD) and paper, nothing in between: a light grey
# shape would vanish and a second shade of ink would turn into the first.
INK_THRESHOLD = 160
PAPER_MIN = 216


def is_two_tone(gray: Image.Image) -> bool:
    """True when the flat areas are one shade of ink on light paper. Only flat areas count:
    anti-aliased and blurred edges pass through every shade."""
    sample = gray.copy()
    sample.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
    spread = ImageChops.subtract(
        sample.filter(ImageFilter.MaxFilter(3)), sample.filter(ImageFilter.MinFilter(3))
    )
    hist = sample.histogram(spread.point(lambda v: 255 if v <= 8 else 0))
    ink = sum(hist[:INK_THRESHOLD])
    seen = tone = 0
    while ink and seen < ink / 2:
        seen += hist[tone]
        tone += 1
    others = sum(n for v, n in enumerate(hist[:PAPER_MIN]) if not (ink and abs(v - tone + 1) <= 16))
    return sum(hist[PAPER_MIN:]) > 0 and others <= max(0.003 * sum(hist), 0.05 * ink)


# Pixel art is traced at its native resolution; past this size it is ordinary artwork.
PIXEL_ART_MAX_NATIVE = 256
PIXEL_ART_MAX_COLORS = 64
PIXEL_ART_MIN_NATIVE = 4


def detect_pixel_grid(img: Image.Image) -> int:
    """Return k > 1 when the image is made entirely of k x k blocks of identical pixels
    (pixel art scaled up with nearest-neighbour), else 1. Exact, so photos and
    anti-aliased art never match."""
    w, h = img.size
    g = gcd(w, h)
    if g < 2 or max(w, h) // g > PIXEL_ART_MAX_NATIVE * 64:
        return 1
    rgba = img.convert("RGBA")
    colors = rgba.getcolors(PIXEL_ART_MAX_COLORS)
    if colors is None or len(colors) < 2:
        return 1  # more colours than pixel art uses, or a blank image
    for k in sorted((d for d in range(2, min(g, 64) + 1) if g % d == 0), reverse=True):
        if min(w, h) // k < PIXEL_ART_MIN_NATIVE:
            continue
        if max(w, h) // k > PIXEL_ART_MAX_NATIVE:
            break
        small = rgba.resize((w // k, h // k), Image.Resampling.NEAREST)
        if small.resize((w, h), Image.Resampling.NEAREST).tobytes() == rgba.tobytes():
            return k
    return 1


# Pixel art at its native size (one pixel per cell, like a 16 px sprite) has no blocks to
# find. What gives it away is size, hard edges and a small palette with every colour used
# on purpose; anti-aliasing leaves many in-between shades of a pixel or two each.
NATIVE_PIXEL_MAX_SIDE = 64
NATIVE_PIXEL_MAX_COLORS = 32
NATIVE_PIXEL_MAX_RARE = 0.25


def is_native_pixel_art(img: Image.Image) -> bool:
    w, h = img.size
    if max(w, h) > NATIVE_PIXEL_MAX_SIDE or min(w, h) < PIXEL_ART_MIN_NATIVE:
        return False
    colors = img.convert("RGBA").getcolors(w * h) or []
    if any(5 < c[3] < 250 for _, c in colors):
        return False  # soft edges
    visible = [n for n, c in colors if c[3] >= 250]
    clear = sum(n for n, c in colors if c[3] <= 5)
    if not visible or len(visible) + bool(clear) < 2 or len(visible) > NATIVE_PIXEL_MAX_COLORS:
        return False
    rare = sum(1 for n in visible if n < max(2, 0.004 * sum(visible)))
    return rare <= NATIVE_PIXEL_MAX_RARE * len(visible)


# Dithering fakes a shade with a fine mix of dots, which traces to thousands of specks. In
# a dithered image many pixels differ from the neighbours on both sides; drawings, text and
# flat art have few such pixels, and photos have far more colours.
DITHER_MAX_COLORS = 64
DITHER_MIN_SHARE = 0.2
DITHER_MIN_SIDE = 48


def is_dithered(img: Image.Image) -> bool:
    w, h = img.size
    if min(w, h) < DITHER_MIN_SIDE:
        return False
    rgba = img.convert("RGBA")
    if rgba.getcolors(DITHER_MAX_COLORS) is None:
        return False
    rgb = rgba.convert("RGB")
    lone = None
    for dx, dy in ((1, 0), (-1, 0)):
        differs = ImageChops.difference(rgb, ImageChops.offset(rgb, dx, dy))
        mask = differs.convert("L").point(lambda v: 255 if v > 8 else 0)
        lone = mask if lone is None else ImageChops.multiply(lone, mask)
    assert lone is not None
    return ImageStat.Stat(lone).mean[0] / 255.0 >= DITHER_MIN_SHARE


def undithered(img: Image.Image) -> Image.Image:
    """The shades a dithered image stands for: each pixel mixed with its neighbours."""
    return img.convert("RGBA").convert("RGBa").filter(ImageFilter.GaussianBlur(1.5)).convert("RGBA")


# Single-colour artwork on transparency (icons, one-colour logos, white wordmarks) traces
# best from its alpha channel with potrace, filled with its own colour.
SINGLE_INK_MAX_STDDEV = 12.0
SINGLE_INK_MIN_ALPHA = 32
SINGLE_INK_MIN_SIDE = 20
TRANSPARENT_MIN_RATIO = 0.005


def single_ink_colour(img: Image.Image) -> str | None:
    """'#rrggbb' when every visible pixel of a partly transparent image is one colour
    (anti-aliased edges vary only in alpha), else None."""
    rgba = img.convert("RGBA")
    alpha = rgba.getchannel("A")
    total = max(1, rgba.width * rgba.height)
    if min(rgba.size) < SINGLE_INK_MIN_SIDE or sum(alpha.histogram()[:250]) / total <= TRANSPARENT_MIN_RATIO:
        return None
    visible = alpha.point(lambda a: 255 if a >= SINGLE_INK_MIN_ALPHA else 0, mode="L")
    if visible.getbbox() is None:
        return None
    stat = ImageStat.Stat(rgba.convert("RGB"), mask=visible)
    if max(stat.stddev) > SINGLE_INK_MAX_STDDEV:
        return None
    return "#{:02x}{:02x}{:02x}".format(*(int(round(c)) for c in stat.median[:3]))


# Share of visible pixels (alpha >= 16) that are partly transparent. Anti-aliased edges
# stay well under this; drop shadows, glows and semi-transparent fills go over it.
SOFT_ALPHA_MIN_RATIO = 0.10


# In an image this small (the longer side, in pixels) edges alone can pass that share, so
# only transparency more than an edge wide counts.
TINY_MAX_SIDE = 96


def soft_alpha_ratio(img: Image.Image) -> float:
    alpha = img.convert("RGBA").getchannel("A")
    if max(img.size) <= TINY_MAX_SIDE:
        soft = alpha.point(lambda a: 255 if 16 <= a < 240 else 0)
        if not soft.filter(ImageFilter.MinFilter(3)).getbbox():
            return 0.0
    hist = alpha.histogram()
    visible = sum(hist[16:])
    return round(sum(hist[16:240]) / visible, 4) if visible else 0.0


# The colours a tiny drawing is made of, without the in-between shades of its soft edges.
ARTWORK_MAX_COLOURS = 24
ARTWORK_SAME_COLOUR = 24.0
ARTWORK_MIN_COVER = 0.8


def artwork_colours(img: Image.Image) -> list[tuple[int, int, int]]:
    """Most used first. A shade that lies between two colours used more is an edge between
    them, not a colour of its own. Empty when a few flat colours don't account for the
    picture, as in a thumbnail of a photo."""
    rgba = img.convert("RGBA")
    opaque = Counter(c[:3] for n, c in rgba.getcolors(rgba.width * rgba.height) or [] if c[3] >= 200 for _ in range(n))
    # Group near-identical shades (gradients and JPEG noise) under the most used one.
    groups: list[list[Any]] = []
    for colour, n in opaque.most_common():
        for g in groups:
            if dist(g[0], colour) <= ARTWORK_SAME_COLOUR:
                g[1] += n
                break
        else:
            groups.append([colour, n])
    groups.sort(key=lambda g: -g[1])
    kept: list[list[Any]] = []
    explained = 0
    for colour, n in groups:
        between = any(
            n < 0.6 * min(na, nb) and dist(a, colour) + dist(colour, b) <= 1.06 * dist(a, b)
            for (a, na), (b, nb) in combinations(kept, 2)
        )
        if between:
            explained += n
        elif n >= 2 and len(kept) < ARTWORK_MAX_COLOURS:
            kept.append([colour, n])
            explained += n
    if explained < ARTWORK_MIN_COVER * sum(opaque.values()):
        return []
    return [tuple(c) for c, _ in kept]


def to_native_pixels(img: Image.Image, grid: int) -> Image.Image:
    """Shrink pixel art made of grid x grid blocks back to one pixel per block."""
    w, h = img.size
    return img.convert("RGBA").resize((w // grid, h // grid), Image.Resampling.NEAREST)


@dataclass
class ImageAnalysis:
    path: str
    format: str
    width: int
    height: int
    mode: str
    has_transparency: bool
    transparent_ratio: float
    is_monochrome: bool
    estimated_palette_colors: int
    edge_density: float
    midtone_ratio: float
    ink_colour: str | None  # set when the image is one colour on transparency
    soft_alpha: float  # share of visible pixels that are partly transparent
    pixel_grid: int  # k > 1: pixel art made of k x k blocks (see detect_pixel_grid)
    native_pixel_art: bool  # pixel art with one pixel per cell
    dithered: bool  # shades made of a fine mix of dots; smoothed before tracing
    complexity: str  # "pixel_art" | "simple_mono" | "logo_icon" | "illustration" | "complex_photo"
    recommended_preset: str  # "pixel" | "logo" | "icon" | "illustration" | "photo"
    recommended_backend: str  # "vectorcraft" | "vtracer" | "potrace"
    recommended_mode: str  # "deterministic" | "local" | "hybrid"
    frontier_needed: bool
    reasoning: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def analyze_image_file(
    image_path: str | Path,
    vectorcraft_available: bool = False,
    potrace_available: bool = False,
) -> ImageAnalysis:
    p = Path(image_path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Image not found: {p}")

    try:
        img_ctx = Image.open(p)
        img_ctx.load()
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError(f"Could not read {p.name} as an image: {exc}") from exc

    with img_ctx as img:
        fmt = img.format or p.suffix.lstrip(".").upper() or "UNKNOWN"
        mode = img.mode
        if needs_normalizing(img):
            img = normalized(img)
        width, height = img.size

        rgba = img.convert("RGBA")
        pixel_grid = detect_pixel_grid(rgba)
        native_pixel_art = pixel_grid == 1 and is_native_pixel_art(rgba)
        dithered = pixel_grid == 1 and not native_pixel_art and is_dithered(rgba)
        if dithered:
            rgba = undithered(rgba)
        ink_colour = single_ink_colour(rgba)
        soft_alpha = soft_alpha_ratio(rgba)
        # Downsample copy for fast, consistent analysis
        sample = rgba.copy()
        sample.thumbnail((256, 256), Image.Resampling.LANCZOS)

        alpha = sample.getchannel("A")
        alpha_hist = alpha.histogram()
        total_px = max(1, sample.width * sample.height)
        transparent_px = sum(alpha_hist[:250])
        transparent_ratio = round(transparent_px / total_px, 4)
        has_transparency = transparent_ratio > 0.005

        # Flatten transparency onto white, the same way the potrace backend does, so
        # transparent pixels don't count as black in the color statistics.
        white = Image.new("RGBA", sample.size, (255, 255, 255, 255))
        rgb = Image.alpha_composite(white, sample).convert("RGB")
        # Check whether image is effectively monochrome/grayscale
        r, g, b = rgb.split()
        _get = lambda ch: list(ch.get_flattened_data() if hasattr(ch, "get_flattened_data") else ch.getdata())
        r_data = _get(r)
        g_data = _get(g)
        b_data = _get(b)
        chroma_pixels = sum(
            1 for rv, gv, bv in zip(r_data, g_data, b_data)
            if max(abs(rv - gv), abs(gv - bv), abs(rv - bv)) > 12
        )
        is_monochrome = (chroma_pixels / total_px) < 0.02

        # Estimate distinct colors: median-cut to at most 64, keep colors covering >= 0.1%
        quant = rgb.quantize(colors=64, method=Image.Quantize.MEDIANCUT)
        q_hist = [c for c in quant.histogram() if c >= max(3, int(total_px * 0.001))]
        estimated_palette_colors = len(q_hist)

        # Edge density via FIND_EDGES
        gray = rgb.convert("L")
        paper = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        two_tone = is_monochrome and is_two_tone(Image.alpha_composite(paper, rgba).convert("L"))
        gray_hist = gray.histogram()
        midtone_ratio = round(sum(gray_hist[40:216]) / total_px, 4)
        edges = gray.filter(ImageFilter.FIND_EDGES)
        edge_mean = ImageStat.Stat(edges).mean[0]
        edge_density = round(edge_mean / 255.0, 4)

    # Classify complexity and recommend preset + workflow tier
    if pixel_grid > 1 or native_pixel_art:
        complexity = "pixel_art"
        recommended_preset = "pixel"
        recommended_backend = "vectorcraft" if vectorcraft_available else "vtracer"
        recommended_mode = "deterministic"
        frontier_needed = False
        reasoning = (
            f"Pixel art ({f'{pixel_grid}x{pixel_grid} blocks of identical pixels' if pixel_grid > 1 else 'at its native size'}); tracing each "
            "native pixel as a square reproduces it exactly."
        )
    elif ink_colour is not None:
        complexity = "simple_mono"
        recommended_preset = "icon" if max(width, height) <= 512 else "logo"
        recommended_backend = (
            "vectorcraft" if vectorcraft_available else ("potrace" if potrace_available else "vtracer")
        )
        recommended_mode = "deterministic"
        frontier_needed = False
        reasoning = (
            f"Single-colour artwork ({ink_colour}) on transparency; tracing its outline gives "
            "clean, compact paths in the artwork's own colour."
        )
    elif is_monochrome and (estimated_palette_colors <= 6 or midtone_ratio < MONO_MIDTONE_MAX):
        complexity = "simple_mono"
        recommended_preset = "icon" if max(width, height) <= 512 else "logo"
        recommended_backend = (
            "vectorcraft"
            if vectorcraft_available
            else ("potrace" if potrace_available and two_tone else "vtracer")
        )
        recommended_mode = "deterministic"
        frontier_needed = False
        reasoning = (
            "Monochrome artwork with low color count; deterministic tracing produces clean, "
            "compact paths at $0 model cost."
        )
    elif estimated_palette_colors <= 16 and edge_density < 0.16:
        complexity = "logo_icon"
        recommended_preset = "icon" if max(width, height) <= 384 else "logo"
        recommended_backend = "vectorcraft" if vectorcraft_available else "vtracer"
        recommended_mode = "deterministic"
        frontier_needed = False
        reasoning = (
            "Clean graphic/logo with limited color palette; deterministic tracing + scour optimization "
            "is sufficient, with optional local LLM parameter tuning."
        )
    elif estimated_palette_colors <= 42 and edge_density < 0.25:
        complexity = "illustration"
        recommended_preset = "illustration"
        recommended_backend = "vectorcraft" if vectorcraft_available else "vtracer"
        recommended_mode = "local"
        frontier_needed = False
        reasoning = (
            "Multi-color illustration; local tracing + optional local VLM/LLM critique handles "
            "color-layer tradeoffs without frontier API costs."
        )
    else:
        complexity = "complex_photo"
        recommended_preset = "photo"
        recommended_backend = "vectorcraft" if vectorcraft_available else "vtracer"
        recommended_mode = "hybrid"
        frontier_needed = True
        reasoning = (
            "High color count / dense texture; start with deterministic + local model tier and "
            "escalate to frontier only if quality score drops below threshold."
        )

    return ImageAnalysis(
        path=str(p),
        format=fmt,
        width=width,
        height=height,
        mode=mode,
        has_transparency=has_transparency,
        transparent_ratio=transparent_ratio,
        is_monochrome=is_monochrome,
        estimated_palette_colors=estimated_palette_colors,
        edge_density=edge_density,
        midtone_ratio=midtone_ratio,
        ink_colour=ink_colour,
        soft_alpha=soft_alpha,
        pixel_grid=pixel_grid,
        native_pixel_art=native_pixel_art,
        dithered=dithered,
        complexity=complexity,
        recommended_preset=recommended_preset,
        recommended_backend=recommended_backend,
        recommended_mode=recommended_mode,
        frontier_needed=frontier_needed,
        reasoning=reasoning,
    )
