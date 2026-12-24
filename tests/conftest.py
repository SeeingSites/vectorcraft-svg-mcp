"""Keep tests hermetic: never reach a real local model, a paid frontier API, or a real
vectorcraft-cli that happens to be installed on the machine running the tests."""

from __future__ import annotations

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Iterator

import pytest

# Port 9 (discard) refuses connections immediately on loopback.
UNREACHABLE_LLM = "http://127.0.0.1:9/v1"

HERMETIC_ENV = {
    "LOCAL_LLM_BASE_URL": UNREACHABLE_LLM,
    "FRONTIER_LLM_BASE_URL": UNREACHABLE_LLM,
    "FRONTIER_API_KEY": "",
    "VECTORCRAFT_CLI_PATH": "/nonexistent/vectorcraft-cli",
    "PATH": os.environ.get("PATH", ""),
}


@pytest.fixture(autouse=True)
def hermetic_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in HERMETIC_ENV.items():
        monkeypatch.setenv(key, value)
    # Hide a real vectorcraft-cli from discovery unless a test opts in.
    monkeypatch.setattr(
        "vectorcraft_svg_mcp.config.discover_vectorcraft_cli",
        lambda: None,
        raising=True,
    )


def server_env(**extra: str) -> dict[str, str]:
    """Environment for spawning the MCP server subprocess in tests."""
    env = dict(os.environ)
    env.update(HERMETIC_ENV)
    env.update(extra)
    return env


class FakeLlm:
    """OpenAI-compatible fake: records each request, answers with a fixed reply."""

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls: list[dict[str, Any]] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _send(self, payload: dict[str, Any]) -> None:
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                self._send({"data": [{"id": "fake-model"}]})

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length) or b"{}")
                fake.calls.append(
                    {
                        "model": body.get("model"),
                        "auth": self.headers.get("Authorization"),
                        "text": json.dumps(body.get("messages")),
                    }
                )
                self._send({"choices": [{"message": {"content": fake.reply}}]})

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake_llm_factory() -> Iterator[Any]:
    made: list[FakeLlm] = []

    def make(reply: str) -> FakeLlm:
        f = FakeLlm(reply)
        made.append(f)
        return f

    yield make
    for f in made:
        f.close()


FAKE_VECTORCRAFT = r'''
import json, sys
# Behaviour switch via argv[0]'s sibling file "behaviour": "param_error_raster" | "ok" | "no_trace"
from pathlib import Path
behaviour = (Path(sys.argv[0]).parent / "behaviour").read_text().strip()
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    if "id" not in msg:
        continue
    method, res = msg["method"], {}
    if method == "initialize":
        res = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
               "serverInfo": {"name": "fake-vectorcraft", "version": "0"}}
    elif method == "tools/list":
        res = {"tools": [{"name": "command_run"}, {"name": "command_list"}, {"name": "export"}]}
    elif method == "tools/call":
        name, args = msg["params"]["name"], msg["params"]["arguments"]
        if name == "command_list":
            text = "file.new\nfile.place" if behaviour == "no_trace" else "file.new\nfile.place\nimageTrace.make\nimageTrace.expand"
            res = {"content": [{"type": "text", "text": text}]}
        elif name == "command_run" and args["id"] == "imageTrace.make" and args.get("params"):
            res = {"isError": True, "content": [{"type": "text",
                   "text": "invalid parameters for imageTrace.make: unknown parameter `colors`"}]}
        elif name == "export":
            if behaviour == "ok":
                svg = '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><path d="M0 0H10V10Z"/></svg>'
            else:
                svg = '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><image href="a.png" width="10" height="10"/></svg>'
            Path(args["path"]).write_text(svg)
            res = {"content": [{"type": "text", "text": "exported"}]}
        else:
            res = {"content": [{"type": "text", "text": "ok"}]}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": res}), flush=True)
'''


@pytest.fixture
def fake_vectorcraft(tmp_path: Path) -> Any:
    def make(behaviour: str) -> Path:
        d = tmp_path / f"fake-vc-{behaviour}"
        d.mkdir()
        (d / "behaviour").write_text(behaviour)
        cli = d / "vectorcraft-cli"
        cli.write_text(f"#!{sys.executable}\n{FAKE_VECTORCRAFT}")
        cli.chmod(0o755)
        return cli

    return make
