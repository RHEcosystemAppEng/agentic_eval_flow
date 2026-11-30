#!/usr/bin/env python3
"""Generate Compass SoundCheck fact data files from phase summary files.

Reads *-summary.json files from a summary directory, validates each against
the phase summary schema, and writes fact data files (factRef + data,
no entityRef) to an output directory.  No Compass interaction — this
is a pure transformation step.  The publishing task injects entityRef
from the Compass secret before POSTing.

Usage:
    python -m scripts.mcp.runners.generate_compass_facts \
        --summary-dir reports \
        --output-dir facts
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from scripts.mcp.fact_generator import (
    build_mcp_eval_result,
    generate_mcp_eval_fact_files,
    load_phase_summary,
)

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate Compass fact payloads from phase summaries")
    parser.add_argument(
        "--summary-dir",
        type=Path,
        required=True,
        help="Directory containing phase summary JSON files",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        required=True,
        help="Directory to write fact payload JSON files",
    )
    args = parser.parse_args()

    if not args.summary_dir.is_dir():
        logger.error("Not a directory: %s", args.summary_dir)
        return 1

    summary_files = sorted(args.summary_dir.glob("*-summary.json"))
    if not summary_files:
        logger.error("No phase summary files (*-summary.json) found in %s", args.summary_dir)
        return 1

    phases = []
    seen: set[str] = set()
    for path in summary_files:
        try:
            phase_result = load_phase_summary(path)
        except Exception as exc:
            logger.error("Invalid phase summary %s: %s", path.name, exc)
            return 1

        if phase_result.phase in seen:
            logger.warning("Skipping %s: duplicate phase %r", path.name, phase_result.phase)
            continue

        seen.add(phase_result.phase)
        phases.append(phase_result)
        logger.info("Loaded phase %r from %s (%d checks)", phase_result.phase, path.name, phase_result.checks_total)

    eval_result = build_mcp_eval_result(phases)
    written = generate_mcp_eval_fact_files(eval_result, args.output_dir)
    logger.info("Generated %d fact file(s) in %s", len(written), args.output_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
