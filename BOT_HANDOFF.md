# Bot Handoff Guide (`vectorcraft-svg-mcp`)

This document gives another AI agent / bot the exact deterministic steps to clone/open this repo, auto-install it, register the MCP server, and call its tools without human intervention.

## 1. Non-Interactive Install & Machine-Readable Discovery

Run from the repository root:

```bash
./install.sh --json
```

Stdout returns strict JSON (all progress logs go to stderr):

```json
{
  "ok": true,
  "repo_dir": "/workspace/vectorcraft-svg-mcp",
  "venv_python": "/workspace/vectorcraft-svg-mcp/.venv/bin/python",
  "server_command": "/workspace/vectorcraft-svg-mcp/.venv/bin/vectorcraft-svg-mcp",
  "mcp_json_path": "/workspace/vectorcraft-svg-mcp/.mcp.json",
  "mcp_config": { "mcpServers": { "vectorcraft-svg": { ... } } },
  "claude_code_add_cmd": "claude mcp add vectorcraft-svg -- /workspace/vectorcraft-svg-mcp/.venv/bin/vectorcraft-svg-mcp",
  "selftest_passed": true,
  "selftest": { ... }
}
```

## 2. Register the MCP Server

- **Project-local MCP clients (Cursor / Claude Code / generic MCP)**: Use the generated `.mcp.json` directly, or merge `mcp_config.mcpServers["vectorcraft-svg"]` into your client's `mcpServers` config.
- **Claude Code CLI**: Run the `claude_code_add_cmd` string returned by `./install.sh --json`.
- **Direct stdio spawn**:
  - Command: `<repo_dir>/.venv/bin/vectorcraft-svg-mcp` (or `<repo_dir>/.venv/bin/python -m vectorcraft_svg_mcp.server`)
  - Transport: standard MCP stdio (newline-delimited JSON-RPC 2.0)

## 3. Recommended Bot Call Sequence

1. Call `vectorcraft_status` with `{}` to inspect which backends (`vectorcraft`, `vtracer`, `potrace`) and LLM tiers (`local`, `frontier`) are active.
2. Call `analyze_image` with `{"input_path": "/abs/path/to/image.png"}` to get the recommended `preset`, `backend`, and `mode`.
3. Call `convert_image_to_svg` with:
   ```json
   {
     "input_path": "/abs/path/to/image.png",
     "output_path": "/abs/path/to/image.svg",
     "mode": "hybrid",
     "preset": "auto",
     "backend": "auto",
     "optimize": true
   }
   ```
   Read `warnings` in the result: it reports blank output, skipped escalation and VectorCraft fallbacks.
4. For folders of assets, call `batch_convert` with `{"input_dir": "...", "output_dir": "...", "mode": "deterministic"}`.

## 4. Environment Variables (Optional)

| Variable | Default | Purpose |
|---|---|---|
| `VECTORCRAFT_CLI_PATH` | auto-discovered | Absolute path to `storytold/vectorcraft`'s `vectorcraft-cli` binary |
| `VECTORCRAFT_MODE` | `headless` | `headless` (confined automation roots) or `open-window` |
| `LOCAL_LLM_BASE_URL` | `http://localhost:11434/v1` | Local Ollama / vLLM / LM Studio OpenAI-compatible endpoint ($0) |
| `LOCAL_LLM_MODEL` | `qwen2.5-vl:7b` | Local model name for parameter tuning / critique |
| `FRONTIER_LLM_BASE_URL` | `https://api.openai.com/v1` | Optional frontier OpenAI-compatible endpoint |
| `FRONTIER_LLM_MODEL` | `gpt-4.1-mini` | Optional frontier model |
| `FRONTIER_API_KEY` | *(unset)* | Leave unset to guarantee **$0 frontier API spend** |
| `HYBRID_QUALITY_THRESHOLD` | `0.80` | Quality score threshold below which `hybrid` escalates to frontier (only when a pixel comparison is available) |
| `LLM_TIMEOUT_SECONDS` | `30` | Timeout for each local or frontier model call |
| `VECTORCRAFT_TIMEOUT_SECONDS` | `120` | Timeout for each `vectorcraft-cli mcp` request |

## 5. Verification Commands

```bash
# Re-run MCP stdio self-test
.venv/bin/python -m vectorcraft_svg_mcp.selftest

# Run full pytest suite (pipeline + MCP stdio client-server handshake)
.venv/bin/pytest -v
```
