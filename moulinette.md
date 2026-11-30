# Running the given `moulinette/` and `exams/`

`moulinette/` and `exams/` are given to us and should stay in their original
form. This file lists what is needed to make them run in this repo.

## Required: SWE-bench validation crashes under rootless Docker

### Symptom

The agent's patch is correct, but `exam_swebench.sh` reports
`Result: FAILED (validation)` and usually also
`WARNING: Container not cleaned up! (1 > 0)`. The task's `stdout.log` shows:

```
Started container c1f9f3c72e26...
Error validating solution: 500 Server Error for http+docker://localhost/v1.49/containers/.../archive?path=%2Ftmp:
Internal Server Error ("failed to Lchown "/tmp/patch.diff" for UID 101933, GID 4225: lchown /tmp/patch.diff: invalid argument")
Correctness: FAILED
```

### Cause

- To validate a patch, `moulinette/moulinette/swebench/interact.py` calls
  swebench's `copy_to_container` (imported at line 50, used at lines 429 and 455).
- That function packs the file into a tar archive that keeps the **host owner**:
  our UID 101933 and GID 4225.
- Docker on these machines runs **rootless** (`docker info` lists
  `name=rootless`), and it can't give a file an owner outside its mapped UID
  range. So the copy fails and validation crashes.
- The crash happens after the moulinette has started its test container, which
  is never removed. That causes the `Container not cleaned up` warning. The
  exam script removes it afterwards; it prints the container ID twice.
- Neither problem comes from our agent.

**History:** before 2026-11-30, `interact.py` here had a local workaround: it
was 22 lines longer, with the original saved as `interact.py.bak`. Restoring
`moulinette/` to the original files removed it, and SWE-bench validation started
failing (first seen on `sympy__sympy-18189`, with a patch identical to the
upstream fix).

### Fix: send the files owned by root

In `moulinette/moulinette/swebench/interact.py`, change line 50:

```python
from swebench.harness.docker_utils import copy_to_container, exec_run_with_timeout
```

to:

```python
from swebench.harness.docker_utils import exec_run_with_timeout
import io
import os
import tarfile


def copy_to_container(container, src: Path, dst: Path):
    """swebench's copy_to_container, but the archived file is owned by root.

    With rootless Docker, put_archive fails with "failed to Lchown ... invalid
    argument" when the file inside the tar belongs to the host user's UID/GID.
    """
    if os.path.dirname(dst) == "":
        raise ValueError(f"Destination path parent directory cannot be empty!, dst: {dst}")

    def _as_root(info):
        info.uid = info.gid = 0
        info.uname = info.gname = "root"
        return info

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        tar.add(src, arcname=dst.name, filter=_as_root)

    container.exec_run(f"mkdir -p {dst.parent}")
    container.put_archive(os.path.dirname(dst), buf.getvalue())
```

`Path` is already imported at line 9 of the original `interact.py`. `os` isn't,
so the snippet imports it.

It does the same as swebench's version (create the parent directory, copy the
file under the destination name), except that the file is owned by `root`
(UID 0), which rootless Docker always maps. It also skips writing a temporary
`.tar` file next to the source.

**Tested offline (2026-11-30):** for a file owned by 101933:4225, the archive
contains `patch.diff` with uid/gid 0 and the same content, sent to `/tmp`.
Not yet tested against real Docker; run `exam_swebench.sh` to confirm.

## Nothing else is required

Checked on 2026-11-30 with the original `moulinette/` and `exams/`:

- **`exams/`:** the scripts run unchanged once the moulinette package is fixed.
  `exam_sandbox.sh` doesn't use `moulinette_eval` (only the test MCP server
  through `uv run --directory moulinette`), so it already works without the fix.
- **`moulinette/.venv`:** isn't shipped with the given files. `uv run` creates it
  on first use; running the fix's `uv sync` command afterwards repairs it.
- **Python:** neither project has a `.python-version`. Both require `>=3.10`.
  `uv` picked CPython 3.11.15 for both, which works.
- **Docker** must be running for SWE-bench. Its data lives in
  `/goinfre/ekarout/docker`; each SWE-bench image is 3-5 GB.

The warnings these scripts print (`VIRTUAL_ENV ... does not match`,
`RequestsDependencyWarning`, unauthenticated Hugging Face requests) are harmless.

## Optional: run every task for local testing

The scripts sample tasks at random. To test everything, temporarily edit them
(and revert before relying on official behaviour):

- **`exams/exam_swebench.sh`:** set `SELECT_COUNT=6` (the whole exam pool) and
  `PASS_THRESHOLD=4` (originally `3` and `2`).
- **`exams/exam_mbpp.sh`:** it calls `moulinette_eval dump mbpp` with no ID,
  which picks a random task out of 257 test tasks. To run them all, loop over
  `InteractMBPP().list_tasks(split='test')` and pass `--task-id <id>` to `dump`
  (originally `TOTAL=5`, `PASS_THRESHOLD=4`).
