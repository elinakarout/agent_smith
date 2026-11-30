import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from typing import Optional
from models.models import MBPPTaskInput
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("MBPP Tools")

task: Optional[MBPPTaskInput] = None
SOLUTION_PATH = "/tmp/agent/solution.py"
TEST_TIMEOUT = 10
MAX_OUTPUT_CHARS = 1000

_HARNESS = r'''
import sys, json, traceback
imports, code, tests = json.loads(sys.stdin.read())
ns = {}
try:
    exec("\n".join(imports), ns)
    exec(compile(code, "<solution>", "exec"), ns)
except BaseException:
    print("LOAD_ERROR: the solution code failed before any test ran")
    traceback.print_exc(file=sys.stdout)
    sys.exit(0)
passed = 0
for i, t in enumerate(tests, 1):
    try:
        exec(t, ns)
        passed += 1
    except AssertionError:
        print(f"FAIL test {i}: {t}")
    except BaseException as e:
        print(f"ERROR test {i}: {t}\n    {type(e).__name__}: {e}")
print(f"RESULT {passed}/{len(tests)} tests passed")
'''


def _truncate(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    return (
        f"{text[:half]}\n\n[TRUNCATED: {len(text) - limit} characters omitted]\n\n"
        f"{text[-half:]}"
    )


@mcp.tool()
def run_tests(code: str = "", test_list: Optional[list[str]] = None) -> str:
    """Run tests against the provided solution code or /tmp/agent/solution.py."""

    if test_list is None:
        if task is None:
            return json.dumps({
                "success": False,
                "output": "Error: no MBPP task loaded and no test_list provided"
            })
        test_list = task.test_list

    if not code:
        try:
            with open(SOLUTION_PATH, encoding="utf-8") as f:
                code = f.read()
        except FileNotFoundError:
            return json.dumps({
                "success": False,
                "output": f"Error: no solution found at {SOLUTION_PATH}"
            })

    if not code.strip():
        return json.dumps({
            "success": False,
            "output": "Error: solution code is empty"
        })

    imports = task.test_imports if task else []

    payload = json.dumps([imports, code, test_list])

    try:
        proc = subprocess.run(
            [sys.executable, "-c", _HARNESS],
            input=payload,
            capture_output=True,
            text=True,
            timeout=TEST_TIMEOUT,
        )

        out = proc.stdout or ""

        if proc.stderr:
            out += "\n--- stderr ---\n" + proc.stderr

        if not out.strip():
            out = f"No output from test runner (exit code {proc.returncode})."

    except subprocess.TimeoutExpired:
        return json.dumps({
            "success": False,
            "output": f"Test execution timed out after {TEST_TIMEOUT} seconds."
        })
    except Exception as e:
        return json.dumps({
            "success": False,
            "output": f"Error running tests: {e}"
        })

    match = re.search(r"RESULT (\d+)/(\d+) tests passed", out)

    success = (
        match is not None
        and match.group(1) == match.group(2)
        and "LOAD_ERROR:" not in out
        and proc.returncode == 0
    )

    return json.dumps({
        "success": success,
        "output": _truncate(out)
    })

def _log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _load_task(path: str) -> MBPPTaskInput:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)

    return MBPPTaskInput.model_validate(data)


def main() -> None:
    global task

    parser = argparse.ArgumentParser(description="MBPP MCP tools (stdio server)")
    parser.add_argument(
        "--task-file",
        default=None,
        help="Path to the MBPP task JSON (test_imports, test_list)",
    )
    args, _ = parser.parse_known_args()

    os.makedirs(os.path.dirname(SOLUTION_PATH), exist_ok=True)

    if args.task_file:
        try:
            task = _load_task(args.task_file)
        except (OSError, ValueError) as e:
            _log(f"Error: cannot load task file {args.task_file!r}: {e}")
            sys.exit(1)

    mcp.run(transport="stdio")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(e)
