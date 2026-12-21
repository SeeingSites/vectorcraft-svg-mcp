"""Round-trip accuracy benchmark: image -> SVG -> rendered raster -> compare with the original.

Usage:
    python benchmarks/roundtrip.py                      # built-in synthetic image set
    python benchmarks/roundtrip.py --images DIR         # your own PNG/JPG/WebP files
    python benchmarks/roundtrip.py --backends vtracer,potrace --modes deterministic,local
    python benchmarks/roundtrip.py --json results.json  # also write raw numbers
    python benchmarks/roundtrip.py --backends vtracer --min-ssim 0.7   # CI regression gate

Needs the `render` and `bench` extras (cairosvg + libcairo, numpy).

Metrics (both images flattened onto white, compared at the source's size, capped at 512 px):
    ssim      structural similarity of luminance, 1.0 = identical (7x7 window)
    psnr      peak signal-to-noise ratio over RGB in dB (higher is better; 99 = identical)
    dE        mean CIE76 colour difference in Lab (under ~2.3 is hard to see)
    edgeF1    F1 of edge pixels, with 1 px tolerance (shape/outline fidelity)
    kB        SVG size; paths = number of <path> elements; ms = conversion time
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageCms, ImageDraw, ImageFilter, ImageFont

from vectorcraft_svg_mcp.pipeline import SUPPORTED_IMAGE_EXTS, VectorCraftPipeline

MAX_SIDE = 512


# --- synthetic image set -----------------------------------------------------------


def make_synthetic_set(out: Path) -> list[Path]:
    """Deterministic images covering the kinds of input the presets target."""
    out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(7)
    made: list[Path] = []

    def save(img: Image.Image, name: str) -> None:
        p = out / name
        img.save(p)
        made.append(p)

    # 1. Flat logo on transparency, wide
    im = Image.new("RGBA", (800, 300), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((20, 20, 780, 280), radius=60, fill=(30, 90, 200, 255))
    d.ellipse((60, 60, 240, 240), fill=(255, 200, 0, 255))
    d.polygon([(300, 240), (400, 60), (500, 240)], fill=(255, 255, 255, 255))
    save(im, "logo_flat_alpha.png")

    # 2. App icon with outline ring and inner shapes
    im = Image.new("RGB", (512, 512), (10, 10, 11))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((40, 40, 472, 472), radius=80, fill=(24, 24, 28), outline=(198, 255, 0), width=18)
    d.ellipse((140, 140, 372, 372), fill=(198, 255, 0))
    d.ellipse((200, 200, 312, 312), fill=(10, 10, 11))
    save(im, "icon_ring.png")

    # 2b. Large wordmark (over 1000 px wide: catches coordinate rounding in the optimizer)
    im = Image.new("RGB", (1200, 464), (10, 10, 11))
    d = ImageDraw.Draw(im)
    d.ellipse((40, 60, 380, 400), outline=(198, 255, 0), width=48)
    d.ellipse((170, 190, 250, 270), fill=(198, 255, 0))
    for i, x in enumerate(range(440, 1160, 180)):
        d.polygon([(x, 400), (x + 70, 60), (x + 140, 400), (x + 100, 400), (x + 70, 260), (x + 40, 400)],
                  fill=(198, 255, 0))
    save(im, "wordmark_large.png")

    # 3. Anti-aliased black line art on white
    im = Image.new("L", (600, 600), 255)
    d = ImageDraw.Draw(im)
    for i in range(6):
        d.ellipse((50 + i * 80, 50 + i * 60, 200 + i * 60, 200 + i * 70), outline=0, width=10)
    d.line([(40, 560), (560, 40)], fill=0, width=6)
    save(im.filter(ImageFilter.GaussianBlur(1.0)).convert("RGB"), "lineart_aa.png")

    # 4. Text (small detail, thin strokes)
    im = Image.new("RGB", (900, 300), (255, 255, 255))
    d = ImageDraw.Draw(im)
    try:
        font = ImageFont.load_default(size=72)
    except TypeError:  # Pillow < 10.1
        font = ImageFont.load_default()
    d.text((30, 40), "VectorCraft", fill=(20, 20, 20), font=font)
    d.text((30, 160), "svg 0123", fill=(200, 30, 60), font=font)
    save(im, "text.png")

    # 5. Flat illustration, many colours, soft edges
    im = Image.new("RGB", (600, 600), (240, 235, 220))
    d = ImageDraw.Draw(im)
    palette = [(200, 40, 40), (40, 160, 60), (30, 60, 180), (230, 180, 20), (120, 40, 160),
               (20, 160, 170), (240, 120, 30), (90, 90, 90), (200, 100, 150), (60, 120, 60)]
    for i in range(40):
        x, y = rng.integers(0, 520, size=2)
        r = int(rng.integers(30, 110))
        d.ellipse((x, y, x + r, y + r), fill=palette[i % len(palette)])
    save(im.filter(ImageFilter.GaussianBlur(1.5)), "illustration.png")

    # 6. Smooth gradient poster
    w, h = 640, 400
    xs = np.linspace(0, 1, w)[None, :]
    ys = np.linspace(0, 1, h)[:, None]
    arr = np.stack(
        [255 * xs + 0 * ys, 255 * ys + 0 * xs, 255 * (1 - xs) * (1 - ys) + 80 * xs * ys], axis=-1
    ).clip(0, 255).astype(np.uint8)
    save(Image.fromarray(arr), "gradient.png")

    # 7. Photo-like texture: smooth structure + sensor noise
    base = np.zeros((480, 640, 3))
    yy, xx = np.mgrid[0:480, 0:640]
    base[..., 0] = 128 + 100 * np.sin(xx / 37.0) * np.cos(yy / 53.0)
    base[..., 1] = 90 + 80 * np.sin((xx + yy) / 71.0)
    base[..., 2] = 140 + 60 * np.cos(np.hypot(xx - 320, yy - 240) / 30.0)
    base += rng.normal(0, 14, base.shape)
    save(Image.fromarray(base.clip(0, 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(0.8)),
         "photo_like.jpg")

    return made


# --- metrics -------------------------------------------------------------------------


def _flatten(img: Image.Image) -> Image.Image:
    rgba = img.convert("RGBA")
    bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    return Image.alpha_composite(bg, rgba).convert("RGB")


def _box(a: np.ndarray, k: int = 7) -> np.ndarray:
    """Mean over a k x k window ('valid' region), via 2-D cumulative sums."""
    c = np.cumsum(np.cumsum(np.pad(a, ((1, 0), (1, 0))), axis=0), axis=1)
    return (c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]) / (k * k)


def ssim(x: np.ndarray, y: np.ndarray) -> float:
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    mx, my = _box(x), _box(y)
    vx = _box(x * x) - mx * mx
    vy = _box(y * y) - my * my
    cov = _box(x * y) - mx * my
    s = ((2 * mx * my + c1) * (2 * cov + c2)) / ((mx * mx + my * my + c1) * (vx + vy + c2))
    return float(s.mean())


_LAB = ImageCms.buildTransformFromOpenProfiles(
    ImageCms.createProfile("sRGB"), ImageCms.createProfile("LAB"), "RGB", "LAB"
)


def _lab(img: Image.Image) -> np.ndarray:
    raw = np.asarray(ImageCms.applyTransform(img, _LAB))
    # Pillow stores L as 0..255 and a/b as signed bytes in a uint8 buffer
    ab = raw[..., 1:].view(np.int8).astype(np.float64)
    return np.stack([raw[..., 0].astype(np.float64) * 100.0 / 255.0, ab[..., 0], ab[..., 1]], axis=-1)


def _edges(img: Image.Image) -> np.ndarray:
    e = np.asarray(img.convert("L").filter(ImageFilter.FIND_EDGES)).astype(np.int16)
    return e > 40


def edge_f1(a: Image.Image, b: Image.Image) -> float:
    ea, eb = _edges(a), _edges(b)
    if not ea.any() and not eb.any():
        return 1.0
    dil = lambda m: np.asarray(Image.fromarray(m.astype(np.uint8) * 255).filter(ImageFilter.MaxFilter(3))) > 0  # noqa: E731
    precision = (eb & dil(ea)).sum() / max(1, eb.sum())
    recall = (ea & dil(eb)).sum() / max(1, ea.sum())
    return float(0.0 if precision + recall == 0 else 2 * precision * recall / (precision + recall))


def compare(source: Path, svg_text: str) -> dict[str, float]:
    import cairosvg  # type: ignore

    with Image.open(source) as raw:
        w, h = raw.size
        scale = min(1.0, MAX_SIDE / max(w, h))
        size = (max(1, round(w * scale)), max(1, round(h * scale)))
        src = _flatten(raw).resize(size, Image.Resampling.LANCZOS)
    png = cairosvg.svg2png(bytestring=svg_text.encode("utf-8"), output_width=size[0], output_height=size[1])
    with Image.open(io.BytesIO(png)) as r:
        ren = _flatten(r)
        if ren.size != size:
            ren = ren.resize(size, Image.Resampling.LANCZOS)

    a = np.asarray(src).astype(np.float64)
    b = np.asarray(ren).astype(np.float64)
    mse = float(((a - b) ** 2).mean())
    gray = lambda im: np.asarray(im.convert("L")).astype(np.float64)  # noqa: E731
    return {
        "ssim": round(ssim(gray(src), gray(ren)), 4),
        "psnr": round(99.0 if mse == 0 else 10 * np.log10(255.0**2 / mse), 2),
        "dE": round(float(np.linalg.norm(_lab(src) - _lab(ren), axis=-1).mean()), 2),
        "edgeF1": round(edge_f1(src, ren), 3),
    }


# --- runner --------------------------------------------------------------------------


def run(images: list[Path], backends: list[str], modes: list[str], out_dir: Path) -> list[dict[str, Any]]:
    pipe = VectorCraftPipeline()
    rows: list[dict[str, Any]] = []
    for img in images:
        for backend in backends:
            for mode in modes:
                row: dict[str, Any] = {"image": img.name, "backend": backend, "mode": mode}
                try:
                    t0 = time.perf_counter()
                    res = pipe.convert(img, out_dir / f"{img.stem}.{backend}.{mode}.svg",
                                       mode=mode, backend=backend)
                    row["ms"] = round((time.perf_counter() - t0) * 1000)
                    svg = Path(res["output_path"]).read_text(encoding="utf-8")
                    row.update(compare(img, svg))
                    row.update({
                        "used": res["backend_used"],
                        "preset": res["preset_used"],
                        "tiers": "+".join(res["tiers_invoked"]),
                        "kB": round(res["final_metrics"]["bytes"] / 1024, 1),
                        "paths": res["final_metrics"]["path_count"],
                        "src_kB": round(img.stat().st_size / 1024, 1),
                        "overrides": {k: v for k, v in res["params_used"].items()
                                      if any(k in (n.get("recommended_overrides") or {})
                                             for n in res["llm_trace"])},
                    })
                except Exception as exc:  # report, keep going
                    row["error"] = f"{type(exc).__name__}: {exc}"[:160]
                rows.append(row)
                print(_fmt_row(row), file=sys.stderr, flush=True)
    return rows


def _fmt_row(r: dict[str, Any]) -> str:
    if "error" in r:
        return f"| {r['image']} | {r['backend']} | {r['mode']} | error: {r['error']} |"
    return (f"| {r['image']} | {r['used']} | {r['mode']} | {r['ssim']:.3f} | {r['psnr']:.1f} | "
            f"{r['dE']:.1f} | {r['edgeF1']:.2f} | {r['kB']} | {r['paths']} | {r['ms']} |")


def markdown(rows: list[dict[str, Any]]) -> str:
    head = ("| image | engine | mode | SSIM | PSNR dB | ΔE | edge F1 | kB | paths | ms |\n"
            "|---|---|---|---|---|---|---|---|---|---|")
    return "\n".join([head] + [_fmt_row(r) for r in rows])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--images", type=Path, help="directory of images (default: built-in synthetic set)")
    ap.add_argument("--backends", default="vtracer,potrace")
    ap.add_argument("--modes", default="deterministic")
    ap.add_argument("--out", type=Path, help="where to keep the SVGs (default: temporary)")
    ap.add_argument("--json", type=Path, help="also write raw results as JSON")
    ap.add_argument("--min-ssim", type=float, default=0.0,
                    help="exit non-zero if any result's SSIM is below this (regression gate)")
    args = ap.parse_args(argv)

    with tempfile.TemporaryDirectory(prefix="vc-bench-") as tmp:
        tmp_dir = Path(tmp)
        if args.images:
            images = sorted(p for p in args.images.iterdir() if p.suffix.lower() in SUPPORTED_IMAGE_EXTS)
        else:
            images = make_synthetic_set(tmp_dir / "images")
        out_dir = args.out or tmp_dir / "svg"
        out_dir.mkdir(parents=True, exist_ok=True)
        rows = run(images, args.backends.split(","), args.modes.split(","), out_dir)

    print(markdown(rows))
    if args.json:
        args.json.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    failed = [r for r in rows if "error" in r or r["ssim"] < args.min_ssim]
    for r in failed:
        print(f"FAIL {r['image']} {r['backend']} {r['mode']}: {r.get('error') or r['ssim']}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
