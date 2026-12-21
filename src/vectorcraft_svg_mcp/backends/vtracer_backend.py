"""Built-in Rust-powered color/binary SVG vectorization backend using vtracer."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from .base import BackendResult, VectorizerBackend

try:
    import vtracer  # type: ignore
except ImportError:
    vtracer = None  # type: ignore


class VTracerBackend(VectorizerBackend):
    name = "vtracer"

    def is_available(self) -> bool:
        return vtracer is not None

    def status(self) -> dict[str, Any]:
        return {
            "available": self.is_available(),
            "version": getattr(vtracer, "__version__", None) if vtracer is not None else None,
            "engine": "vtracer (Rust spline/polygon vectorizer)",
            "supports_color": True,
        }

    def convert(
        self,
        image_path: Path,
        preset_params: dict[str, Any],
        overrides: dict[str, Any] | None = None,
    ) -> BackendResult:
        if vtracer is None:
            raise RuntimeError("vtracer is not installed. Run ./install.sh to install dependencies.")

        allowed_keys = {
            "colormode",
            "clustering",
            "hierarchical",
            "mode",
            "filter_speckle",
            "color_precision",
            "layer_difference",
            "corner_threshold",
            "length_threshold",
            "max_iterations",
            "splice_threshold",
            "path_precision",
            "max_colors",
        }
        params = {k: v for k, v in preset_params.items() if k in allowed_keys}
        if overrides:
            for k, v in overrides.items():
                if k in allowed_keys:
                    params[k] = v

        with tempfile.TemporaryDirectory(prefix="vtracer-svg-") as tmp:
            out_svg = Path(tmp) / f"{image_path.stem}.svg"
            if hasattr(vtracer, "convert_file") and hasattr(vtracer, "Config"):
                cfg_kwargs = dict(params)
                colormode = cfg_kwargs.pop("colormode", None)
                if "clustering" not in cfg_kwargs and colormode:
                    cfg_kwargs["clustering"] = "binary" if colormode == "binary" else "color-cluster"
                cfg = vtracer.Config(**cfg_kwargs)
                vtracer.convert_file(str(image_path), str(out_svg), config=cfg)
            else:
                legacy_kwargs = {k: v for k, v in params.items() if k not in {"clustering", "max_colors"}}
                vtracer.convert_image_to_svg_py(
                    str(image_path),
                    str(out_svg),
                    **legacy_kwargs,
                )
            svg_text = out_svg.read_text(encoding="utf-8")

        return BackendResult(
            backend=self.name,
            svg=svg_text,
            params_used=params,
            notes=["Vectorized locally with vtracer ($0 API cost)."],
        )
