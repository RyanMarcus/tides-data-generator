from __future__ import annotations

import argparse
from pathlib import Path

from tides_data_gen.config import load_settings
from tides_data_gen.llm import LLM
from tides_data_gen.pipeline import Pipeline, PipelineOptions
from tides_data_gen.task_io import load_task


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tides-data-gen")
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser("run", help="Run the full TIDES generation pipeline")
    run_parser.add_argument(
        "task_path",
        type=Path,
        help="Directory containing task.md with optional organizations/, or a path to task.md",
    )
    run_parser.add_argument(
        "--output",
        type=Path,
        default=Path("artifacts") / "latest",
        help="Directory for generated artifacts",
    )
    run_parser.add_argument("--scale-factor", type=int, default=100)
    run_parser.add_argument("--seed", type=int, default=13)
    run_parser.add_argument("--model", type=str, default="gpt-5.4")
    run_parser.add_argument("--force", action="store_true")
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    if args.command == "run":
        task_path = args.task_path.resolve()
        repo_root = Path.cwd()
        settings = load_settings(repo_root, model=args.model)
        task = load_task(task_path)
        pipeline = Pipeline(LLM(settings))
        pipeline.run(
            task,
            PipelineOptions(
                output_dir=args.output.resolve(),
                scale_factor=args.scale_factor,
                seed=args.seed,
                force=args.force,
            ),
        )


if __name__ == "__main__":
    main()
