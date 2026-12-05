"""Validate one SWE-bench solution.json with the moulinette, under rootless Docker.

Run from the moulinette directory, inside its venv:
    cd moulinette && uv run python ../benchmark/validate.py TASK.json SOLUTION.json

`moulinette/` is left untouched. Its `copy_to_container` (from swebench) packs
files with the host UID/GID, which rootless Docker refuses ("failed to Lchown").
We replace that one function, in memory only, with a copy that marks the
archived file as owned by root. See moulinette.md for the full explanation.

Validations are serialised with a lock file, because the moulinette writes to
fixed paths (/tmp/patch.diff, /tmp/eval.sh) that parallel runs would share.
"""
import fcntl
import io
import json
import os
import sys
import tarfile
from pathlib import Path

import moulinette.swebench.interact as interact
from moulinette.swebench import InteractSweBench


def copy_to_container(container, src: Path, dst: Path):
    def _as_root(info):
        info.uid = info.gid = 0
        info.uname = info.gname = "root"
        return info

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        tar.add(src, arcname=dst.name, filter=_as_root)
    container.exec_run(f"mkdir -p {dst.parent}")
    container.put_archive(os.path.dirname(dst), buf.getvalue())


interact.copy_to_container = copy_to_container


def main() -> int:
    task = json.loads(Path(sys.argv[1]).read_text())
    solution = json.loads(Path(sys.argv[2]).read_text())
    patch = solution.get("solution") or ""
    if "diff --git" not in patch:
        print("No patch to validate")
        print("BENCH_RESOLVED=False")
        return 1
    with open("/tmp/agent_smith_validate.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        passed = InteractSweBench().eval(task["instance_id"], patch=patch)
    print(f"BENCH_RESOLVED={passed}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
