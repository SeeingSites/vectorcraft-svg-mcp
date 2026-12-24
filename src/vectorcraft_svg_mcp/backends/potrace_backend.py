"""Built-in monochrome Bézier SVG vectorization backend using potrace."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image, ImageStat

from ..analyze import INK_THRESHOLD, single_ink_colour

from .base import BackendResult, VectorizerBackend


def _ink_mask(rgba: Image.Image) -> tuple[Image.Image, str]:
    """1-bit image for potrace (black = ink) and the fill colour to draw the ink in.

    Single-colour art on transparency is traced from its alpha channel, so white or light
    artwork is not lost against the white it would otherwise be flattened onto, and is
    filled with its own colour. Anything else is flattened onto white and thresholded, and
    drawn in the colour of its darkest tenth: solid ink, not its soft edges."""
    ink = single_ink_colour(rgba)
    if ink is not None:
        return rgba.getchannel("A").point(lambda a: 0 if a >= 128 else 255, mode="1"), ink
    bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    flat = Image.alpha_composite(bg, rgba).convert("RGB")
    gray = flat.convert("L")
    mask = gray.point(lambda p: 0 if p < INK_THRESHOLD else 255, mode="1")
    hist = gray.histogram()[:INK_THRESHOLD]
    dark = seen = 0
    while dark < INK_THRESHOLD and seen < sum(hist) / 10:
        seen += hist[dark]
        dark += 1
    if dark <= 24:  # black, give or take JPEG noise
        return mask, "#000000"
    solid = gray.point(lambda p: 255 if p < dark + 8 else 0, mode="L")
    rgb = ImageStat.Stat(flat, mask=solid).median
    return mask, "#{:02x}{:02x}{:02x}".format(*(int(c) for c in rgb))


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

            with Image.open(image_path) as raw:
                bw, fill = _ink_mask(raw.convert("RGBA"))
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
            if fill != "#000000":
                svg_text = re.sub(r'fill="#000000"', f'fill="{fill}"', svg_text)

        return BackendResult(
            backend=self.name,
            svg=svg_text,
            params_used=params,
            notes=["Vectorized locally with potrace monochrome tracer ($0 API cost)."],
        )
