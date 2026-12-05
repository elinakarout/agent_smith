"""Compute every BENCHMARK_REPORT.md metric from benchmark_results/**/solution.json.

    python3 benchmark/analyze.py            # markdown tables on stdout
Writes benchmark_results/summary.json as well.

Intermediary metrics (all step numbers are 1-based, as in StepMetrics.step):
  first_touch   first step whose code calls read_file/edit_file on a file that
                appears in the final patch (exploration efficiency)
  first_edit    first step whose code calls edit_file on such a file
  first_better  first step where run_tests() reports fewer failing tests than
                the clean-repo baseline (partial progress)
  first_pass    first step where run_tests() reports 0 failures/errors
  discipline    final_answer step - first_pass step (0 = submitted right away)
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "benchmark_results"

# Failing tests on the unmodified repo (eval script run in a clean container).
BASELINE_FAILURES = {
    "sympy__sympy-13480": 1,   # 44 passed, 1 exceptions
    "sympy__sympy-18189": 1,   # 42 passed, 1 failed
    "django__django-11066": 1, # Ran 4 tests, FAILED (failures=1)
}


def test_failures(output: str):
    """Number of failing tests in a run_tests() output, or None if unparsable."""
    sympy = list(re.finditer(r"tests finished:([^\n=]*)", output))
    if sympy:
        s = sympy[-1].group(1)
        n = 0
        for pat in (r"(\d+) failed", r"(\d+) exceptions?"):
            m = re.search(pat, s)
            n += int(m.group(1)) if m else 0
        return n
    if re.search(r"^Ran \d+ tests?", output, re.M):
        tail = output[output.rfind("Ran "):]
        if re.search(r"^OK\b", tail, re.M):
            return 0
        m = re.search(r"FAILED \(([^)]*)\)", tail)
        if m:
            return sum(int(x) for x in re.findall(r"=(\d+)", m.group(1)))
    return None


def patch_files(patch: str):
    return re.findall(r"^diff --git a/(\S+)", patch or "", re.M)


def analyze_run(run_dir: Path):
    run = json.loads((run_dir / "run.json").read_text())
    task = run["task"]
    sol = None
    if not run["crashed"]:
        sol = json.loads((run_dir / "solution.json").read_text())
    log = (run_dir / "agent.log").read_text(errors="replace")
    r = {
        "label": run["label"], "model": run["model"], "task": task,
        "provider_url": run["provider_url"],
        "resolved": run["resolved"], "crashed": run["crashed"],
        "wall": run["wall_clock_seconds"],
        "provider_failure": "All configured LLM providers" in log,
    }
    if sol is None:
        r.update(iterations=0, in_tok=0, out_tok=0, requests=0, retries=0,
                 latencies=[], models_seen=[], error="crashed: " + _last_error(log))
        return r

    steps = sol["steps"]
    files = patch_files(sol["solution"])
    r.update(
        iterations=sol["iterations"], in_tok=sol["total_input_tokens"],
        out_tok=sol["total_output_tokens"], requests=sol["total_requests"],
        retries=sum(s["retries"] for s in steps),
        latencies=[s["request_time_ms"] for s in steps],
        models_seen=sorted({s["model_name"] for s in steps}),
        error=sol["error"], claimed=sol["success"], patch_files=files,
        empty_responses=sum(1 for s in steps if not (s["llm_output"] or "").strip()),
    )

    first_touch = first_edit = first_better = first_pass = final_step = None
    baseline = BASELINE_FAILURES.get(task)
    test_trace = []
    for s in steps:
        code, out, n = s["sandbox_input"] or "", s["sandbox_output"] or "", s["step"]
        touches = any(f in code for f in files)
        if first_touch is None and touches and re.search(r"read_file|edit_file", code):
            first_touch = n
        if first_edit is None and touches and "edit_file" in code:
            first_edit = n
        if "run_tests(" in code:
            fails = test_failures(out)
            test_trace.append((n, fails))
            if fails is not None:
                if first_better is None and baseline is not None and fails < baseline:
                    first_better = n
                if first_pass is None and fails == 0:
                    first_pass = n
        if "final_answer(" in code and "diff --git" in (sol["solution"] or "") and sol["success"]:
            final_step = n
    r.update(
        first_touch=first_touch, first_edit=first_edit, first_better=first_better,
        first_pass=first_pass, final_step=final_step, test_trace=test_trace,
        discipline=(final_step - first_pass) if (final_step and first_pass) else None,
    )
    return r


def _last_error(log: str) -> str:
    for line in reversed(log.splitlines()):
        if "Error" in line or "error" in line:
            return line.strip()[:160]
    return "unknown"


def fmt(v, none="–"):
    return none if v is None else str(v)


def main():
    runs = [analyze_run(p.parent) for p in sorted(RESULTS.glob("*/*/*/run.json"))]
    (RESULTS / "summary.json").write_text(json.dumps(runs, indent=2))

    for label in sorted({r["label"] for r in runs}):
        rs = [r for r in runs if r["label"] == label]
        print(f"\n## {label}\n")
        print("| Model | Task | Result | Iter | Input tok | Output tok | Wall (s) | Stop reason |")
        print("|---|---|---|---:|---:|---:|---:|---|")
        for r in rs:
            res = "PASS" if r["resolved"] else ("CRASH" if r["crashed"] else "FAIL")
            print(f"| {r['model']} | {r['task']} | {res} | {r['iterations']} | {r['in_tok']:,} | "
                  f"{r['out_tok']:,} | {r['wall']:.0f} | {r['error']} |")

        print("\n| Model | Runs | Requests | Avg latency (ms) | Median (ms) | Retries | Crashed runs | Req. availability | Models seen |")
        print("|---|---:|---:|---:|---:|---:|---:|---:|---|")
        for m in dict.fromkeys(r["model"] for r in rs):
            mr = [r for r in rs if r["model"] == m]
            lat = sorted(x for r in mr for x in r["latencies"])
            ok = len(lat)
            retries = sum(r["retries"] for r in mr)
            crashed = sum(r["crashed"] for r in mr)
            avail = ok / (ok + retries + crashed) if (ok + retries + crashed) else 0
            seen = sorted({x for r in mr for x in r["models_seen"]})
            print(f"| {m} | {len(mr)} | {ok} | {sum(lat)/ok if ok else 0:,.0f} | "
                  f"{lat[len(lat)//2] if lat else 0:,.0f} | {retries} | {crashed} | {avail:.1%} | {', '.join(seen)} |")

        print("\n| Model | Task | Patch file(s) | 1st touch | 1st edit | 1st fewer failures | 1st pass | final_answer | Discipline | run_tests trace (step:failures) |")
        print("|---|---|---|---:|---:|---:|---:|---:|---:|---|")
        for r in rs:
            if r["crashed"]:
                continue
            trace = " ".join(f"{n}:{fmt(f, '?')}" for n, f in r["test_trace"]) or "never ran"
            print(f"| {r['model']} | {r['task']} | {', '.join(r['patch_files']) or '–'} | "
                  f"{fmt(r['first_touch'])} | {fmt(r['first_edit'])} | {fmt(r['first_better'])} | "
                  f"{fmt(r['first_pass'])} | {fmt(r['final_step'])} | {fmt(r['discipline'])} | {trace} |")


if __name__ == "__main__":
    main()
