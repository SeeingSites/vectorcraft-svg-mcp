"""Self-test verifying real MCP stdio handshake + end-to-end image-to-SVG conversion."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image, ImageDraw


def _make_sample_png(path: Path) -> None:
    img = Image.new("RGBA", (256, 256), (10, 10, 11, 255))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((24, 24, 232, 232), radius=36, fill=(24, 24, 28, 255), outline=(198, 255, 0, 255), width=10)
    draw.ellipse((68, 68, 188, 188), fill=(198, 255, 0, 255))
    draw.ellipse((100, 100, 156, 156), fill=(10, 10, 11, 255))
    img.save(path, format="PNG")


async def run_selftest() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="vc-selftest-") as tmp:
        tmp_dir = Path(tmp)
        sample_png = tmp_dir / "sample_logo.png"
        out_svg = tmp_dir / "sample_logo.svg"
        _make_sample_png(sample_png)

        server_params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "vectorcraft_svg_mcp.server"],
        )

        async with stdio_client(server_params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools_resp = await session.list_tools()
                tool_names = sorted(t.name for t in tools_resp.tools)

                status_call = await session.call_tool("vectorcraft_status", {})
                status_data = json.loads(status_call.content[0].text)

                conv_call = await session.call_tool(
                    "convert_image_to_svg",
                    {
                        "input_path": str(sample_png),
                        "output_path": str(out_svg),
                        "mode": "deterministic",
                        "preset": "logo",
                        "backend": "auto",
                        "optimize": True,
                    },
                )
                conv_data = json.loads(conv_call.content[0].text)

                svg_exists = out_svg.is_file()
                svg_text = out_svg.read_text(encoding="utf-8") if svg_exists else ""
                valid_svg = svg_exists and "<svg" in svg_text and conv_data["final_metrics"]["valid_xml"]

                return {
                    "ok": bool(valid_svg and len(tool_names) >= 5),
                    "mcp_tools": tool_names,
                    "default_auto_backend": status_data["default_auto_backend"],
                    "vectorcraft_cli_available": status_data["backends"]["vectorcraft"]["available"],
                    "vtracer_available": status_data["backends"]["vtracer"]["available"],
                    "potrace_available": status_data["backends"]["potrace"]["available"],
                    "sample_conversion": {
                        "backend_used": conv_data["backend_used"],
                        "preset_used": conv_data["preset_used"],
                        "bytes": conv_data["final_metrics"]["bytes"],
                        "path_count": conv_data["final_metrics"]["path_count"],
                        "quality_score": conv_data["quality"]["score"],
                        "elapsed_ms": conv_data["elapsed_ms"],
                    },
                }


def main() -> int:
    report = asyncio.run(run_selftest())
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
