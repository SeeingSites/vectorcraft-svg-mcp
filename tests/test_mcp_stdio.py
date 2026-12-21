"""Real MCP stdio client-server handshake and tool execution test."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image, ImageDraw

from conftest import server_env


def test_mcp_stdio_roundtrip(tmp_path: Path) -> None:
    src = tmp_path / "icon.png"
    out = tmp_path / "icon.svg"
    img = Image.new("RGBA", (192, 192), (10, 10, 11, 255))
    d = ImageDraw.Draw(img)
    d.ellipse((24, 24, 168, 168), fill=(198, 255, 0, 255))
    img.save(src, format="PNG")

    async def _run() -> None:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "vectorcraft_svg_mcp.server"],
            # The SDK passes only a minimal environment by default; pass the hermetic one
            # (no real local model, no frontier key) plus a non-default threshold.
            env=server_env(HYBRID_QUALITY_THRESHOLD="0.5"),
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                names = {t.name for t in tools.tools}
                assert {
                    "vectorcraft_status",
                    "analyze_image",
                    "convert_image_to_svg",
                    "optimize_svg",
                    "batch_convert",
                }.issubset(names)

                status_res = await session.call_tool("vectorcraft_status", {})
                status_json = json.loads(status_res.content[0].text)
                assert "backends" in status_json

                an_res = await session.call_tool("analyze_image", {"input_path": str(src)})
                an_json = json.loads(an_res.content[0].text)
                assert an_json["width"] == 192

                cv_res = await session.call_tool(
                    "convert_image_to_svg",
                    {
                        "input_path": str(src),
                        "output_path": str(out),
                        "mode": "hybrid",
                        "preset": "auto",
                        "backend": "auto",
                    },
                )
                cv_json = json.loads(cv_res.content[0].text)
                assert cv_json["ok"] is True
                assert out.is_file()
                assert cv_json["final_metrics"]["valid_xml"] is True
                # The server must honor HYBRID_QUALITY_THRESHOLD when the caller omits it.
                assert cv_json["quality_threshold"] == 0.5
                assert cv_json["frontier_escalated"] is False

                bad = await session.call_tool("analyze_image", {"input_path": str(tmp_path / "missing.png")})
                assert (getattr(bad, "is_error", None) or getattr(bad, "isError", None)) is True

    asyncio.run(_run())
