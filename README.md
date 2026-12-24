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
   │                    Recommends preset (logo/icon/illustration/photo/pixel),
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
   └── score <  threshold AND FRONTIER_API_KEY set
       AND a pixel comparison was possible AND backend is vtracer
                                                       ──► Escalate to frontier model,
                                                            re-trace with refined params
```

### How the pieces behave

- **Quality score.** With the `render` extra (cairosvg + the system libcairo), the SVG is rendered and compared with the source at the source's aspect ratio (up to 512 px), both flattened onto white; the pixel score is the lower of luminance SSIM (catches lost text and detail) and mean colour difference (catches flattened gradients). Without it, the score only looks at path count, so hybrid mode **never escalates to a paid model on a structural-only score** (a retry could only "win" by dropping detail); the result's `warnings` says so.
- **Model tuning** (local, hybrid, frontier) only adjusts vtracer, so it is skipped when the backend is potrace or VectorCraft. A model may only change `filter_speckle`, `color_precision`, `layer_difference`, `corner_threshold` and `path_precision`; anything else, and any out-of-range or non-numeric value, is dropped or clamped (see `sanitizer_notes` in `llm_trace`).
- **VectorCraft bridge.** Upstream reports failures as `isError` tool results; the bridge treats them as errors, retries the trace with the engine's defaults if VectorCraft rejects the preset parameters, and refuses an export that holds only the embedded raster. With `backend="auto"`, a VectorCraft failure falls back to vtracer with a warning. Every call has a timeout (`VECTORCRAFT_TIMEOUT_SECONDS`, default 120).
- **Output files.** Without `output_path`, `logo.png` becomes `logo.svg` next to it; if that file already exists it is left alone and the result goes to `logo.traced.svg`, with a warning. In a batch, `logo.png` and `logo.jpg` become `logo-png.svg` and `logo-jpg.svg`.
- **Privacy.** Models get image statistics only: never the picture, its name or its path.
- **Warnings.** Every conversion returns a `warnings` list (blank output, skipped escalation, fallback). Check it.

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
2. Installs `vectorcraft-svg-mcp` and all Python dependencies (`mcp`, `vtracer`, `pillow`, `scour`, `httpx`, `pydantic`, plus `cairosvg` for pixel-based quality scores).
3. Writes a ready-to-use `.mcp.json` with absolute paths.
4. Runs the real MCP stdio self-test (`python -m vectorcraft_svg_mcp.selftest`).

With `--json`, stdout is always one JSON object, including `{"ok": false, "error": ...}` when a step fails, and the script exits non-zero if the self-test fails.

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

## Round-trip accuracy benchmark

`benchmarks/roundtrip.py` traces images to SVG, renders each SVG back to pixels and compares it with the original (SSIM, PSNR, CIE76 colour difference, edge F1, size, time). It uses a built-in synthetic set, or your own images with `--images DIR`.

```bash
.venv/bin/pip install -e ".[bench]"
.venv/bin/python benchmarks/roundtrip.py --backends vtracer,potrace
.venv/bin/python benchmarks/roundtrip.py --images ./my-logos --modes deterministic,local
```

CI runs it with `--min-ssim 0.7` as a regression gate. potrace is monochrome, so use it only for single-colour art, where it matches vtracer with far fewer paths.

[benchmarks/README.md](benchmarks/README.md) has results on 193 real and generated images by image type, and what each kind of image loses.

## Running Tests

```bash
.venv/bin/pytest -v
```

Tests are hermetic: they never call a real local model, a frontier API or an installed `vectorcraft-cli` (fakes stand in for all three). CI runs them on Python 3.11 with the oldest supported `mcp` and `vtracer`, and on 3.12 and 3.13 with the newest, plus `install.sh --json`.
