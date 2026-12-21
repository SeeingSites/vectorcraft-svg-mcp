"""MCP-to-MCP stdio client bridge for storytold/vectorcraft (vectorcraft-cli mcp).

Upstream repo: https://github.com/storytold/vectorcraft
Upstream MCP docs: https://raw.githubusercontent.com/storytold/vectorcraft/master/docs/mcp.md

Supports both:
- Headless mode (default for bots/CI):
    vectorcraft-cli mcp --headless --automation-read-root <read_dir> --automation-write-root <write_dir>
- Open-window mode (watches live VectorCraft desktop window when AI Integrations enabled):
    vectorcraft-cli mcp
"""

from __future__ import annotations

import json
import queue
import subprocess
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from PIL import Image

from .base import BackendResult, VectorizerBackend


class VectorCraftToolError(RuntimeError):
    """A VectorCraft tool call returned isError (bad params, refused path, failed command)."""


class _StdioMcpClient:
    """Minimal newline-delimited JSON-RPC 2.0 MCP client over stdio.

    Reads stdout and stderr on background threads so every request honors ``timeout`` and a
    chatty stderr can never fill its pipe and stall the child process.
    """

    def __init__(self, cmd: list[str], timeout: float = 30.0) -> None:
        self.cmd = cmd
        self.timeout = timeout
        self._proc: subprocess.Popen[str] | None = None
        self._next_id = 1
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._stderr_tail: list[str] = []

    def _pump_stdout(self) -> None:
        assert self._proc and self._proc.stdout
        for line in self._proc.stdout:
            self._lines.put(line)
        self._lines.put(None)  # EOF

    def _pump_stderr(self) -> None:
        assert self._proc and self._proc.stderr
        for line in self._proc.stderr:
            self._stderr_tail.append(line.rstrip())
            del self._stderr_tail[:-40]

    def __enter__(self) -> "_StdioMcpClient":
        self._proc = subprocess.Popen(
            self.cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        threading.Thread(target=self._pump_stdout, daemon=True).start()
        threading.Thread(target=self._pump_stderr, daemon=True).start()
        try:
            self.request(
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "vectorcraft-svg-mcp", "version": "0.1.0"},
                },
            )
            self.notify("notifications/initialized", {})
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._proc is not None:
            try:
                if self._proc.stdin:
                    self._proc.stdin.close()
                self._proc.terminate()
                self._proc.wait(timeout=3)
            except Exception:
                try:
                    self._proc.kill()
                    self._proc.wait(timeout=3)
                except Exception:
                    pass
            self._proc = None

    def _stderr_summary(self) -> str:
        return " | ".join(self._stderr_tail[-5:])

    def notify(self, method: str, params: dict[str, Any]) -> None:
        assert self._proc and self._proc.stdin
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        self._proc.stdin.write(json.dumps(payload) + "\n")
        self._proc.stdin.flush()

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        assert self._proc and self._proc.stdin
        req_id = self._next_id
        self._next_id += 1
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        try:
            self._proc.stdin.write(json.dumps(payload) + "\n")
            self._proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise RuntimeError(
                f"vectorcraft-cli mcp is not accepting input ({exc}). stderr={self._stderr_summary()}"
            ) from exc

        deadline = time.monotonic() + self.timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"vectorcraft-cli mcp did not answer {method} within {self.timeout:g}s. "
                    f"stderr={self._stderr_summary()}"
                )
            try:
                line = self._lines.get(timeout=remaining)
            except queue.Empty:
                continue
            if line is None:
                raise RuntimeError(
                    f"vectorcraft-cli mcp exited unexpectedly. stderr={self._stderr_summary()}"
                )
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"VectorCraft MCP error on {method}: {msg['error']}")
                return msg.get("result", {})

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = self.request("tools/call", {"name": name, "arguments": arguments})
        # Upstream reports command failures, refused paths and unknown parameters as an
        # ordinary result with isError=true, not as a JSON-RPC error.
        if result.get("isError"):
            raise VectorCraftToolError(
                f"VectorCraft {name} {arguments.get('id', '')} failed: {_result_text(result)}".replace("  ", " ")
            )
        return result


def _result_text(result: dict[str, Any]) -> str:
    chunks = [
        c.get("text", "")
        for c in result.get("content", [])
        if isinstance(c, dict) and c.get("type") == "text"
    ]
    return " ".join(t.strip() for t in chunks if t.strip())[:500] or "(no message)"


def _looks_like_param_error(message: str) -> bool:
    lowered = message.lower()
    return "unknown parameter" in lowered or "invalid parameters" in lowered


