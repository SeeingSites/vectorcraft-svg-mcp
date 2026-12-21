"""End-to-end hybrid image-to-SVG conversion pipeline."""

from __future__ import annotations

import tempfile
import time
from pathlib import Path
from typing import Any

from PIL import Image

from .analyze import analyze_image_file
from .backends import PotraceBackend, VectorCraftMcpBackend, VTracerBackend
from .config import RuntimeConfig
from .llm_router import HybridLlmRouter
from .optimizer import inspect_svg, optimize_svg_string, score_svg_quality
from .presets import get_preset

SUPPORTED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}


class VectorCraftPipeline:
    def __init__(self, config: RuntimeConfig | None = None) -> None:
        self.config = config or RuntimeConfig.from_env()
        self.vectorcraft = VectorCraftMcpBackend(
            cli_path=self.config.vectorcraft_cli_path,
            mode=self.config.vectorcraft_mode,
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

    def _select_backend(self, requested: str, recommended: str) -> str:
        req = requested.strip().lower()
        if req == "auto":
            if self.vectorcraft.is_available():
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
        if not max_dimension or max_dimension <= 0:
            return src
        with Image.open(src) as img:
            if max(img.size) <= max_dimension:
                return src
            resized = img.copy()
            resized.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)
            out = tmp_dir / f"{src.stem}_resized.png"
            resized.save(out, format="PNG")
            return out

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

        out_svg = (
            Path(output_path).expanduser().resolve()
            if output_path
            else src.with_suffix(".svg")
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
        resolved_backend = self._select_backend(backend, analysis.recommended_backend)

        tiers_invoked: list[str] = ["deterministic"]
        llm_notes: list[dict[str, Any]] = []
        overrides: dict[str, Any] = {}

        # Optional pre-trace parameter tuning from local or frontier LLM
        if mode_norm in {"local", "hybrid"}:
            advice = self.llm.suggest_params("local", analysis, resolved_preset, preset_obj.vtracer)
            if advice.used:
                tiers_invoked.append("local")
                overrides.update(advice.recommended_overrides)
            llm_notes.append(advice.to_dict())
        elif mode_norm == "frontier":
            advice = self.llm.suggest_params("frontier", analysis, resolved_preset, preset_obj.vtracer)
            if advice.used:
                tiers_invoked.append("frontier")
                overrides.update(advice.recommended_overrides)
            llm_notes.append(advice.to_dict())

        with tempfile.TemporaryDirectory(prefix="vc-pre-") as tmp:
            work_img = self._preprocess_image(src, max_dimension, Path(tmp))
            result = self._run_backend(resolved_backend, work_img, resolved_preset, overrides)
            svg_text = result.svg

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

            # Hybrid escalation: only call frontier if score < threshold AND frontier is configured
            escalated = False
            if mode_norm == "hybrid" and quality["score"] < threshold:
                advice = self.llm.critique_and_refine("frontier", analysis, quality, result.params_used)
                llm_notes.append(advice.to_dict())
                if advice.used and advice.recommended_overrides:
                    tiers_invoked.append("frontier")
                    escalated = True
                    retry_res = self._run_backend(
                        resolved_backend, work_img, resolved_preset, advice.recommended_overrides
                    )
                    retry_svg = retry_res.svg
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
                        svg_text = retry_svg
                        opt_info = retry_opt_info
                        quality = retry_quality
                        result = retry_res

        out_svg.write_text(svg_text, encoding="utf-8")
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        final_metrics = inspect_svg(svg_text)

        return {
            "ok": True,
            "input_path": str(src),
            "output_path": str(out_svg),
            "mode_requested": mode_norm,
            "tiers_invoked": tiers_invoked,
            "frontier_escalated": escalated,
            "preset_used": resolved_preset,
            "backend_used": resolved_backend,
            "params_used": result.params_used,
            "notes": result.notes,
            "analysis": analysis.to_dict(),
            "optimization": opt_info,
            "quality": quality,
            "final_metrics": final_metrics.to_dict(),
            "llm_trace": llm_notes,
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

        for f in files:
            rel = f.relative_to(in_dir)
            target = (out_dir / rel).with_suffix(".svg")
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
