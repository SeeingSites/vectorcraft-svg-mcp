# vectorcraft-svg-mcp

A self-contained, bot-installable **MCP server** and **hybrid local/frontier image-to-SVG workflow** designed to drive [VectorCraft (`storytold/vectorcraft`)](https://github.com/storytold/vectorcraft) via its native `vectorcraft-cli mcp` stdio interface — with built-in local Rust/C vectorization engines (`vtracer` + `potrace` + `scour`) so the entire pipeline works out of the box at **$0 API cost**.

## What is VectorCraft?

[VectorCraft](https://github.com/storytold/vectorcraft) is an open-source, pure-Rust vector illustration editor (part of the ArtCraft suite) that ships a native Model Context Protocol server (`vectorcraft-cli mcp`) supporting:
- **Headless mode** (recommended for bots & CI): `vectorcraft-cli mcp --headless --automation-read-root <dir> --automation-write-root <dir>`
- **Open-window mode** (watches changes live in the desktop app): `vectorcraft-cli mcp`
- Built-in `command_run`, `command_batch`, `render_preview`, `imageTrace.*`, and `export` (`svg`, `svgz`, `pdf`, `png`) tools.

When `vectorcraft-cli` is installed on your machine (or pointed to via `VECTORCRAFT_CLI_PATH`), `vectorcraft-svg-mcp` bridges directly to `vectorcraft-cli mcp` over JSON-RPC 2.0 stdio. When `vectorcraft-cli` is not installed yet, `backend="auto"` seamlessly runs the built-in `vtracer` (full-color Rust spline vectorizer) or `potrace` (monochrome Bézier tracer) + `scour` SVG optimizer so you get clean SVGs immediately.

## Architecture: Hybrid Local + Optional Frontier Workflow

```text
Input Image (PNG / JPG / WebP / BMP / TIFF)
   │
   ▼
[1. analyze_image]  ──► Dimensions, alpha, palette colors, edge density
   │                    Recommends preset (logo/icon/illustration/photo),
   │                    backend (vectorcraft/vtracer/potrace), and tier
   ▼
[2. Parameter Tuning (optional)]
   ├── mode="deterministic": $0 (preset defaults only)
   ├── mode="local" / "hybrid": Ollama / OpenAI-compatible local LLM ($0)
   └── mode="frontier": Frontier API model (explicitly requested)
   ▼
[3. Vectorization + scour SVG Optimization]
   ├── vectorcraft-cli mcp --headless (if installed)
   ├── vtracer (built-in Rust color/binary spline engine)
   └── potrace (built-in monochrome Bézier engine)
   ▼
[4. Quality Gate (hybrid mode)]
   ├── score >= HYBRID_QUALITY_THRESHOLD (default 0.80) ──► Done ($0 frontier cost)
   └── score <  threshold AND FRONTIER_API_KEY set      ──► Escalate to frontier model,
                                                            re-trace with refined params
```

### Cost Guidance: Local vs. Frontier

| Mode | API Cost | When to Use |
|---|---|---|
| `deterministic` | **$0** | Logos, flat icons, monochrome badges, batch runs where speed and predictability matter. |
| `local` | **$0** | Illustrations or mixed assets when Ollama / vLLM / LM Studio is running locally (`LOCAL_LLM_BASE_URL`). |
| `hybrid` *(default)* | **$0 typical** | Best default: stays completely local unless quality drops below `HYBRID_QUALITY_THRESHOLD` *and* `FRONTIER_API_KEY` is configured. |
| `frontier` | Paid API | Only when you explicitly want frontier model parameter tuning/critique on complex artwork. |

## One-Command Auto-Install

```bash
chmod +x install.sh
./install.sh
```

For another bot or automation script, pass `--json` for pure machine-readable output on stdout (logs go to stderr):

```bash
./install.sh --json
```

`install.sh` is idempotent and non-interactive:
1. Creates `.venv` (using `uv` if available, otherwise `python3 -m venv`).
2. Installs `vectorcraft-svg-mcp` and all Python dependencies (`mcp`, `vtracer`, `pillow`, `scour`, `httpx`, `pydantic`).
3. Writes a ready-to-use `.mcp.json` with absolute paths.
4. Runs the real MCP stdio self-test (`python -m vectorcraft_svg_mcp.selftest`).

## MCP Tools Exposed (stdio transport)

| Tool | Purpose |
|---|---|
| `vectorcraft_status` | Checks `vectorcraft-cli` MCP probe, `vtracer`, `potrace`, `scour`, local LLM reachability, and frontier config status. |
| `analyze_image` | Inspects image stats and recommends preset, backend, and local-vs-frontier mode. |
| `convert_image_to_svg` | Full image-to-SVG pipeline with `mode`, `preset`, `backend`, `optimize`, `quality_threshold`, and `max_dimension`. |
| `optimize_svg` | Runs `scour` cleanup/simplification on an SVG file or string and reports byte/path reduction. |
| `batch_convert` | Converts a directory of images to SVGs with per-file and aggregate summary metrics. |

## Connecting Real `vectorcraft-cli` (Optional)

If you want to run `storytold/vectorcraft`'s full Rust engine behind the `vectorcraft` backend:
1. Install a VectorCraft release package or build from a checkout of `https://github.com/storytold/vectorcraft`:
   ```bash
   VECTORCRAFT_EMBED_FONTS=1 cargo install --path apps/vectorcraft-cli --locked
   ```
2. Either ensure `vectorcraft-cli` is on your `PATH` / `~/.cargo/bin/vectorcraft-cli`, or set:
   ```bash
   export VECTORCRAFT_CLI_PATH=/absolute/path/to/vectorcraft-cli
   export VECTORCRAFT_MODE=headless   # or open-window
   ```
3. Run `vectorcraft_status` — it will automatically detect `vectorcraft-cli`, probe its MCP `tools/list`, and switch `backend="auto"` to `vectorcraft`.

## CLI Usage

```bash
.venv/bin/vectorcraft-svg-cli status
.venv/bin/vectorcraft-svg-cli analyze path/to/logo.png
.venv/bin/vectorcraft-svg-cli convert path/to/logo.png -o out/logo.svg --mode hybrid --preset auto
.venv/bin/vectorcraft-svg-cli batch ./images -o ./svgs --mode deterministic
```

## Running Tests

```bash
.venv/bin/pytest -v
```
