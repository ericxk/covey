#!/usr/bin/env python3
"""Stable entry path; the implementation is covey.core.danger_guard (本机高危命令拦截: Claude Code's and agy's PreToolUse
hook, and the question the lark-cli, rm and git shims ask before they run)."""
import runpy
import sys
from pathlib import Path

if __name__ == "__main__":
    # First on sys.path: an empty PYTHONPATH entry puts the cwd ahead of anything
    # appended, and the cwd may hold another checkout of this package.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    runpy.run_module("covey.core.danger_guard", run_name="__main__", alter_sys=True)
