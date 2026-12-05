import argparse
import atexit
import json
import os
import re
import signal
import subprocess
import sys
import threading
from pathlib import PurePosixPath
from typing import Optional
from models.models import SWEBenchTaskInput
from docker_manager.manager import DockerManager
from mcp.server.fastmcp import FastMCP

CONTAINER_TESTBED = "/testbed"

MAX_OUTPUT_LINES = 100
MAX_OUTPUT_CHARS = 8000
MAX_READ_LINES = 400

COMMAND_TIMEOUT = 120
TESTS_TIMEOUT = 300

IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_EDIT_SCRIPT = r"""
import sys
path, old, new = sys.argv[1], sys.argv[2], sys.argv[3]
with open(path, encoding="utf-8") as f:
    content = f.read()
count = content.count(old)
if count == 0:
    print("NOT_FOUND"); sys.exit(2)
if count > 1:
    print(f"AMBIGUOUS:{count}"); sys.exit(3)
updated = content.replace(old, new, 1)
with open(path, "w", encoding="utf-8") as f:
    f.write(updated)
if path.endswith(".py"):
    try:
        compile(updated, path, "exec")
    except SyntaxError as e:
        print(f"SYNTAX_ERROR:line {e.lineno}: {e.msg}"); sys.exit(4)
print("OK")
"""

_REFS_SCRIPT = r"""
import ast, os, sys
name, anchor, anchor_line, root = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
try:
    with open(anchor, encoding="utf-8") as f:
        anchor_lines = f.read().splitlines()
except Exception as e:
    print(f"Error: cannot read {anchor}: {e}"); sys.exit(5)
if anchor_line > len(anchor_lines) or name not in anchor_lines[anchor_line - 1]:
    print(f"Error: {name!r} does not appear on line {anchor_line} of {anchor}. "
          f"Check the line number with read_file or "
          f"search_function_or_class_definition_in_code.")
    sys.exit(5)
SKIP = {".git", ".venv", "__pycache__", "node_modules", ".tox", "build", "dist"}
found = []
for dirpath, dirs, files in os.walk(root):
    dirs[:] = [d for d in dirs if d not in SKIP]
    for fn in files:
        if not fn.endswith(".py"):
            continue
        path = os.path.join(dirpath, fn)
        try:
            with open(path, encoding="utf-8") as f:
                src = f.read()
            tree = ast.parse(src)
        except Exception:
            continue
        src_lines = src.splitlines()
        hit_lines = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id == name:
                hit_lines.add(node.lineno)
            elif isinstance(node, ast.Attribute) and node.attr == name:
                hit_lines.add(node.end_lineno)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == name:
                hit_lines.add(node.lineno)
            elif isinstance(node, ast.arg) and node.arg == name:
                hit_lines.add(node.lineno)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for a in node.names:
                    if name in (a.name.split(".")[-1], a.asname):
                        hit_lines.add(node.lineno)
        for ln in hit_lines:
            found.append((path, ln, src_lines[ln - 1].strip()[:200]))
found.sort(key=lambda r: (r[0] != anchor, r[0], r[1]))
for path, ln, text in found:
    print(f"{path}:{ln} {text}")
"""

mcp = FastMCP("SWE-bench Tools")

docker_manager: Optional[DockerManager] = None
eval_script: Optional[str] = None
_pending_image: Optional[str] = None
_prefetch_thread: Optional[threading.Thread] = None
swebench_task: Optional[SWEBenchTaskInput] = None

# Local mode: when no task file is given but TESTBED_PATH is set, the tools
# work on that host directory instead of a Docker container. "/testbed" paths
# are mapped to it on the way in and back to "/testbed" on the way out.
_local_root: Optional[str] = None

_TESTBED_RE = re.compile(r"(?<![\w/.])/testbed(?=/|$|[^\w.-])")


def _to_local(arg: str) -> str:
    return _TESTBED_RE.sub(lambda _m: _local_root, arg)


def _from_local(text: str) -> str:
    return text.replace(_local_root, CONTAINER_TESTBED)


