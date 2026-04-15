"""
sandbox.py — Process-level filesystem sandbox via Linux mount namespaces.

Overview
--------
When an LLM agent runs arbitrary code (bash / Python) inside an ML research
loop, it has unrestricted access to the host filesystem.  This is a problem
when:

  - Benchmark grading answers are stored on the same machine.
  - Logs or solutions from previous runs are accessible.
  - Multiple parallel agent instances can read each other's work.

This module solves the problem without Docker, VMs, or root privileges, using
a feature that has been in the Linux kernel since version 3.8: *user namespaces*
combined with *mount namespaces*.

How it works
------------
``enter_run_sandbox()`` is called once, early in the agent's entry point
(``run.py``).  If the process is not yet sandboxed it:

  1. Writes a small bash setup script that mounts an empty ``tmpfs`` over
     every sensitive path ("overmounting").
  2. Re-execs itself via::

         unshare --user --map-root-user --mount --propagation slave --fork

     This creates a **private** user + mount namespace.  Inside it, the setup
     script runs the ``mount`` commands and then ``exec``s the original Python
     command again.
  3. The re-exec'd Python process sees the ``AGENT_SANDBOX_ACTIVE`` sentinel
     and returns immediately — it is now running inside the namespace.

Because mount namespaces are **inherited by child processes**, every subprocess
spawned after this call (the orchestrator, every bash / Python action the agent
runs) is automatically isolated.  No per-subprocess wrapping is needed.

Overmounting
------------
"Overmounting" means mounting an empty filesystem on top of an existing path:

    mount -t tmpfs tmpfs /path/to/secret/dir

From any process inside the namespace, the directory appears completely empty.
Writes go to the tmpfs and are discarded when the process exits.  The real
data on disk is completely untouched and remains visible to all processes
*outside* the namespace.

This is stronger than ``chmod``/``EACCES`` (which still leaks the path exists)
and more general than ``LD_PRELOAD`` hooking (which only intercepts libc calls
and can be bypassed via direct syscalls or ``/proc/self/mem``).

No root required
----------------
The key is ``--user --map-root-user``: Linux allows any unprivileged user to
create a new user namespace in which they appear as UID 0.  Inside that
namespace the process has full "root" privileges *on the namespace itself*,
which is enough to call ``mount``.  The host system is never affected.

Requirements: Linux ≥ 3.8, ``unshare`` (util-linux, standard on any distro).
"""

import logging
import os
import shlex
import stat
import sys
import tempfile
from pathlib import Path
from typing import List, Union

logger = logging.getLogger(__name__)

_SANDBOX_SENTINEL = "AGENT_SANDBOX_ACTIVE"


def enter_run_sandbox(
    blocked_paths: List[Union[str, Path]],
    sentinel: str = _SANDBOX_SENTINEL,
) -> None:
    """Re-exec this process inside a mount namespace that hides *blocked_paths*.

    If the sentinel environment variable is already set (meaning we are already
    inside the namespace), this function returns immediately without doing
    anything.  Otherwise it never returns — the process re-execs itself and
    the new instance continues from the top of the caller's script.

    Parameters
    ----------
    blocked_paths:
        List of absolute paths (files or directories) to hide.  Each is
        overmounted with an empty tmpfs (directories) or an empty bind-mount
        (files).  Non-existent paths are silently skipped.
    sentinel:
        Name of the environment variable used to detect re-entry.
        Defaults to ``AGENT_SANDBOX_ACTIVE``.

    Example
    -------
    .. code-block:: python

        # run.py — near the top, after argument parsing
        from sandbox import enter_run_sandbox
        from pathlib import Path

        enter_run_sandbox([
            Path.home() / ".grading_answers" / competition_id,
            Path("/data/benchmark_logs"),
        ])
        # Everything below this line runs inside the isolated namespace.
        # All child processes inherit the isolation automatically.
    """
    if os.environ.get(sentinel) == "1":
        logger.debug("[sandbox] Sentinel '%s' set — already inside namespace.", sentinel)
        return

    blocked_paths = [Path(p) for p in blocked_paths]

    logger.info(
        "[sandbox] Entering mount namespace. Blocking %d path(s): %s",
        len(blocked_paths),
        [str(p) for p in blocked_paths],
    )

    fd, script_path = tempfile.mkstemp(suffix=".sh", prefix="agent_sandbox_")
    try:
        lines = _build_setup_script(blocked_paths, sentinel)
        with os.fdopen(fd, "w") as fh:
            fh.write("\n".join(lines) + "\n")
        fd = -1
        os.chmod(script_path, stat.S_IRWXU)

        # Set sentinel now so it is inherited through execvp → bash → python.
        os.environ[sentinel] = "1"

        cmd = [
            "unshare",
            "--user", "--map-root-user",  # unprivileged: map current uid as root inside ns
            "--mount",                    # private mount namespace
            "--propagation", "slave",     # don't propagate host mounts into ns
            "--fork",                     # fork before exec (required by --mount)
            "bash", script_path,
        ]
        os.execvp(cmd[0], cmd)
        # ↑ Never returns.

    except Exception:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(script_path)
        except OSError:
            pass
        raise


def _build_setup_script(blocked_paths: List[Path], sentinel: str) -> List[str]:
    """Build the bash setup script run inside the new namespace."""
    py = shlex.quote(sys.executable)
    argv = " ".join(shlex.quote(a) for a in sys.argv)

    lines = [
        "#!/bin/bash",
        "set -euo pipefail",
        f"export {sentinel}=1",
        # Scratch space for file-level bind-mounts.
        "_EMPTY_DIR=$(mktemp -d)",
        "_EMPTY_FILE=$_EMPTY_DIR/empty",
        'touch "$_EMPTY_FILE"',
        "",
    ]

    for path in blocked_paths:
        q = shlex.quote(str(path))
        lines += [
            f"# overmount: {path}",
            f"if   [ -d {q} ]; then",
            f"  mount -t tmpfs tmpfs {q} 2>/dev/null || true",
            f"elif [ -f {q} ]; then",
            f'  mount --bind "$_EMPTY_FILE" {q} 2>/dev/null || true',
            "fi",
            "",
        ]

    lines += [
        "# Re-exec the original Python command inside the namespace.",
        f"exec {py} {argv}",
    ]
    return lines
