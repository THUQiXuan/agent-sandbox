# agent-sandbox

Process-level filesystem isolation for LLM agents, using Linux mount namespaces.  
No root, no Docker, no VM — just two lines of Python.

## The Problem

When an LLM agent runs arbitrary bash/Python code on the host machine, it has
unrestricted access to the filesystem.  In an ML benchmark setting this means:

- The agent can read **grading answer files** and get a perfect score without doing any real work.
- The agent can read **logs from previous runs** and copy solutions it never generated.
- In a multi-instance setup, instances can **read each other's work**.

## The Solution

`sandbox.py` re-execs the agent's entry point inside a **Linux user + mount
namespace** that hides sensitive paths via "overmounting" — mounting an empty
`tmpfs` on top of them.  Because mount namespaces are inherited by child
processes, *every* subprocess the agent spawns is automatically isolated.  No
per-subprocess wrapping is needed.

```
                      ┌─────────────────────────────────────────────────────┐
  run.py  ─────────── │  private mount namespace (inherited by all children)  │
    │                 │                                                       │
    │  enter_run_sandbox([...])    → hidden paths appear empty               │
    │                 │                                                       │
    ├── orchestrator  │  can read workspace/<comp>/  ✓                        │
    │    └── agent    │  cannot read ~/.grading_answers/  ✗ (empty tmpfs)    │
    │         ├── bash action      ✗  benchmark_logs/  (empty tmpfs)         │
    │         └── python action    ✗  other run's files (empty tmpfs)        │
                      └─────────────────────────────────────────────────────┘
```

## How it works

### 1. Overmounting

```bash
mount -t tmpfs tmpfs /path/to/secret/dir
```

Inside the namespace the directory appears completely empty.  Writes go into
the `tmpfs` and are discarded on exit.  The real data on disk is untouched and
remains accessible outside the namespace.

This is **stronger than `chmod`** (which still reveals the path exists) and
**more general than `LD_PRELOAD`** (which only intercepts libc calls and can be
bypassed via direct syscalls or `/proc/self/mem`).

### 2. Unprivileged namespaces

```bash
unshare --user --map-root-user --mount --propagation slave --fork bash setup.sh
```

`--user --map-root-user` creates a user namespace that maps the current UID as
root *inside* the namespace.  This is enough to call `mount` without any
special capabilities.  **No `CAP_SYS_ADMIN`, no `sudo`, no Docker.**

Requirement: Linux ≥ 3.8 (kernel support for user namespaces), `unshare`
(util-linux, standard on any modern distro).

### 3. Re-exec pattern

`enter_run_sandbox()` checks an environment sentinel (`AGENT_SANDBOX_ACTIVE`).
If not set, it:

1. Writes a small bash script that runs the `mount` commands, then `exec`s the
   original Python command.
2. Calls `os.execvp("unshare", [..., "bash", script])` — replaces the current
   process with `unshare → bash → python`.
3. The re-exec'd Python sees the sentinel and `enter_run_sandbox()` returns
   immediately.

Everything below the `enter_run_sandbox()` call runs inside the namespace.

```
run.py (unsandboxed)
  └─ enter_run_sandbox()
       └─ os.execvp("unshare", [...])   ← never returns
            └─ bash setup.sh
                 ├─ mount -t tmpfs tmpfs /secret/path1 ...
                 └─ exec python run.py  ← re-exec with sentinel set
                      └─ enter_run_sandbox()  → returns immediately
                           └─ [rest of run.py runs here, inside namespace]
                                └─ subprocess("bash", ...)  ← inherits namespace
                                └─ subprocess("python", ...)  ← inherits namespace
```

## Usage

### Installation

Just copy `sandbox.py` next to your agent's entry point.  No dependencies
beyond the Python standard library.

### Integration (two lines)

```python
# run.py — add near the top, after argument parsing
from sandbox import enter_run_sandbox
from pathlib import Path

enter_run_sandbox([
    Path.home() / ".grading_answers" / competition_id,  # benchmark labels
    Path("/data/benchmark_logs"),                         # previous run logs
])
# Everything below this line runs inside the namespace.
# All subprocesses automatically inherit the isolation.
```

### Full API

```python
enter_run_sandbox(
    blocked_paths,        # list of Path or str — files or directories to hide
    sentinel="AGENT_SANDBOX_ACTIVE",  # env var used to detect re-entry (optional)
)
```

## What is hidden vs. visible

| Path | Visibility inside namespace |
|------|-----------------------------|
| Paths in `blocked_paths` | **Hidden** — appears as empty dir/file |
| Everything else | **Unchanged** — full read/write access |

Key point: paths **written during the run** (e.g. `workspace/<comp>/`) are
fully visible because they are not in `blocked_paths`.  The sandbox is
about hiding pre-existing sensitive data, not about restricting the agent's
own workspace.

## Running the example

```bash
# Create some fake "secret" data to demonstrate hiding
mkdir -p ~/.grading_answers/my-competition
echo "answer_col,label" > ~/.grading_answers/my-competition/answers.csv

# Run the example
python example/run.py my-competition --work-dir /tmp/agent_workspace
```

Expected output:
```
[run.py] Running inside sandbox (PID ...)
[run.py] AGENT_SANDBOX_ACTIVE = 1

[run.py] Spawning a child bash process to check blocked paths:
  /root/.grading_answers/my-competition: HIDDEN/EMPTY
  /tmp/benchmark_logs: HIDDEN/EMPTY

[run.py] Done.
```

## Why not Docker / VMs / seccomp?

| Approach | Root required? | Overhead | Bypassed by direct syscalls? |
|----------|---------------|----------|------------------------------|
| `LD_PRELOAD` hook | No | Minimal | **Yes** |
| `seccomp` | No | Minimal | No, but complex to configure |
| Docker | Yes (or rootless) | Container startup | No |
| VM | Yes | High | No |
| **This (mount namespace)** | **No** | **~0** | **No** |

Mount namespaces operate at the kernel VFS layer — below libc, below any
userspace hook.  Any syscall that touches the filesystem (`open`, `openat`,
`stat`, `getdents`, `mmap` of a file, …) sees the overmounted view.

## Files

```
sandbox.py          Core implementation (~130 lines)
example/
  run.py            Minimal integration example
README.md           This file
```