class VectorCraftMcpBackend(VectorizerBackend):
    name = "vectorcraft"

    def __init__(
        self,
        cli_path: str | None,
        mode: str = "headless",
        probe_timeout: float = 15.0,
        call_timeout: float = 60.0,
    ) -> None:
        self.cli_path = cli_path
        self.mode = mode
        self.probe_timeout = probe_timeout
        self.call_timeout = call_timeout

    def is_available(self) -> bool:
        return bool(self.cli_path and Path(self.cli_path).is_file())

    def _build_cmd(self, read_root: Path, write_root: Path) -> list[str]:
        assert self.cli_path
        if self.mode == "open-window":
            return [self.cli_path, "mcp"]
        return [
            self.cli_path,
            "mcp",
            "--headless",
            "--automation-read-root",
            str(read_root.resolve()),
            "--automation-write-root",
            str(write_root.resolve()),
        ]

    def status(self) -> dict[str, Any]:
        if not self.is_available():
            return {
                "available": False,
                "cli_path": self.cli_path,
                "mode": self.mode,
                "upstream": "https://github.com/storytold/vectorcraft",
                "install_hint": (
                    "Install VectorCraft release or build from source: "
                    "VECTORCRAFT_EMBED_FONTS=1 cargo install --path apps/vectorcraft-cli --locked"
                ),
            }

        info: dict[str, Any] = {
            "available": True,
            "cli_path": self.cli_path,
            "mode": self.mode,
            "upstream": "https://github.com/storytold/vectorcraft",
        }
        try:
            with tempfile.TemporaryDirectory(prefix="vc-probe-") as tmp:
                tmp_path = Path(tmp)
                with _StdioMcpClient(self._build_cmd(tmp_path, tmp_path), timeout=self.probe_timeout) as client:
                    tools_res = client.request("tools/list", {})
                    tool_names = [t.get("name") for t in tools_res.get("tools", [])]
                    info["mcp_probe_ok"] = True
                    info["mcp_tools_count"] = len(tool_names)
                    info["mcp_tools_sample"] = tool_names[:12]
        except Exception as exc:
            info["mcp_probe_ok"] = False
            info["mcp_probe_error"] = str(exc)
        return info

    def convert(
        self,
        image_path: Path,
        preset_params: dict[str, Any],
        overrides: dict[str, Any] | None = None,
    ) -> BackendResult:
        if not self.is_available():
            raise RuntimeError(
                "VectorCraft CLI (vectorcraft-cli) is not installed. "
                "Install storytold/vectorcraft or use backend='auto'/'vtracer'/'potrace'."
            )

        params = dict(preset_params)
        if overrides:
            params.update(overrides)

        with Image.open(image_path) as img:
            width, height = img.size

        with tempfile.TemporaryDirectory(prefix="vc-svg-") as tmp_out:
            out_dir = Path(tmp_out).resolve()
            read_dir = image_path.resolve().parent
            out_svg = out_dir / f"{image_path.stem}.svg"
            notes: list[str] = []

            with _StdioMcpClient(self._build_cmd(read_dir, out_dir), timeout=self.call_timeout) as client:
                # 1. Discover imageTrace commands in the connected VectorCraft engine
                trace_cmds_res = client.call_tool("command_list", {"filter": "imageTrace", "brief": True})
                listing = _result_text(trace_cmds_res)
                trace_cmd_id = self._pick_trace_command(trace_cmds_res)
                if not trace_cmd_id:
                    raise RuntimeError(
                        "This vectorcraft-cli lists no image trace command "
                        f"(command_list said: {listing[:200]})."
                    )
                notes.append(f"VectorCraft MCP connected ({self.mode}); trace command={trace_cmd_id}")

                # 2. Create document sized to source image, place raster, trace, expand, export SVG
                client.call_tool(
                    "command_run",
                    {"id": "file.new", "params": {"width": width, "height": height}},
                )
                client.call_tool(
                    "command_run",
                    {"id": "file.place", "params": {"path": str(image_path.resolve())}},
                )
                try:
                    client.call_tool("command_run", {"id": trace_cmd_id, "params": params})
                except VectorCraftToolError as exc:
                    if not params or not _looks_like_param_error(str(exc)):
                        raise
                    # Our preset names may not match this VectorCraft build's parameters.
                    # Trace with the engine's own defaults rather than failing outright.
                    notes.append(f"VectorCraft rejected preset params ({exc}); traced with its defaults.")
                    client.call_tool("command_run", {"id": trace_cmd_id, "params": {}})
                    params = {}

                # Expand so the exported SVG holds plain paths, if this build has the command
                if "imageTrace.expand" in listing:
                    try:
                        client.call_tool("command_run", {"id": "imageTrace.expand", "params": {}})
                    except VectorCraftToolError as exc:
                        notes.append(f"imageTrace.expand failed: {exc}")

                client.call_tool(
                    "export",
                    {"path": str(out_svg), "format": "svg"},
                )

            if not out_svg.is_file():
                raise RuntimeError("VectorCraft MCP export completed but no SVG file was written.")

            svg_text = out_svg.read_text(encoding="utf-8")
            _require_vector_output(svg_text)
            return BackendResult(
                backend=self.name,
                svg=svg_text,
                params_used=params,
                notes=notes,
            )

    @staticmethod
    def _pick_trace_command(tool_result: dict[str, Any]) -> str | None:
        text_chunks = [
            c.get("text", "")
            for c in tool_result.get("content", [])
            if isinstance(c, dict) and c.get("type") == "text"
        ]
        blob = "\n".join(text_chunks)
        for candidate in ("imageTrace.make", "imageTrace.trace", "object.imageTrace.make"):
            if candidate in blob:
                return candidate
        return None


def _require_vector_output(svg_text: str) -> None:
    """Refuse an export that is only the placed raster wrapped in an SVG."""
    try:
        root = ET.fromstring(svg_text)
    except ET.ParseError as exc:
        raise RuntimeError(f"VectorCraft exported invalid SVG: {exc}") from exc
    tags = {el.tag.split("}", 1)[-1] for el in root.iter()}
    shapes = tags & {"path", "rect", "circle", "ellipse", "polygon", "polyline", "line"}
    if not shapes:
        detail = "only an embedded raster image" if "image" in tags else "no vector shapes"
        raise RuntimeError(f"VectorCraft export contains {detail}; the trace did not produce paths.")
