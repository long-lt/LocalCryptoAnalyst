"""Generate a reproducible SHA-256 manifest for local historical datasets."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _utc_iso(ms: int | None) -> str | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).isoformat()


def inspect_file(path: Path, dataset_name: str) -> dict:
    stem = path.name[:-len(".json.gz")] if path.name.endswith(".json.gz") else path.stem
    symbol, _, series_kind = stem.partition("-")
    with gzip.open(path, "rt", encoding="utf-8") as f:
        rows = json.load(f)
    start_ms = end_ms = None
    if isinstance(rows, list) and rows:
        first, last = rows[0], rows[-1]
        if isinstance(first, list) and len(first) >= 7:
            start_ms, end_ms = int(first[0]), int(last[6])
        elif isinstance(first, dict) and "fundingTime" in first:
            start_ms, end_ms = int(first["fundingTime"]), int(last["fundingTime"])
    return {
        "dataset": dataset_name,
        "file": str(path),
        "symbol": symbol,
        "series_kind": series_kind or "unknown",
        "source": "Binance USD-M Futures (local snapshot)",
        "rows": len(rows) if isinstance(rows, list) else 0,
        "start_ms": start_ms,
        "end_ms": end_ms,
        "start_utc": _utc_iso(start_ms),
        "end_utc": _utc_iso(end_ms),
        "size_bytes": path.stat().st_size,
        "sha256": _sha256(path),
    }


def build_manifest(data_dirs: list[Path], out_path: Path) -> dict:
    entries = []
    for folder in data_dirs:
        if not folder.exists():
            continue
        for path in sorted(folder.glob("*.json.gz")):
            entries.append(inspect_file(path, folder.name))
    manifest = {
        "manifest_version": "1.0.0",
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "datasets": [str(d) for d in data_dirs if d.exists()],
        "total_files": len(entries),
        "entries": entries,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Build SHA-256 dataset manifest for TSFM benchmark.")
    parser.add_argument(
        "--dirs",
        nargs="+",
        default=["data/calibration-2026-12-01", "data/ranking-side-1d"],
        help="Local dataset directories to index",
    )
    parser.add_argument(
        "--out",
        default="research/tsfm_bench/dataset_manifest.json",
        help="Output manifest JSON path",
    )
    args = parser.parse_args()
    manifest = build_manifest([Path(d) for d in args.dirs], Path(args.out))
    print(f"Wrote {manifest['total_files']} entries to {args.out}")


if __name__ == "__main__":
    main()
