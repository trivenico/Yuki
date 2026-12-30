"""Run a deterministic, size-balanced shard of the repository's pytest suite.

This keeps the complete test inventory while bounding the number of test modules
collected by an individual CI worker. No test files are silently excluded.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Iterable, Sequence


def partition_test_files(
    files: Iterable[Path], shard_count: int
) -> list[list[Path]]:
    """Greedily balance files by byte size with deterministic tie-breaking."""
    if isinstance(shard_count, bool) or not isinstance(shard_count, int) or shard_count < 1:
        raise ValueError("shard_count must be a positive integer")

    normalized = [Path(path) for path in files]
    if len(set(normalized)) != len(normalized):
        raise ValueError("test file list contains duplicates")

    shards: list[list[Path]] = [[] for _ in range(shard_count)]
    loads = [0] * shard_count
    ordered = sorted(
        normalized,
        key=lambda path: (-path.stat().st_size, path.as_posix()),
    )
    for path in ordered:
        target = min(range(shard_count), key=lambda index: (loads[index], index))
        shards[target].append(path)
        loads[target] += path.stat().st_size
    return shards


def discover_test_files(root: Path) -> list[Path]:
    """Return every Python test module below tests/, in stable path order."""
    tests_root = root / "tests"
    if not tests_root.is_dir():
        raise FileNotFoundError(f"test directory not found: {tests_root}")
    return sorted(
        (path for path in tests_root.rglob("test_*.py") if path.is_file()),
        key=lambda path: path.relative_to(root).as_posix(),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shard-index", type=int, required=True)
    parser.add_argument("--shard-count", type=int, required=True)
    args = parser.parse_args(argv)

    if args.shard_count < 1 or not 0 <= args.shard_index < args.shard_count:
        parser.error("shard index must be in [0, shard count) and shard count must be positive")

    root = Path(__file__).resolve().parents[1]
    files = discover_test_files(root)
    if not files:
        parser.error("no test_*.py files found under tests/")

    shards = partition_test_files(files, args.shard_count)
    selected = shards[args.shard_index]
    if not selected:
        parser.error("selected shard is empty; reduce shard count")

    print(
        f"Running shard {args.shard_index + 1}/{args.shard_count}: "
        f"{len(selected)} of {len(files)} test modules"
    )
    for path in selected:
        print(f"  {path.relative_to(root).as_posix()}")

    # Running this file by path sets sys.path[0] to scripts/, not the
    # repository root. Make package imports match `python -m pytest`.
    sys.path.insert(0, str(root))

    import pytest

    relative_paths = [str(path.relative_to(root)) for path in selected]
    return int(pytest.main(["-x", "-q", "--tb=short", *relative_paths]))


if __name__ == "__main__":
    raise SystemExit(main())
