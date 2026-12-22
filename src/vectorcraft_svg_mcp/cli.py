"""Command-line interface for direct local use or scripting."""

from __future__ import annotations

import argparse
import json
import sys

from .pipeline import VectorCraftPipeline


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vectorcraft-svg-cli")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show backend and LLM tier availability")

    p_an = sub.add_parser("analyze", help="Analyze an image and recommend preset/tier")
    p_an.add_argument("input_path")

    p_cv = sub.add_parser("convert", help="Convert an image to SVG")
    p_cv.add_argument("input_path")
    p_cv.add_argument("-o", "--output", dest="output_path", default=None)
    p_cv.add_argument("--mode", default="hybrid", choices=["deterministic", "local", "hybrid", "frontier"])
    p_cv.add_argument("--preset", default="auto", choices=["auto", "logo", "icon", "illustration", "photo", "pixel"])
    p_cv.add_argument("--backend", default="auto", choices=["auto", "vectorcraft", "vtracer", "potrace"])
    p_cv.add_argument("--no-optimize", action="store_true")

    p_bt = sub.add_parser("batch", help="Batch convert a directory of images")
    p_bt.add_argument("input_dir")
    p_bt.add_argument("-o", "--output-dir", default=None)
    p_bt.add_argument("--mode", default="hybrid")
    p_bt.add_argument("--preset", default="auto")
    p_bt.add_argument("--backend", default="auto")
    p_bt.add_argument("--recursive", action="store_true")

    args = parser.parse_args(argv)
    pipe = VectorCraftPipeline()

    if args.cmd == "status":
        print(json.dumps(pipe.get_status(), indent=2))
    elif args.cmd == "analyze":
        print(json.dumps(pipe.analyze(args.input_path), indent=2))
    elif args.cmd == "convert":
        print(
            json.dumps(
                pipe.convert(
                    input_path=args.input_path,
                    output_path=args.output_path,
                    mode=args.mode,
                    preset=args.preset,
                    backend=args.backend,
                    optimize=not args.no_optimize,
                ),
                indent=2,
            )
        )
    elif args.cmd == "batch":
        print(
            json.dumps(
                pipe.batch_convert(
                    input_dir=args.input_dir,
                    output_dir=args.output_dir,
                    mode=args.mode,
                    preset=args.preset,
                    backend=args.backend,
                    recursive=args.recursive,
                ),
                indent=2,
            )
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
