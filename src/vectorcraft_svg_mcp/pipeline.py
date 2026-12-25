"""End-to-end hybrid image-to-SVG conversion pipeline."""

from __future__ import annotations

import re
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

from PIL import Image

from .analyze import (
    SOFT_ALPHA_MIN_RATIO,
    TINY_MAX_SIDE,
    analyze_image_file,
    artwork_colours,
    needs_normalizing,
    normalized,
    to_native_pixels,
    undithered,
)
from .backends import PotraceBackend, VectorCraftMcpBackend, VTracerBackend
from .config import RuntimeConfig
from .llm_router import HybridLlmRouter
from .optimizer import (
    count_fill_colors,
    inspect_svg,
    optimize_svg_string,
    score_svg_quality,
    set_intrinsic_size,
    set_root_attribute,
)
from .presets import get_preset

SUPPORTED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}

# vtracer merges a smooth gradient into one flat colour. When a many-colour image comes
# back with this few fill colours, it is traced again from a posterized copy.
GRADIENT_RETRY_MAX_FILLS = 2
GRADIENT_RETRY_MIN_PALETTE = 16
POSTERIZE_COLORS = 32

# vtracer works to the nearest pixel, so on a tiny anti-aliased icon a thin stroke is lost
# or doubled. Such images are enlarged smoothly first, which gives it room to follow edges.
TINY_WORK_SIDE = 320

# vtracer draws every shape opaque, so shadows, glows and semi-transparent fills come out
# solid. Such images are traced once per band of alpha values and each band is drawn at
# its mean opacity.
ALPHA_BAND_EDGES = (16, 72, 128, 184, 240, 256)


def _is_blank(path: Path) -> bool:
    with Image.open(path) as img:
        return img.convert("RGBA").getcolors(1) is not None


def _batch_targets(sources: list[Path]) -> list[Path]:
    """Output path for each image, all different. logo.png and logo.jpg in one folder become
    logo-png.svg and logo-jpg.svg. Compared without case, as macOS and Windows do."""
    def key(p: Path) -> str:
        return str(p).casefold()

    stems = Counter(key(s.with_suffix(".svg")) for s in sources)
    used = {k for k, n in stems.items() if n == 1}
    targets = []
    for s in sources:
        target = s.with_suffix(".svg")
        if stems[key(target)] > 1:
            name, n = f"{s.stem}-{s.suffix[1:].lower()}", 1
            target = s.with_name(f"{name}.svg")
            while key(target) in used:
                n += 1
                target = s.with_name(f"{name}-{n}.svg")
            used.add(key(target))
        targets.append(target)
    return targets


