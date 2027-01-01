"""Run a small explicit benchmark against a Hugging Face Inference Router model."""
from __future__ import annotations
import argparse
import json
import os
import sys
from pathlib import Path
from providers.model_evaluation import (
    EvaluationError,
    HuggingFaceChatClient,
    evaluate_model,
    validate_cases,
    validate_system_prompt,
)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Evaluate a Hugging Face model on a local JSON benchmark.")
    parser.add_argument("--model", required=True, help="Exact organization/model identifier")
    parser.add_argument("--benchmark", required=True, help="Path to a local JSON benchmark file")
    parser.add_argument("--limit", type=int, default=5, help="Maximum cases to run (1-20)")
    parser.add_argument("--timeout", type=float, default=20, help="Per-request timeout (1-30 seconds)")
    parser.add_argument("--output", help="Optional new JSON report path (must not already exist)")
    parser.add_argument("--system-prompt-file", help="Optional UTF-8 system prompt file (maximum 16,000 characters)")
    args = parser.parse_args(argv)
    try:
        # Fail fast on an occupied destination: do not spend remote inference
        # quota when the report cannot be written. The exclusive create below
        # remains the authoritative race-safe check at write time.
        if args.output and os.path.lexists(args.output):
            raise ValueError("output file already exists; choose a new path")

        with open(args.benchmark, "r", encoding="utf-8") as handle:
            benchmark = json.load(handle)
        if not isinstance(benchmark, dict) or not isinstance(benchmark.get("cases"), list):
            raise ValueError("benchmark JSON must be an object with a cases list")
        cases = validate_cases(benchmark["cases"], max_cases=args.limit)

        # Read and validate all local inputs before constructing a remote client.
        system_prompt = None
        if args.system_prompt_file:
            with Path(args.system_prompt_file).open("r", encoding="utf-8") as prompt_file:
                system_prompt = validate_system_prompt(prompt_file.read(16_001))

        token = os.environ.get("HF_TOKEN", "")
        client = HuggingFaceChatClient(token, timeout=args.timeout)
        report = evaluate_model(
            args.model,
            cases,
            lambda prompt, system=None: client.generate(
                args.model, prompt, system_prompt=system
            ),
            max_cases=args.limit,
            system_prompt=system_prompt,
        )
    except (OSError, json.JSONDecodeError, ValueError, EvaluationError) as exc:
        print(f"model evaluation failed: {exc}", file=sys.stderr)
        return 2
    rendered = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        try:
            with open(args.output, "x", encoding="utf-8") as handle:
                handle.write(rendered)
        except FileExistsError:
            print("output file already exists; choose a new path", file=sys.stderr)
            return 2
        except OSError:
            print("could not write evaluation report", file=sys.stderr)
            return 2
    else:
        print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
