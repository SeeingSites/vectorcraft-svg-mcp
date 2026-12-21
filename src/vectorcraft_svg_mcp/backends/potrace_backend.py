"""Built-in monochrome Bézier SVG vectorization backend using potrace."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image

from .base import BackendResult, VectorizerBackend


class PotraceBackend(VectorizerBackend):
    name = "potrace"

    def __init__(self) -> None:
        self.binary = shutil.which("potrace")

    def is_available(self) -> bool:
        return bool(self.binary)

    def status(self) -> dict[str, Any]:
        return {
            "available": self.is_available(),
            "binary": self.binary,
            "engine": "potrace (monochrome Bézier curve tracer)",
            "supports_color": False,
        }

    def convert(
        self,
        image_path: Path,
        preset_params: dict[str, Any],
        overrides: dict[str, Any] | None = None,
    ) -> BackendResult:
        if not self.binary:
            raise RuntimeError("potrace binary not found on PATH.")

        params = {
            "turdsize": int(preset_params.get("turdsize", 4)),
            "alphamax": float(preset_params.get("alphamax", 1.0)),
            "opttolerance": float(preset_params.get("opttolerance", 0.25)),
        }
        if overrides:
            for k in ("turdsize", "alphamax", "opttolerance"):
                if k in overrides:
                    params[k] = overrides[k]

        with tempfile.TemporaryDirectory(prefix="potrace-svg-") as tmp:
            tmp_dir = Path(tmp)
            pbm_path = tmp_dir / "input.bmp"
            out_svg = tmp_dir / f"{image_path.stem}.svg"

            # Composite transparent background onto white and threshold to 1-bit BMP for potrace
            with Image.open(image_path) as raw:
                rgba = raw.convert("RGBA")
                bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                composited = Image.alpha_composite(bg, rgba).convert("L")
                bw = composited.point(lambda p: 0 if p < 160 else 255, mode="1")
                bw.save(pbm_path, format="BMP")

            cmd = [
                self.binary,
                str(pbm_path),
                "-s",
                "-o",
                str(out_svg),
                "-t",
                str(params["turdsize"]),
                "-a",
                str(params["alphamax"]),
                "-O",
                str(params["opttolerance"]),
            ]
            subprocess.run(cmd, check=True, capture_output=True, text=True)
            svg_text = out_svg.read_text(encoding="utf-8")

        return BackendResult(
            backend=self.name,
            svg=svg_text,
            params_used=params,
            notes=["Vectorized locally with potrace monochrome tracer ($0 API cost)."],
        )