class VectorCraftPipeline:
    def __init__(self, config: RuntimeConfig | None = None) -> None:
        self.config = config or RuntimeConfig.from_env()
        self.vectorcraft = VectorCraftMcpBackend(
            cli_path=self.config.vectorcraft_cli_path,
            mode=self.config.vectorcraft_mode,
            call_timeout=self.config.vectorcraft_timeout_seconds,
        )
        self.vtracer = VTracerBackend()
        self.potrace = PotraceBackend()
        self.llm = HybridLlmRouter(self.config)

    def get_status(self) -> dict[str, Any]:
        cairosvg_available = False
        try:
            import cairosvg  # type: ignore  # noqa: F401
            cairosvg_available = True
        except Exception:
            cairosvg_available = False

        return {
            "backends": {
                "vectorcraft": self.vectorcraft.status(),
                "vtracer": self.vtracer.status(),
                "potrace": self.potrace.status(),
            },
            "optimizer": {"scour": True, "pixel_renderer_cairosvg": cairosvg_available},
            "llm": {
                "local": self.llm.probe_local(),
                "frontier": self.llm.frontier_status(),
            },
            "default_auto_backend": (
                "vectorcraft"
                if self.vectorcraft.is_available()
                else ("vtracer" if self.vtracer.is_available() else "potrace")
            ),
        }

    def analyze(self, image_path: str | Path) -> dict[str, Any]:
        analysis = analyze_image_file(
            image_path,
            vectorcraft_available=self.vectorcraft.is_available(),
            potrace_available=self.potrace.is_available(),
        )
        return analysis.to_dict()

    def _select_backend(self, requested: str, recommended: str, allow_vectorcraft: bool = True) -> str:
        req = requested.strip().lower()
        if req == "auto":
            if allow_vectorcraft and self.vectorcraft.is_available():
                return "vectorcraft"
            if recommended == "potrace" and self.potrace.is_available():
                return "potrace"
            if self.vtracer.is_available():
                return "vtracer"
            if self.potrace.is_available():
                return "potrace"
            raise RuntimeError("No vectorization backend is available.")
        if req == "vectorcraft":
            if not self.vectorcraft.is_available():
                raise RuntimeError(
                    "Requested backend='vectorcraft', but vectorcraft-cli is not installed. "
                    "Use backend='auto' or install storytold/vectorcraft."
                )
            return "vectorcraft"
        if req == "vtracer":
            if not self.vtracer.is_available():
                raise RuntimeError("vtracer is not installed.")
            return "vtracer"
        if req == "potrace":
            if not self.potrace.is_available():
                raise RuntimeError("potrace is not installed.")
            return "potrace"
        raise ValueError(f"Unknown backend {requested!r}. Valid: auto, vectorcraft, vtracer, potrace")

    def _preprocess_image(self, src: Path, max_dimension: int | None, tmp_dir: Path) -> Path:
        with Image.open(src) as img:
            too_big = bool(max_dimension and max_dimension > 0 and max(img.size) > max_dimension)
            if not too_big and not needs_normalizing(img):
                return src
            ready = normalized(img) if needs_normalizing(img) else img.copy()
            if too_big:
                ready.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)
            out = tmp_dir / f"{src.stem}_prepared.png"
            ready.save(out, format="PNG")
            return out

    def _native_pixels(self, src: Path, grid: int, tmp_dir: Path) -> Path:
        with Image.open(src) as img:
            out = tmp_dir / f"{src.stem}_native.png"
            to_native_pixels(normalized(img), grid).save(out, format="PNG")
            return out

    def _undither(self, img_path: Path, tmp_dir: Path) -> Path:
        with Image.open(img_path) as img:
            out = tmp_dir / f"{img_path.stem}_smooth.png"
            undithered(img).save(out, format="PNG")
            return out

    def _enlarge(self, img_path: Path, tmp_dir: Path, soft_alpha: bool) -> Path | None:
        """A tiny image, enlarged so its thin strokes are several pixels wide, with every
        soft edge settled on one side or the other: crisp shapes in the artwork's colours."""
        with Image.open(img_path) as img:
            colours = artwork_colours(img)
            if not colours:
                return None  # a photo or texture: enlarging only adds weight
            k = max(2, TINY_WORK_SIDE // max(img.size))
            out = tmp_dir / f"{img_path.stem}_large.png"
            big = img.convert("RGBA").resize(
                (img.width * k, img.height * k), Image.Resampling.BICUBIC
            )
            palette = Image.new("P", (1, 1))
            flat = [v for c in colours for v in c]
            palette.putpalette(flat + flat[:3] * (256 - len(colours)))
            alpha = big.getchannel("A")
            if not soft_alpha:
                alpha = alpha.point(lambda a: 255 if a >= 128 else 0)
            big = big.convert("RGB").quantize(palette=palette, dither=Image.Dither.NONE).convert("RGBA")
            big.putalpha(alpha)
            big.save(out, format="PNG")
            return out

    def _posterize(self, img_path: Path, tmp_dir: Path, colors: int = POSTERIZE_COLORS) -> Path:
        """Copy of the image reduced to `colors` flat colours (alpha kept), no dithering."""
        with Image.open(img_path) as img:
            rgba = img.convert("RGBA")
            flat = rgba.convert("RGB").quantize(
                colors=colors, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE
            ).convert("RGBA")
            flat.putalpha(rgba.getchannel("A"))
            out = tmp_dir / f"{img_path.stem}_posterized.png"
            flat.save(out, format="PNG")
            return out

    def _trace_alpha_bands(
        self, img_path: Path, preset_name: str, overrides: dict[str, Any], tmp_dir: Path
    ):
        """Trace each band of alpha values separately with vtracer and stack the bands,
        lowest opacity first, each in a group at the band's mean opacity."""
        with Image.open(img_path) as img:
            rgba = img.convert("RGBA")
        alpha = rgba.getchannel("A")
        hist = alpha.histogram()
        parts: list[str] = []
        first = None
        for lo, hi in zip(ALPHA_BAND_EDGES[:-1], ALPHA_BAND_EDGES[1:]):
            count = sum(hist[lo:hi])
            if count < 4:
                continue
            mean = sum(v * hist[v] for v in range(lo, hi)) / count
            mask = alpha.point(lambda a, lo=lo, hi=hi: 255 if lo <= a < hi else 0, mode="L")
            band = rgba.copy()
            band.putalpha(mask)
            band_path = tmp_dir / f"{img_path.stem}_alpha{lo}.png"
            band.save(band_path, format="PNG")
            res = self.vtracer.convert(band_path, get_preset(preset_name).vtracer, overrides)
            first = first or res
            inner = re.sub(r"^.*?<svg\b[^>]*>", "", res.svg, count=1, flags=re.S)
            inner = inner.rsplit("</svg>", 1)[0]
            if hi >= 256:
                parts.append(inner)
            else:
                parts.append(f'<g opacity="{mean / 255:.3f}">{inner}</g>')
        if first is None:
            return None
        w, h = rgba.size
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" version="1.1" width="{w}" height="{h}" '
            f'viewBox="0 0 {w} {h}">' + "".join(parts) + "</svg>"
        )
        first.svg = svg
        first.notes.append(
            "Soft transparency (shadows, glows, see-through fills) was traced in "
            f"{len(parts)} opacity bands."
        )
        return first

    def _run_backend(self, backend_name: str, img_path: Path, preset_name: str, overrides: dict[str, Any] | None = None):
        preset = get_preset(preset_name)
        if backend_name == "vectorcraft":
            return self.vectorcraft.convert(img_path, preset.vectorcraft, overrides)
        if backend_name == "potrace":
            return self.potrace.convert(img_path, preset.potrace, overrides)
        return self.vtracer.convert(img_path, preset.vtracer, overrides)

    def convert(
        self,
        input_path: str | Path,
        output_path: str | Path | None = None,
        mode: str = "hybrid",
        preset: str = "auto",
        backend: str = "auto",
        optimize: bool = True,
        quality_threshold: float | None = None,
        max_dimension: int = 1024,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        mode_norm = mode.strip().lower()
        if mode_norm not in {"deterministic", "local", "hybrid", "frontier"}:
            raise ValueError(f"Unknown mode {mode!r}. Valid: deterministic, local, hybrid, frontier")

        src = Path(input_path).expanduser().resolve()
        if not src.is_file():
            raise FileNotFoundError(f"Input image not found: {src}")

        warnings: list[str] = []
        if output_path:
            out_svg = Path(output_path).expanduser().resolve()
        else:
            out_svg = src.with_suffix(".svg")
            if out_svg.exists():
                # It may be the original artwork: never replace a file nobody named.
                kept, out_svg = out_svg, src.with_suffix(".traced.svg")
                warnings.append(
                    f"{kept.name} already exists, so the result was written to {out_svg.name}. "
                    "Pass output_path to choose the file."
                )
        out_svg.parent.mkdir(parents=True, exist_ok=True)

        threshold = (
            float(quality_threshold)
            if quality_threshold is not None
            else self.config.hybrid_quality_threshold
        )

        analysis = analyze_image_file(
            src,
            vectorcraft_available=self.vectorcraft.is_available(),
            potrace_available=self.potrace.is_available(),
        )
        resolved_preset = analysis.recommended_preset if preset.strip().lower() == "auto" else preset.strip().lower()
        preset_obj = get_preset(resolved_preset)
        backend_is_auto = backend.strip().lower() == "auto"
        resolved_backend = self._select_backend(backend, analysis.recommended_backend)

        tiers_invoked: list[str] = ["deterministic"]
        llm_notes: list[dict[str, Any]] = []
        overrides: dict[str, Any] = {}

        # Model tuning only knows vtracer's parameters, so skip the calls (and any cost)
        # when another engine will do the tracing.
        # Pixel art is traced exactly at its native resolution; there is nothing to tune.
        tuning_applies = resolved_backend == "vtracer" and resolved_preset != "pixel"
        if resolved_preset == "pixel":
            pass
        elif mode_norm != "deterministic" and not tuning_applies:
            warnings.append(
                f"Model tuning skipped: it only tunes vtracer, and backend={resolved_backend}."
            )
        elif mode_norm in {"local", "hybrid"}:
            advice = self.llm.suggest_params("local", analysis, resolved_preset, preset_obj.vtracer)
            if advice.used:
                tiers_invoked.append("local")
                overrides.update(advice.recommended_overrides)
            else:
                warnings.append(f"Local model tuning did not run: {advice.error}")
            llm_notes.append(advice.to_dict())
        elif mode_norm == "frontier":
            advice = self.llm.suggest_params("frontier", analysis, resolved_preset, preset_obj.vtracer)
            if advice.used:
                tiers_invoked.append("frontier")
                overrides.update(advice.recommended_overrides)
            else:
                warnings.append(f"Frontier model tuning did not run: {advice.error}")
            llm_notes.append(advice.to_dict())

        with tempfile.TemporaryDirectory(prefix="vc-pre-") as tmp:
            pixel_native = (
                resolved_preset == "pixel"
                and resolved_backend == "vtracer"
                and analysis.pixel_grid > 1
            )
            if pixel_native:
                work_img = self._native_pixels(src, analysis.pixel_grid, Path(tmp))
            else:
                work_img = self._preprocess_image(src, max_dimension, Path(tmp))
            prepared: list[str] = []
            if analysis.dithered and resolved_preset != "pixel":
                work_img = self._undither(work_img, Path(tmp))
                prepared.append("Dithered shades were smoothed into flat tones before tracing.")
            if (
                resolved_backend == "vtracer"
                and resolved_preset != "pixel"
                and max(analysis.width, analysis.height) <= TINY_MAX_SIDE
            ):
                large = self._enlarge(
                    work_img, Path(tmp), analysis.soft_alpha >= SOFT_ALPHA_MIN_RATIO
                )
                if large is not None:
                    work_img = large
                    prepared.append("The image is tiny, so it was enlarged before tracing.")
            try:
                result = self._run_backend(resolved_backend, work_img, resolved_preset, overrides)
            except Exception as exc:
                if not (backend_is_auto and resolved_backend == "vectorcraft"):
                    raise
                # Same choice auto would make with VectorCraft absent.
                try:
                    fallback = self._select_backend(
                        "auto", analysis.recommended_backend, allow_vectorcraft=False
                    )
                except RuntimeError:
                    raise exc from None
                warnings.append(
                    f"VectorCraft failed ({exc}); fell back to {fallback}."
                )
                resolved_backend = fallback
                tuning_applies = False  # no model tuning was requested for this engine
                result = self._run_backend(resolved_backend, work_img, resolved_preset, {})

            banded = False
            if (
                resolved_backend == "vtracer"
                and resolved_preset != "pixel"
                and analysis.soft_alpha >= SOFT_ALPHA_MIN_RATIO
            ):
                bands = self._trace_alpha_bands(work_img, resolved_preset, overrides, Path(tmp))
                if bands is not None:
                    result, banded = bands, True

            if (
                not banded
                and resolved_backend == "vtracer"
                and resolved_preset != "pixel"
                and analysis.estimated_palette_colors >= GRADIENT_RETRY_MIN_PALETTE
                and count_fill_colors(result.svg) <= GRADIENT_RETRY_MAX_FILLS
            ):
                posterized = self._posterize(work_img, Path(tmp))
                retry = self._run_backend(resolved_backend, posterized, resolved_preset, overrides)
                if count_fill_colors(retry.svg) > count_fill_colors(result.svg):
                    retry.notes.append(
                        f"Smooth colour gradients traced to a single colour, so the image was "
                        f"traced again from a {POSTERIZE_COLORS}-colour copy (stepped bands)."
                    )
                    result = retry
            result.notes.extend(prepared)
            svg_text = set_intrinsic_size(result.svg, analysis.width, analysis.height)
            if resolved_preset == "pixel":
                svg_text = set_root_attribute(svg_text, "shape-rendering", "crispEdges")

            opt_info: dict[str, Any] | None = None
            if optimize:
                opt = optimize_svg_string(svg_text, digits=preset_obj.scour_digits)
                svg_text = opt.svg
                opt_info = opt.to_dict()

            quality = score_svg_quality(
                svg_text,
                max_recommended_paths=preset_obj.max_recommended_paths,
                source_image_path=work_img,
            )

            # Hybrid escalation: only call frontier if score < threshold AND frontier is configured.
            # Without a pixel comparison the score only counts paths, so a paid retry could only
            # "win" by dropping detail; and the frontier can only tune vtracer.
            escalated = False
            frontier_retry_kept = False
            below = mode_norm == "hybrid" and quality["score"] < threshold
            traced_nothing = quality.get("metrics", {}).get("shape_count", 1) == 0
            if below and (traced_nothing or resolved_preset == "pixel"):
                pass  # nothing to refine (blank, or pixel art traced cell by cell)
            elif below and quality.get("pixel_score") is None:
                detail = quality.get("pixel_error") or "install the 'render' extra and libcairo"
                warnings.append(
                    "Quality is below the threshold, but there is no pixel comparison "
                    f"({detail}), so frontier escalation was skipped."
                )
            elif below and not tuning_applies:
                warnings.append(
                    f"Quality is below the threshold, but frontier escalation only tunes vtracer "
                    f"and backend={resolved_backend}, so it was skipped."
                )
            elif below:
                advice = self.llm.critique_and_refine("frontier", analysis, quality, result.params_used)
                llm_notes.append(advice.to_dict())
                if not advice.used:
                    warnings.append(
                        f"Quality {quality['score']} is below the threshold {threshold}; "
                        f"frontier escalation did not run: {advice.error}"
                    )
                if advice.used and advice.recommended_overrides:
                    tiers_invoked.append("frontier")
                    escalated = True
                    retry_overrides = {**overrides, **advice.recommended_overrides}
                    retry_res = (
                        self._trace_alpha_bands(work_img, resolved_preset, retry_overrides, Path(tmp))
                        if banded
                        else None
                    ) or self._run_backend(resolved_backend, work_img, resolved_preset, retry_overrides)
                    retry_svg = set_intrinsic_size(retry_res.svg, analysis.width, analysis.height)
                    retry_opt_info = None
                    if optimize:
                        retry_opt = optimize_svg_string(retry_svg, digits=preset_obj.scour_digits)
                        retry_svg = retry_opt.svg
                        retry_opt_info = retry_opt.to_dict()
                    retry_quality = score_svg_quality(
                        retry_svg,
                        max_recommended_paths=preset_obj.max_recommended_paths,
                        source_image_path=work_img,
                    )
                    if retry_quality["score"] >= quality["score"]:
                        frontier_retry_kept = True
                        svg_text = retry_svg
                        opt_info = retry_opt_info
                        quality = retry_quality
                        result = retry_res

        out_svg.write_text(svg_text, encoding="utf-8")
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        final_metrics = inspect_svg(svg_text)
        if final_metrics.shape_count == 0:
            warnings.append(
                "The SVG has no vector shapes (blank or tiny image, or the engine traced nothing)."
            )
        elif _is_blank(src):
            # Newer vtracer draws a blank page as one full-size rectangle.
            warnings.append("The image is blank: one flat colour, so there was nothing to trace.")

        return {
            "ok": True,
            "input_path": str(src),
            "output_path": str(out_svg),
            "mode_requested": mode_norm,
            "tiers_invoked": tiers_invoked,
            "frontier_escalated": escalated,
            "frontier_retry_kept": frontier_retry_kept,
            "quality_threshold": threshold,
            "preset_used": resolved_preset,
            "backend_used": resolved_backend,
            "params_used": result.params_used,
            "notes": result.notes,
            "analysis": analysis.to_dict(),
            "optimization": opt_info,
            "quality": quality,
            "final_metrics": final_metrics.to_dict(),
            "llm_trace": llm_notes,
            "warnings": warnings,
            "elapsed_ms": elapsed_ms,
        }

    def batch_convert(
        self,
        input_dir: str | Path,
        output_dir: str | Path | None = None,
        mode: str = "hybrid",
        preset: str = "auto",
        backend: str = "auto",
        optimize: bool = True,
        recursive: bool = False,
    ) -> dict[str, Any]:
        in_dir = Path(input_dir).expanduser().resolve()
        if not in_dir.is_dir():
            raise NotADirectoryError(f"Input directory not found: {in_dir}")

        out_dir = Path(output_dir).expanduser().resolve() if output_dir else (in_dir / "svg_out")
        out_dir.mkdir(parents=True, exist_ok=True)

        iterator = in_dir.rglob("*") if recursive else in_dir.glob("*")
        files = sorted(
            p for p in iterator
            if p.is_file() and p.suffix.lower() in SUPPORTED_IMAGE_EXTS
        )

        results: list[dict[str, Any]] = []
        succeeded = 0
        failed = 0
        total_svg_bytes = 0

        targets = _batch_targets([f.relative_to(in_dir) for f in files])
        for f, target_rel in zip(files, targets):
            target = out_dir / target_rel
            try:
                res = self.convert(
                    input_path=f,
                    output_path=target,
                    mode=mode,
                    preset=preset,
                    backend=backend,
                    optimize=optimize,
                )
                succeeded += 1
                total_svg_bytes += res["final_metrics"]["bytes"]
                results.append({
                    "input": str(f),
                    "output": res["output_path"],
                    "ok": True,
                    "backend": res["backend_used"],
                    "preset": res["preset_used"],
                    "bytes": res["final_metrics"]["bytes"],
                    "path_count": res["final_metrics"]["path_count"],
                    "quality_score": res["quality"]["score"],
                    "warnings": res["warnings"],
                })
            except Exception as exc:
                failed += 1
                results.append({"input": str(f), "ok": False, "error": str(exc)})

        return {
            "input_dir": str(in_dir),
            "output_dir": str(out_dir),
            "total_files": len(files),
            "succeeded": succeeded,
            "failed": failed,
            "total_svg_bytes": total_svg_bytes,
            "results": results,
        }
