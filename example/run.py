#!/usr/bin/env python3
"""
Minimal example: how to integrate sandbox.py into an agent entry point.

This file is intentionally stripped of real agent logic.
It shows only the sandbox wiring — two lines that are all you need.
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

# Make sure sandbox.py is importable (in real usage it sits next to run.py).
sys.path.insert(0, str(Path(__file__).parent.parent))
from sandbox import enter_run_sandbox


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("competition_id")
    parser.add_argument("--work-dir", default="/tmp/agent_workspace")
    args = parser.parse_args()

    work_dir = Path(args.work_dir)

    # ── Sandbox integration: two lines ───────────────────────────────────────
    #
    # Define which paths to hide, then call enter_run_sandbox().
    # If the process is not yet sandboxed, this call never returns —
    # the process re-execs itself inside the namespace and continues
    # from the top of main() with the sandbox active.
    #
    # Everything below this call runs inside the isolated namespace,
    # including all child processes (subprocesses, shells, etc.).
    #
    blocked = [
        Path.home() / ".grading_answers" / args.competition_id,  # benchmark labels
        work_dir.parent / "benchmark_logs",                       # previous run logs
    ]
    enter_run_sandbox(blocked)
    # ─────────────────────────────────────────────────────────────────────────

    print(f"[run.py] Running inside sandbox (PID {os.getpid()})")
    print(f"[run.py] AGENT_SANDBOX_ACTIVE = {os.environ.get('AGENT_SANDBOX_ACTIVE')}")

    # Demonstrate that blocked paths are hidden from child processes too.
    print("\n[run.py] Spawning a child bash process to check blocked paths:")
    for path in blocked:
        result = subprocess.run(
            ["bash", "-c", f"ls {path} 2>&1 && echo EXISTS || echo HIDDEN/EMPTY"],
            capture_output=True, text=True,
        )
        print(f"  {path}: {result.stdout.strip()}")

    print("\n[run.py] Done.")


if __name__ == "__main__":
    main()