def _raw_exec(argv, workdir=CONTAINER_TESTBED, timeout=None):
    """Run argv in the container (or locally in local mode).

    Returns (exit_code, stdout_bytes, stderr_bytes, timed_out).
    """
    if _local_root is not None:
        try:
            proc = subprocess.run(
                [_to_local(a) for a in argv],
                cwd=_to_local(workdir),
                capture_output=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as e:
            return 124, e.stdout or b"", e.stderr or b"", True
        out = _from_local(proc.stdout.decode(errors="replace")).encode()
        err = _from_local(proc.stderr.decode(errors="replace")).encode()
        return proc.returncode, out, err, False

    if timeout is not None:
        argv = ["timeout", "--signal=TERM", f"{timeout}s", *argv]
    result = docker_manager.container.exec_run(argv, workdir=workdir, demux=True)
    stdout, stderr = result.output
    return result.exit_code, stdout or b"", stderr or b"", result.exit_code == 124


def configure_swebench(
    image: str,
    task_eval_script: str,
) -> None:
    """Pull the image and start the container right now."""
    global docker_manager, eval_script

    if docker_manager is not None:
        raise RuntimeError("Docker environment already initialized")

    # Let a background pull started by prepare_swebench finish first.
    if _prefetch_thread is not None:
        _prefetch_thread.join()

    eval_script = task_eval_script
    docker_manager = DockerManager(image=image, working_dir=CONTAINER_TESTBED)

    try:
        docker_manager.pull_image()
        docker_manager.start()
    except Exception:
        stop_swebench()
        raise


def prepare_swebench(image: str, task_eval_script: str) -> None:
    """Remember the task; the container starts on the first tool call that needs it.

    The image is pulled right away in the background, so it is on this
    machine even if the agent never starts the container (the moulinette's
    validator creates its container without pulling).
    """
    global _pending_image, eval_script, _prefetch_thread

    _pending_image = image
    eval_script = task_eval_script

    _prefetch_thread = threading.Thread(
        target=_prefetch_image, args=(image,), daemon=True
    )
    _prefetch_thread.start()


def _prefetch_image(image: str) -> None:
    try:
        DockerManager(image=image, working_dir=CONTAINER_TESTBED).pull_image()
    except Exception as e:
        _log(f"Warning: background pull of {image} failed: {e}")


def stop_swebench() -> None:
    """Remove the container (safe to call more than once)."""
    global docker_manager, _pending_image

    _pending_image = None
    if docker_manager is not None:
        manager, docker_manager = docker_manager, None
        manager.stop()


def _ensure_container() -> None:
    if _local_root is not None:
        return

    if docker_manager is None and _pending_image is not None:
        configure_swebench(_pending_image, eval_script)

    if docker_manager is None or docker_manager.container is None:
        raise RuntimeError(
            "Docker environment not initialized (the server was started "
            "without a task file)"
        )


def validate_container_path(filepath, must_exist=False):
    """
    Validate a path inside /testbed.

    Paths are interpreted relative to /testbed unless absolute.
    Symlink resolution is also checked inside Docker.
    """
    if not isinstance(filepath, str) or not filepath:
        raise ValueError("Invalid filepath")

    path = PurePosixPath(filepath)

    if ".." in path.parts:
        raise PermissionError("Path traversal detected")

    if path.is_absolute():
        candidate = path
    else:
        candidate = PurePosixPath(CONTAINER_TESTBED) / path

    normalized = str(candidate)

    if not candidate.is_relative_to(PurePosixPath(CONTAINER_TESTBED)):
        raise PermissionError("Access denied")

    _ensure_container()

    exit_code, _, _, _ = _raw_exec(
        [
            "python3",
            "-c",
            (
                "import os,sys;"
                "p=os.path.realpath(sys.argv[1]);"
                "root=os.path.realpath(sys.argv[2]);"
                "sys.exit(0 if os.path.commonpath([p,root]) == root else 1);"
            ),
            normalized,
            CONTAINER_TESTBED,
        ],
        workdir=CONTAINER_TESTBED,
    )

    if exit_code != 0:
        raise PermissionError("Path escapes the repository")

    if must_exist:
        exit_code, _, _, _ = _raw_exec(
            ["test", "-e", normalized],
            workdir=CONTAINER_TESTBED,
        )

        if exit_code != 0:
            raise FileNotFoundError(normalized)

    return normalized


def docker_exec(command, workdir=CONTAINER_TESTBED, timeout=COMMAND_TIMEOUT):
    """
    Execute a command inside the Docker container.

    command must be an argument list, not a shell string.
    """
    _ensure_container()

    workdir = validate_container_path(workdir, must_exist=True)

    if not isinstance(command, list) or not command:
        raise ValueError("Invalid command")

    exit_code, stdout, stderr, timed_out = _raw_exec(
        command, workdir=workdir, timeout=timeout
    )

    return {
        "exit_code": exit_code,
        "stdout": stdout.decode(errors="replace"),
        "stderr": stderr.decode(errors="replace"),
        "timed_out": timed_out,
    }


def _truncate_lines(lines, hint, limit=MAX_OUTPUT_LINES):
    if len(lines) <= limit:
        return "\n".join(lines)
    shown = "\n".join(lines[:limit])
    return f"{shown}\n\n[TRUNCATED: showing {limit} of {len(lines)} lines. {hint}]"


def _truncate_text(text, limit=MAX_OUTPUT_CHARS, head_ratio=0.5):
    """Keep head and tail of long text. head_ratio is the share of the budget
    given to the head; the tail usually holds the summary, so lower it for tests."""
    if len(text) <= limit:
        return text
    head = int(limit * head_ratio)
    tail = limit - head
    omitted = len(text) - limit
    return (
        f"{text[:head]}\n\n"
        f"[TRUNCATED: {omitted} characters omitted from the middle]\n\n"
        f"{text[-tail:]}"
    )


def _format_exec(
    result,
    timeout_note,
    stdout_limit=MAX_OUTPUT_CHARS,
    stderr_limit=MAX_OUTPUT_CHARS,
    head_ratio=0.5,
):
    parts = []
    if result["timed_out"]:
        parts.append(f"[TIMEOUT: {timeout_note}. Output below is partial.]")
    parts.append(f"exit_code: {result['exit_code']}")
    if result["stdout"]:
        parts.append(
            "--- stdout ---\n"
            + _truncate_text(result["stdout"], stdout_limit, head_ratio)
        )
    if result["stderr"]:
        parts.append(
            "--- stderr ---\n"
            + _truncate_text(result["stderr"], stderr_limit, head_ratio)
        )
    return "\n".join(parts)


_LOC_RE = re.compile(r"^(.+?:\d+):")


def _spec_format(line):
    """'path:12:code' -> 'path:12 code' (the format the subject specifies)."""
    return _LOC_RE.sub(r"\1 ", line, count=1)


def _git_grep(flags, pattern, file_pattern, empty_message):
    """Run git grep in /testbed and return '/abs/path:line content' lines."""
    result = docker_exec(
        ["git", "grep", "-n", "--untracked", *flags, "-e", pattern, "--", file_pattern],
        workdir=CONTAINER_TESTBED,
    )

    if result["exit_code"] == 1:
        return empty_message

    if result["exit_code"] != 0:
        return f"Error: git grep failed: {result['stderr'].strip()}"

    lines = [
        _spec_format(f"{CONTAINER_TESTBED}/{line}")
        for line in result["stdout"].splitlines()
    ]
    return _truncate_lines(lines, "Narrow the pattern or file_pattern.")


@mcp.tool()
def read_file(filepath: str, start_line: int, end_line: int) -> str:
    """Read lines start_line..end_line of a file, one 'N: content' per line.

    Shows at most 400 lines per call; a hint says where to continue.
    """
    try:
        start_line = int(start_line)
        end_line = int(end_line)
    except (TypeError, ValueError):
        return "Error: start_line and end_line must be integers"

    if start_line < 1:
        return "Error: start_line must be at least 1"
    if end_line < start_line:
        return "Error: end_line cannot be less than start_line"

    capped_end = min(end_line, start_line + MAX_READ_LINES - 1)

    try:
        filepath = validate_container_path(filepath, must_exist=True)

        result = docker_exec([
            "awk",
            f'NR >= {start_line} && NR <= {capped_end} '
            '{printf "%d: %s\\n", NR, $0}',
            filepath,
        ])

        if result["exit_code"] != 0:
            return f"Error reading file: {result['stderr'].strip()}"

        if not result["stdout"]:
            return f"No lines in range {start_line}-{end_line} (file is shorter)."

        out = result["stdout"]
        if capped_end < end_line:
            out += (
                f"\n[TRUNCATED: showing at most {MAX_READ_LINES} lines. "
                f"Call again with start_line={capped_end + 1} to continue.]"
            )
        return out

    except Exception as e:
        return f"Error reading file: {e}"


@mcp.tool()
def edit_file(filepath: str, old_str: str, new_str: str) -> str:
    """Replace exactly one occurrence of old_str with new_str in a file.

    Fails (and changes nothing) if old_str is missing or matches several places.
    Reports a syntax error if the edited .py file no longer compiles.
    """
    try:
        if not old_str:
            return "Error: old_str cannot be empty"

        filepath = validate_container_path(filepath, must_exist=True)

        result = docker_exec(
            ["python3", "-c", _EDIT_SCRIPT, filepath, old_str, new_str]
        )
        out = result["stdout"].strip()

        if result["exit_code"] == 0:
            return "File edited successfully"
        if out == "NOT_FOUND":
            return (
                "Error: old_str not found in file. Re-read the file and copy "
                "the text exactly, including whitespace."
            )
        if out.startswith("AMBIGUOUS"):
            n = out.split(":")[1]
            return (
                f"Error: old_str matches {n} places. Include more surrounding "
                f"lines so it is unique. No change was made."
            )
        if out.startswith("SYNTAX_ERROR"):
            return (
                f"Edit applied, but the file now has a syntax error "
                f"({out[len('SYNTAX_ERROR:'):]}). "
                f"Re-read the file around that line and fix it."
            )
        return f"Error editing file: {result['stderr'] or out}"

    except Exception as e:
        return f"Error editing file: {e}"


@mcp.tool()
def list_files(directory: str, pattern: str = "*") -> str:
    """List files under a directory whose name matches a pattern (e.g. '*.py')."""
    try:
        directory = validate_container_path(directory, must_exist=True)

        result = docker_exec([
            "find", directory, "-type", "f", "-name", pattern or "*",
            "-not", "-path", "*/.git/*",
            "-not", "-path", "*/.venv/*",
            "-not", "-path", "*/__pycache__/*",
            "-not", "-path", "*/node_modules/*",
            "-not", "-path", "*/.tox/*",
            "-not", "-path", "*/build/*",
            "-not", "-path", "*/dist/*",
        ])

        if result["exit_code"] != 0:
            return f"Error listing files: {result['stderr'].strip()}"

        lines = result["stdout"].splitlines()
        if not lines:
            return f"No files matching {pattern!r} under {directory}."
        return _truncate_lines(lines, "Use a narrower directory or pattern.")

    except Exception as e:
        return f"Error listing files: {e}"


@mcp.tool()
def search_code(pattern: str, file_pattern: str = "*.py") -> str:
    """grep-like extended-regex search over the repository.

    Output: /abs/path:line content. file_pattern limits which files are searched.
    """
    try:
        if not isinstance(pattern, str) or not pattern:
            return "Error: pattern cannot be empty"
        file_pattern = file_pattern or "*"
        empty = f"No matches for {pattern!r} in files matching {file_pattern!r}."
        result = _git_grep(["-E"], pattern, file_pattern, empty)
        # Models often pass literal code like "def f(self, x):" which is an
        # invalid or wrong regex. Retry as a plain-text search in that case.
        if result == empty or result.startswith("Error: git grep failed"):
            literal = _git_grep(["-F"], pattern, file_pattern, empty)
            if literal != empty and not literal.startswith("Error"):
                return f"[searched as literal text]\n{literal}"
            return empty
        return result
    except Exception as e:
        return f"Error searching code: {e}"


@mcp.tool()
def search_function_or_class_definition_in_code(name: str) -> str:
    """Find where a function or class is defined. Output: /abs/path:line content"""
    try:
        if not isinstance(name, str) or not IDENTIFIER_RE.match(name):
            return "Error: name must be a plain identifier (letters, digits, underscore)"

        pattern = (
            rf"^[[:space:]]*(async[[:space:]]+)?def[[:space:]]+{name}[[:space:]]*\("
            rf"|^[[:space:]]*class[[:space:]]+{name}([^[:alnum:]_]|$)"
        )
        return _git_grep(
            ["-E"], pattern, "*.py",
            f"No definition of function or class {name!r} found.",
        )
    except Exception as e:
        return f"Error searching definitions: {e}"


@mcp.tool()
def find_references(name: str, filepath: str, line: int) -> str:
    """Find code usages of the symbol `name` that appears at filepath:line.

    Output: /abs/path:line content (the file you pass is listed first).
    Errors if the symbol is not on that line.
    """
    try:
        if not isinstance(name, str) or not IDENTIFIER_RE.match(name):
            return "Error: name must be a plain identifier (letters, digits, underscore)"

        try:
            line = int(line)
        except (TypeError, ValueError):
            return "Error: line must be an integer"
        if line < 1:
            return "Error: line must be at least 1"

        filepath = validate_container_path(filepath, must_exist=True)

        result = docker_exec(
            ["python3", "-c", _REFS_SCRIPT, name, filepath, str(line), CONTAINER_TESTBED],
            timeout=60,
        )

        if result["exit_code"] == 5:
            return result["stdout"].strip()
        if result["exit_code"] != 0:
            return f"Error finding references: {result['stderr'].strip()}"

        lines = result["stdout"].splitlines()
        if not lines:
            return f"No references to {name!r} found."
        return _truncate_lines(
            lines, "Pass a more specific symbol or check usages with search_code."
        )

    except Exception as e:
        return f"Error finding references: {e}"


@mcp.tool()
def run_command(command: str, workdir: str = CONTAINER_TESTBED) -> str:
    """Run a shell command in workdir. Returns exit code, stdout and stderr as text."""
    try:
        workdir = validate_container_path(workdir, must_exist=True)

        if not isinstance(command, str) or not command.strip():
            return "Error: command must be a non-empty string"

        result = docker_exec(
            ["bash", "-lc", command], workdir=workdir, timeout=COMMAND_TIMEOUT
        )
        return _format_exec(
            result, f"command exceeded {COMMAND_TIMEOUT}s and was killed"
        )

    except Exception as e:
        return f"Error executing command: {e}"


@mcp.tool()
def run_tests() -> str:
    """Run the task's evaluation script. Returns exit code, stdout and stderr as text."""
    if not eval_script:
        return "Error: evaluation script not configured"

    try:
        result = docker_exec(
            ["bash", "-lc", eval_script],
            workdir=CONTAINER_TESTBED,
            timeout=TESTS_TIMEOUT,
        )
        return _format_exec(
            result,
            f"tests exceeded {TESTS_TIMEOUT}s and were killed",
            stdout_limit=5000,
            stderr_limit=1000,
            head_ratio=0.2,
        )

    except Exception as e:
        return f"Error executing tests: {e}"


@mcp.tool()
def get_patch() -> str:
    """Return the unified git diff of all changes made in the repository."""
    try:
        result = docker_exec(
            ["git", "-c", "core.fileMode=false", "diff"],
            workdir=CONTAINER_TESTBED,
            timeout=30,
        )

        if result["exit_code"] != 0:
            return f"Error getting patch: {result['stderr']}"

        return result["stdout"]

    except Exception as e:
        return f"Error getting patch: {e}"


def _log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _load_task(path: str) -> SWEBenchTaskInput:
    with open(path, encoding="utf-8") as f:
        task_data = json.load(f)

    return SWEBenchTaskInput.model_validate(task_data)

def main() -> None:
    parser = argparse.ArgumentParser(
        description="SWE-bench MCP tools (stdio server)"
    )
    parser.add_argument(
        "--task-file",
        default=None,
        help="Path to the SWE-bench task JSON",
    )
    args, _ = parser.parse_known_args()

    atexit.register(stop_swebench)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    global swebench_task, _local_root

    testbed_path = os.environ.get("TESTBED_PATH")

    if args.task_file:
        try:
            task = _load_task(args.task_file)
        except (OSError, ValueError) as e:
            _log(f"Error: cannot load task file {args.task_file!r}: {e}")
            sys.exit(1)

        swebench_task = task

        prepare_swebench(
            task.docker_image,
            task.eval_script,
        )
    elif testbed_path and os.path.isdir(testbed_path):
        _local_root = os.path.realpath(testbed_path)
        _log(f"No --task-file given: using local testbed {_local_root}")
    else:
        _log(
            "No --task-file given: tools that need the "
            "container will return errors."
        )

    try:
        mcp.run(transport="stdio")
    finally:
        stop_swebench()



if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        _log(f"Fatal error: {e}")
        raise
