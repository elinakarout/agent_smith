"""Benchmark runner: every model x every SWE-bench task, then moulinette validation.

    uv run python benchmark/run.py --label main
    uv run python benchmark/run.py --label ablation_prompt_v1 \
        --models gemini-3.5-flash-lite --prompt benchmark/prompts/swe_system_prompt_v1.txt

Each run is stored in benchmark_results/<label>/<model_slug>/<task_id>/:
    task.json, solution.json   agent input / output (SolutionOutput)
    agent.log, validation.log  raw stdout+stderr
    run.json                   wall-clock time, exit code, validation verdict

Runs for one provider are sequential (they share the provider's rate limits);
the providers run in parallel. AGENT_NO_FALLBACK=1 makes sure each run only
ever talks to the model under test.
"""
import argparse
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MOULINETTE = ROOT / "moulinette"
TASKS_DIR = Path(__file__).resolve().parent / "tasks"
RESULTS = ROOT / "benchmark_results"

GEMINI = "https://generativelanguage.googleapis.com/v1beta/openai/"
GROQ = "https://api.groq.com/openai/v1"
OPENROUTER = "https://openrouter.ai/api/v1"

MODELS = {
    "gemini-3.5-flash-lite": GEMINI,
    "gemini-3.5-flash": GEMINI,
    "openai/gpt-oss-120b": GROQ,
    "openai/gpt-oss-20b": GROQ,
    "qwen/qwen3.8-27b": GROQ,
    "nvidia/nemotron-3-ultra-550b-a55b:free": OPENROUTER,
}

TASKS = ["sympy__sympy-13480", "django__django-11066", "sympy__sympy-18189"]


def slug(model: str) -> str:
    return model.replace("/", "_").replace(":", "_")


def run_one(label: str, model: str, url: str, task: str, prompt: str | None) -> None:
    out = RESULTS / label / slug(model) / task
    if (out / "run.json").exists():
        print(f"[skip] {model} {task} (already done)", flush=True)
        return
    out.mkdir(parents=True, exist_ok=True)
    task_file = out / "task.json"
    task_file.write_text((TASKS_DIR / f"{task}.json").read_text())
    solution_file = out / "solution.json"

    env = dict(os.environ, AGENT_NO_FALLBACK="1")
    if prompt:
        env["AGENT_SWE_PROMPT"] = str(Path(prompt).resolve())

    print(f"[start] {model} {task}", flush=True)
    started = datetime.now().isoformat()
    t0 = time.perf_counter()
    with open(out / "agent.log", "w") as log:
        proc = subprocess.run(
            ["uv", "run", "python", "-m", "agent_swebench",
             "--task-file", str(task_file), "--output", str(solution_file),
             "--model-name", model, "--provider-url", url],
            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=1500,
        )
    wall = time.perf_counter() - t0

    crashed = not solution_file.exists() or solution_file.stat().st_size == 0
    resolved = False
    if not crashed:
        with open(out / "validation.log", "w") as log:
            subprocess.run(
                ["uv", "run", "python", str(ROOT / "benchmark" / "validate.py"),
                 str(task_file), str(solution_file)],
                cwd=MOULINETTE, stdout=log, stderr=subprocess.STDOUT, timeout=1800,
            )
        resolved = "BENCH_RESOLVED=True" in (out / "validation.log").read_text()

    run = {
        "model": model, "provider_url": url, "task": task, "label": label,
        "prompt": prompt or "llm/swe_system_prompt.txt",
        "started": started, "wall_clock_seconds": round(wall, 1),
        "agent_exit_code": proc.returncode, "crashed": crashed, "resolved": resolved,
    }
    (out / "run.json").write_text(json.dumps(run, indent=2))
    print(f"[done ] {model} {task} resolved={resolved} crashed={crashed} wall={wall:.0f}s", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--models", nargs="*", default=list(MODELS))
    ap.add_argument("--tasks", nargs="*", default=TASKS)
    ap.add_argument("--prompt", default=None, help="alternative SWE system prompt file")
    args = ap.parse_args()

    by_provider: dict[str, list[str]] = {}
    for m in args.models:
        by_provider.setdefault(MODELS[m], []).append(m)

    def worker(url: str, models: list[str]) -> None:
        for m in models:
            for t in args.tasks:
                try:
                    run_one(args.label, m, url, t, args.prompt)
                except Exception as e:  # keep the other runs going
                    print(f"[error] {m} {t}: {e}", file=sys.stderr, flush=True)

    threads = [threading.Thread(target=worker, args=(u, ms)) for u, ms in by_provider.items()]
    for th in threads:
        th.start()
    for th in threads:
        th.join()


if __name__ == "__main__":
    main()
