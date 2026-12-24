"""Stdio MCP server exposing VectorCraft + hybrid local/frontier image-to-SVG tools."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import anyio

try:
    from mcp.server.mcpserver import MCPServer as _McpServerClass
except ImportError:
    from mcp.server.fastmcp import FastMCP as _McpServerClass  # type: ignore[no-redef]

from .optimizer import optimize_svg_string
from .pipeline import VectorCraftPipeline

mcp = _McpServerClass(
    "vectorcraft-svg-mcp",
    instructions=(
        "Converts raster images to clean, optimized SVGs using storytold/vectorcraft's "
        "MCP server (when installed) or built-in local vtracer/potrace engines, with a "
        "hybrid local-LLM + optional frontier-LLM escalation workflow."
    ),
)

_pipeline = VectorCraftPipeline()


async def _in_thread(fn: Any, *args: Any, **kwargs: Any) -> Any:
    """Run blocking tracing/HTTP work off the event loop so the server keeps answering
    pings and cancellations during long conversions and batches."""
    return await anyio.to_thread.run_sync(lambda: fn(*args, **kwargs))


@mcp.tool()
async def vectorcraft_status() -> str:
    """Check VectorCraft CLI/MCP availability, local vectorizers (vtracer, potrace),
    SVG optimizer (scour), local Ollama/OpenAI-compatible endpoint, and frontier config."""
    return json.dumps(await _in_thread(_pipeline.get_status), indent=2)


@mcp.tool()
async def analyze_image(input_path: str) -> str:
    """Inspect an image's dimensions, transparency, color count, and edge density,
    and recommend tracing preset, backend, and whether deterministic/local suffices vs frontier."""
    return json.dumps(await _in_thread(_pipeline.analyze, input_path), indent=2)


@mcp.tool()
async def convert_image_to_svg(
    input_path: str,
    output_path: str = "",
    mode: str = "hybrid",
    preset: str = "auto",
    backend: str = "auto",
    optimize: bool = True,
    quality_threshold: float | None = None,
    max_dimension: int = 1024,
) -> str:
    """Convert a raster image (PNG/JPG/WebP/BMP/TIFF) to an optimized SVG.

    Args:
        input_path: Absolute or relative path to the input raster image.
        output_path: Optional output .svg path (defaults to input stem + .svg, or .traced.svg
            when that file already exists).
        mode: Workflow tier: 'deterministic' ($0), 'local' (local LLM tuning, $0),
              'hybrid' (local first, frontier only if quality < threshold), or 'frontier'.
        preset: Tracing preset: 'auto' | 'logo' | 'icon' | 'illustration' | 'photo' | 'pixel'.
        backend: Engine: 'auto' | 'vectorcraft' | 'vtracer' | 'potrace'.
        optimize: Run scour SVG optimization after vectorization (default True).
        quality_threshold: Minimum 0..1 quality score before hybrid escalates to frontier
            (defaults to HYBRID_QUALITY_THRESHOLD, 0.80 if unset).
        max_dimension: Resize largest dimension to this cap before tracing (0 to disable).
    """
    res = await _in_thread(
        _pipeline.convert,
        input_path=input_path,
        output_path=output_path or None,
        mode=mode,
        preset=preset,
        backend=backend,
        optimize=optimize,
        quality_threshold=quality_threshold,
        max_dimension=max_dimension,
    )
    return json.dumps(res, indent=2)


@mcp.tool()
async def optimize_svg(
    input_path: str = "",
    svg_content: str = "",
    output_path: str = "",
    digits: int = 3,
) -> str:
    """Optimize an SVG file or raw SVG string with scour and report byte/path reduction.

    digits is the number of decimal places kept for coordinates (default 3).
    Provide either input_path or svg_content. If output_path is omitted and input_path
    is provided, writes to <stem>.opt.svg alongside the input file.
    """
    if input_path:
        src = Path(input_path).expanduser().resolve()
        if not src.is_file():
            raise FileNotFoundError(f"SVG file not found: {src}")
        raw_svg = src.read_text(encoding="utf-8")
        target = Path(output_path).expanduser().resolve() if output_path else src.with_suffix(".opt.svg")
    elif svg_content:
        raw_svg = svg_content
        target = Path(output_path).expanduser().resolve() if output_path else None
    else:
        raise ValueError("Provide either input_path or svg_content.")

    opt = await _in_thread(optimize_svg_string, raw_svg, digits=digits)
    payload: dict[str, Any] = opt.to_dict()
    if target is not None:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(opt.svg, encoding="utf-8")
        payload["output_path"] = str(target)
    else:
        payload["svg"] = opt.svg
    return json.dumps(payload, indent=2)


@mcp.tool()
async def batch_convert(
    input_dir: str,
    output_dir: str = "",
    mode: str = "hybrid",
    preset: str = "auto",
    backend: str = "auto",
    optimize: bool = True,
    recursive: bool = False,
) -> str:
    """Batch-convert all supported raster images in a directory to SVGs and return a summary report.

    Images that differ only by type (logo.png, logo.jpg) become logo-png.svg and logo-jpg.svg."""
    res = await _in_thread(
        _pipeline.batch_convert,
        input_dir=input_dir,
        output_dir=output_dir or None,
        mode=mode,
        preset=preset,
        backend=backend,
        optimize=optimize,
        recursive=recursive,
    )
    return json.dumps(res, indent=2)


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
