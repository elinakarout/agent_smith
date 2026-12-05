# Model Benchmark Report

All numbers below come from the `solution.json` files under
[`benchmark_results/`](benchmark_results/). Each run's correctness was checked
with the moulinette's SWE-bench evaluator. Runs took place on 2026-12-05.

| What | Where |
| --- | --- |
| Main comparison (6 models × 3 tasks) | `benchmark_results/main/<model>/<task>/` |
| Ablation (old prompt, same model and tasks) | `benchmark_results/ablation_prompt_v1/gemini-3.5-flash-lite/<task>/` |
| Every computed metric, per run | `benchmark_results/summary.json` |
| Runner / validator / metric extraction | `benchmark/run.py`, `benchmark/validate.py`, `benchmark/analyze.py` |

Each run directory contains `task.json`, `solution.json` (the agent's
`SolutionOutput`, with every step), `agent.log`, `validation.log` (moulinette
output) and `run.json` (wall-clock time, exit code, verdict).

To reproduce:

```bash
uv run python benchmark/run.py --label main
uv run python benchmark/run.py --label ablation_prompt_v1 \
    --models gemini-3.5-flash-lite --prompt benchmark/prompts/swe_system_prompt_v1.txt
python3 benchmark/analyze.py
```

---

## 1. Setup

### Models and providers

Every model was called through its provider's OpenAI-compatible endpoint, on
the free tier, with the keys from `.env` (3 keys per provider, rotated by
`LLMClient`).

| Model | Provider | Type | Why it was included |
| --- | --- | --- | --- |
| `gemini-3.5-flash-lite` | Google AI Studio | non-reasoning | Our current default |
| `gemini-3.5-flash` | Google AI Studio | reasoning (hidden thinking) | Stronger model from the same provider |
| `openai/gpt-oss-120b` | Groq | reasoning | Strongest open-weights model on Groq; already a fallback in `PROVIDERS` |
| `openai/gpt-oss-20b` | Groq | reasoning | Smaller variant of the same family |
| `qwen/qwen3.8-27b` | Groq | non-reasoning | Fast mid-size coder model |
| `nvidia/nemotron-3-ultra-550b-a55b:free` | OpenRouter | non-reasoning | Largest free model on OpenRouter that answered our probe |

Before the benchmark we sent one probe request to each candidate. We dropped
`gemini-2.5-flash` (HTTP 404 on our keys), `gemma-4-31b-it` on AI Studio (HTTP
503 on all keys) and `google/gemma-4-31b-it:free` on OpenRouter (daily
free-model quota already used up).

### Harness settings, identical for all runs

- The same agent code, with the SWE-bench limits from the subject:
  30 iterations, 300k input tokens, 10k output tokens, 900 s. Per-request
  `max_tokens=1500`, `temperature=0`.
- **Fallback off.** `LLMClient` normally falls back to other providers when the
  requested model fails. That would mix models within one run, so the runner
  sets `AGENT_NO_FALLBACK=1`. Key rotation inside the provider stays on. We
  checked that every step of every `solution.json` was answered by the
  requested model (column *Models seen* in §3).
- **Pass/Fail is the moulinette's verdict**, not the agent's own claim:
  `InteractSweBench.eval()` applies the patch in a fresh container and grades it
  with the SWE-bench `FAIL_TO_PASS`/`PASS_TO_PASS` lists. *PASS* means
  `RESOLVED_FULL`. Docker on our machines is rootless, so `benchmark/validate.py`
  replaces swebench's `copy_to_container` in memory (see `moulinette.md`).
  `moulinette/` itself is unchanged.
- Each model × task pair was run **once**. At temperature 0 a rerun is close to
  deterministic, but provider-side non-determinism exists. Treat differences of
  one or two iterations as noise.

### Tasks

| Task | Repo | Issue | Gold fix | Baseline (clean repo) |
| --- | --- | --- | --- | --- |
| `sympy__sympy-13480` | sympy | `coth(log(tan(x)))` raises `NameError` for some integers | 1-line typo (`cotm` → `cothm`) | 44 passed, **1 exception** |
| `django__django-11066` | django | `RenameContentType` saves to the default DB instead of the one being migrated | add `using=db` to one `save()` call | 4 tests, **1 failure** |
| `sympy__sympy-18189` | sympy | `diophantine(..., permute=True)` result depends on the order of `syms` | pass `permute` through a recursive call | 42 passed, **1 failed** |

Why these three:

- **They come from the exam pool** (`SEED_POOL` in the moulinette), so they are
  the tasks the agent is graded on, and they are known to be solvable.
- **Two repositories, three difficulty profiles.** 13480 is the easiest (the
  bad name is in the traceback). Django 11066 needs the agent to understand
  multi-database routing. 18189 is the hardest: the edit is one line, but the
  agent has to find *which* recursive call drops `permute` in a 3,000-line
  module. This spread is what separates the models.
- **Practical reasons.** Their Docker images were already pulled, and their
  evaluation scripts run in under 10 s, so `run_tests()` is cheap. That makes
  the "tests first pass" metrics meaningful. We left out `pydata__xarray-4629`
  and `scikit-learn__scikit-learn-13439` to keep a full matrix within the
  free-tier daily quotas.

We measured each baseline by running the task's evaluation script in a clean
container. Every task starts with exactly **one** failing test, which is the
issue's test.

---

## 2. Results

*Iterations* = LLM steps. *Wall* = real time for the whole agent process,
including container start, tool calls and test runs. It is measured by
`benchmark/run.py`. (`total_time_seconds` in `solution.json` only sums LLM
latency.)

| Model | Task | Result | Iterations | Input tokens | Output tokens | Wall (s) | Agent stop reason |
|---|---|:-:|---:|---:|---:|---:|---|
| gemini-3.5-flash-lite | sympy-13480 | **PASS** | 6 | 16,326 | 275 | 37 | final_answer |
| gemini-3.5-flash-lite | django-11066 | **PASS** | 3 | 10,512 | 193 | 22 | final_answer |
| gemini-3.5-flash-lite | sympy-18189 | **PASS** | 25 | 223,251 | 5,438 | 161 | final_answer |
| gemini-3.5-flash | sympy-13480 | **PASS**¹ | 10 | 62,798 | 10,000 | 215 | output budget exhausted |
| gemini-3.5-flash | django-11066 | **PASS** | 19 | 94,750 | 1,430 | 112 | final_answer |
| gemini-3.5-flash | sympy-18189 | FAIL | 18 | 143,250 | 10,000 | 423 | output budget exhausted, empty patch |
| openai/gpt-oss-120b | sympy-13480 | CRASH | 0 | 0 | 0 | 37 | HTTP 429 (TPM) on all 3 keys |
| openai/gpt-oss-120b | django-11066 | CRASH | 0 | 0 | 0 | 16 | HTTP 429 (TPM) on all 3 keys |
| openai/gpt-oss-120b | sympy-18189 | CRASH | 0 | 0 | 0 | 38 | HTTP 429 (TPM) on all 3 keys |
| openai/gpt-oss-20b | sympy-13480 | CRASH | 0 | 0 | 0 | 2 | HTTP 400 "model called a tool" |
| openai/gpt-oss-20b | django-11066 | CRASH | 0 | 0 | 0 | 1 | HTTP 400 "model called a tool" |
| openai/gpt-oss-20b | sympy-18189 | CRASH | 0 | 0 | 0 | 2 | HTTP 400 "model called a tool" |
| qwen/qwen3.8-27b | sympy-13480 | **PASS** | 5 | 13,229 | 284 | 16 | final_answer |
| qwen/qwen3.8-27b | django-11066 | **PASS** | 4 | 11,545 | 227 | 10 | final_answer |
| qwen/qwen3.8-27b | sympy-18189 | **PASS** | 4 | 12,040 | 222 | 25 | final_answer |
| nemotron-3-ultra (OR free) | sympy-13480 | **PASS**¹ | 30 | 128,321 | 2,813 | 205 | iteration limit |
| nemotron-3-ultra (OR free) | django-11066 | **PASS** | 8 | 29,998 | 1,017 | 67 | final_answer |
| nemotron-3-ultra (OR free) | sympy-18189 | FAIL | 30 | 226,310 | 3,439 | 300 | iteration limit, empty patch |

¹ The model fixed the bug but never called `final_answer`. When the budget runs
out, the orchestrator submits the current `get_patch()`, and that patch passed.
Without that safety net these runs would have scored FAIL.

### Totals per model (3 tasks)

| Model | Solved | Iterations | Input tokens | Output tokens | Wall (s) |
|---|:-:|---:|---:|---:|---:|
| **qwen/qwen3.8-27b** | **3/3** | **13** | **36,814** | **733** | **51** |
| gemini-3.5-flash-lite | 3/3 | 34 | 250,089 | 5,906 | 220 |
| gemini-3.5-flash | 2/3¹ | 47 | 300,798 | 21,430 | 750 |
| nemotron-3-ultra (OR free) | 2/3¹ | 68 | 384,629 | 7,269 | 572 |
| openai/gpt-oss-120b | 0/3 | – | – | – | – |
| openai/gpt-oss-20b | 0/3 | – | – | – | – |

Excluding the crashes, 4 models × 3 tasks = 12 runs, of which 10 resolved the
issue. Two of those 10 passed only through the end-of-budget auto-submit.

---

## 3. Provider reliability

- *Requests* counts successful LLM responses, one per step.
- *Retries* counts failed attempts (429 / 5xx / timeouts / errors) before a
  request succeeded. This is `StepMetrics.retries` summed over all steps.
- *Request availability* = successful responses / (successful responses +
  retries + attempts that failed outright and crashed the run).
- *Run availability* = runs that were not stopped by a provider error.

| Model / provider | Requests | Avg latency / request | Median latency | Retries | Request availability | Run availability | Models seen in steps |
|---|---:|---:|---:|---:|---:|---:|---|
| qwen3.8-27b / Groq | 13 | **740 ms** | 566 ms | 5 | **72%** | 3/3 | qwen/qwen3.8-27b |
| gemini-3.5-flash-lite / AI Studio | 34 | 1,990 ms | 1,770 ms | 35 | 49% | 3/3 | gemini-3.5-flash-lite |
| gemini-3.5-flash / AI Studio | 47 | 13,570 ms | 4,242 ms | 32 | 60% | 3/3 | gemini-3.5-flash |
| nemotron-3-ultra / OpenRouter | 68 | 5,231 ms | 3,143 ms | 86 | 44% | 3/3 | nemotron-3-ultra-550b-a55b:free |
| gpt-oss-120b / Groq | 0 | – | – | 3 per run, then crash | 0% | **0/3** | – |
| gpt-oss-20b / Groq | 0 | – | – | 1 per run, then crash | 0% | **0/3** | – |

The retries are mostly **dead keys in the rotation**, not provider outages.
After the benchmark we tested each key once:

| Provider | Key #1 | Key #2 | Key #3 |
| --- | --- | --- | --- |
| Google AI Studio | 429 (quota used up) | OK | OK |
| Groq | OK | OK | OK |
| OpenRouter | 429 `free-models-per-day` | 429 `free-models-per-day` | OK |

`LLMClient` always starts from key #1. So every Gemini request paid one 429
before key #2 answered, which explains about 1 retry per request for both Gemini
models. On OpenRouter, keys #1 and #2 hit the daily free-model cap during the
run, so later requests paid two retries each. Only Groq's keys were all
healthy.

Provider notes:

- **Groq / gpt-oss-120b: unusable on the free tier with our agent.** The free
  tier allows 8,000 tokens per minute per key, and one of our requests is about
  4,500 tokens (system prompt + task + history). After two requests the minute
  is spent. Our back-off waits at most 5 s per key, while Groq asks for 8–21 s.
  So all three keys fail within seconds and the run aborts on the first
  request. All three runs crashed.
- **Groq / gpt-oss-20b: incompatible.** At temperature 0 the model emits a
  native (harmony-format) tool call instead of a ```` ```python ```` block.
  Groq rejects that with `HTTP 400 – Tool choice is none, but model called a
  tool`. On a 400 our client moves on instead of retrying another key, so the
  run dies on step 1, every time. A different provider would not fix this; the
  model itself does not fit a code-as-action agent.
- **Groq / qwen3.8-27b: the best provider experience.** 740 ms on average, all
  keys healthy, few retries. It stays under the TPM limit only because it
  finishes in 4–5 requests.
- **AI Studio / gemini-3.5-flash: long tail.** The median is 4.2 s, but the
  mean is 13.6 s: some requests took over a minute, because hidden thinking is
  generated before any visible text.
- **OpenRouter free tier: a daily request cap (per key), not a rate.** It is
  fine for a few runs a day but cannot carry an exam session plus development.

---

## 4. Intermediary metrics

These metrics were extracted from the `steps` of each `solution.json` by
`benchmark/analyze.py`, then checked by hand against the step-by-step
transcripts. Step numbers are 1-based. Every task's baseline has exactly
**one** failing test, so "failures first drop below baseline" and "tests
first pass" fall on the same step. Both columns are shown anyway.

| Model | Task | Patched file | 1st read/edit of that file | 1st edit of that file | Failures first < baseline | Tests first pass | `final_answer` step | **Pass → submit gap** |
|---|---|---|---:|---:|---:|---:|---:|---:|
| qwen3.8-27b | 13480 | `functions/elementary/hyperbolic.py` | **1** | 2 | 3 | 3 | 5 | 2 |
| qwen3.8-27b | 11066 | `contrib/contenttypes/management/__init__.py` | **1** | 2 | 3 | 3 | 4 | **1** |
| qwen3.8-27b | 18189 | `solvers/diophantine.py` | **1** | 2 | 3 | 3 | 4 | **1** |
| flash-lite | 13480 | `functions/elementary/hyperbolic.py` | 3 | 4 | 4 | 4 | 6 | 2 |
| flash-lite | 11066 | `contrib/contenttypes/management/__init__.py` | 1 | 1 | 2 | 2 | 3 | **1** |
| flash-lite | 18189 | `solvers/diophantine.py` | 4 | 21 | 23 | 23 | 25 | 2 |
| gemini-3.5-flash | 13480 | `functions/elementary/hyperbolic.py` | 3 | 5 | 10 | 10 | never (budget) | – |
| gemini-3.5-flash | 11066 | `contrib/contenttypes/management/__init__.py` | 3 | 8 | 16 | 16 | 19 | 3 |
| gemini-3.5-flash | 18189 | (gold: `solvers/diophantine.py`) | 4 | never | never | never | never | – |
| nemotron-3-ultra | 13480 | `functions/elementary/hyperbolic.py` | 1 | 2 | 3 | 3 | never (30 its) | **27 wasted** |
| nemotron-3-ultra | 11066 | `contrib/contenttypes/management/__init__.py` | 2 | 3 | 7 | 7 | 8 | **1** |
| nemotron-3-ultra | 18189 | (gold: `solvers/diophantine.py`) | 3 | never | never | never | never | – |

*Pass → submit gap* = `final_answer` step − first passing `run_tests` step.
Rule 8 of our system prompt asks the model to check `get_patch()` in its own
block before `final_answer`, so **1 is the best possible under our prompt**,
and 2 means one extra check step.

### What the metrics show

**Exploration efficiency.** No model had trouble *finding* the file. Every
model that made progress read the right file within 4 steps, often at step 1,
because the issue text names the function. The models differ in **time from
reading to a correct edit**:

- qwen: edit at step 2 on all three tasks. It reads one 20-line window and
  edits it.
- flash-lite needed 17 steps between reading `diophantine.py` (step 4) and a
  working edit (step 21) on 18189. Four of those steps were `SyntaxError`s from
  pasting raw indented source as code, and several were re-reads.
- nemotron read `diophantine.py` at step 3 on 18189 and **never edited it**. It
  spent the remaining 27 steps re-reading the file and searching the *test*
  file for the issue number.
- gemini-3.5-flash on 18189 produced three empty responses (steps 1–3, all
  output went to hidden thinking), then three `SyntaxError` steps. It ran out
  of output tokens before its first valid edit.

**Partial progress.** For the models that solved a task, failures went from 1
to 0 within one `run_tests()` after the edit. None of them broke other tests
along the way. The only partial-progress pattern we saw was *no* progress:
flash-lite on 18189 ran the tests three times at 1 failure (steps 2, 14, 18)
before its edit at step 21.

**Submission discipline.**

- qwen, flash-lite, and nemotron on django all submitted within 1–2 steps of
  green tests.
- **nemotron on 13480 is the worst case.** Tests passed at step 3, then it
  spent 27 iterations without submitting. From step 5 it wrote shell commands
  (`cd /testbed && python -c "..."`) inside the Python block, got a
  `SyntaxError`, and at temperature 0 sent the *same* invalid reply 20 times
  in a row (steps 11–30, byte-identical).
- **gemini-3.5-flash on 13480** passed at step 10, with 10,000 output tokens
  already spent. Its hidden thinking averaged about 1,000 tokens per step.

---

## 5. Ablation study: system prompt v1 → v2

**Change.** Commit `9e91bc7` had a system prompt with rules 1–6. Commit
`b50d76f` added rules 7–10 after failures we saw in moulinette tests:

> 7. Keep each block small (1–3 tool calls) … never chain steps that depend on a result you have not read yet.
> 8. NEVER call `final_answer` in the same block as `edit_file` … An empty patch is rejected.
> 9. Defining or redefining a Python function … does NOT change the repository.
> 10. Do NOT edit test files … `run_tests()` takes no arguments.

Nothing else changed: same model (`gemini-3.5-flash-lite`), same three tasks,
same code, same limits. The v1 prompt is kept at
`benchmark/prompts/swe_system_prompt_v1.txt` and selected with
`AGENT_SWE_PROMPT`. *v2* below is the run from §2.

| Task | Prompt | Result | Iter | Input tok | Output tok | Wall (s) | 1st touch | Tests first pass | Pass → submit |
|---|---|:-:|---:|---:|---:|---:|---:|---:|---:|
| sympy-13480 | v1 | PASS | 11 | 38,116 | 1,080 | 55 | 6 | 9 | 2 |
| sympy-13480 | **v2** | PASS | **6** | **16,326** | **275** | **37** | 3 | 4 | 2 |
| django-11066 | v1 | PASS | 13 | 58,538 | 1,304 | 53 | 1 | **never ran**² | – |
| django-11066 | **v2** | PASS | **3** | **10,512** | **193** | **22** | 1 | 2 | 1 |
| sympy-18189 | v1 | PASS | **8** | **25,900** | **1,171** | **33** | 5 | **never ran** | – |
| sympy-18189 | **v2** | PASS | 25 | 223,251 | 5,438 | 161 | 4 | 23 | 2 |
| **Total** | v1 | 3/3 | 32 | 122,554 | 3,555 | 141 | | task tests green before submit: **1/3** | |
| **Total** | v2 | 3/3 | 34 | 250,089 | 5,906 | 220 | | task tests green before submit: **3/3** | |

² All three of its `run_tests` calls before the edit errored or showed the
baseline failure. After the edit it never called `run_tests()`. Instead it
ran Django's existing suite through `run_command` (570 tests OK). That suite
does not contain the issue's new test, which only the evaluation script adds.

Rule violations, counted from the steps (`sandbox_input` / `sandbox_output`):

| Behaviour (rule) | v1 (32 steps) | v2 (34 steps) |
| --- | ---: | ---: |
| `run_tests(...)` called with arguments (rule 10): errors out, no test signal | 5 | 1 |
| `final_answer` with an **empty patch**, rejected by the orchestrator (rule 8) | 2 | 0 |
| Code block that printed nothing (rule 9 / rule 3) | 6 | 1 |

**Reading the result:**

- **Pass rate did not change (3/3 both ways).** On these tasks the v1 failure
  modes were covered by the orchestrator's guards: an empty-patch
  `final_answer` is rejected and the model gets another turn.
- **On two of three tasks v2 is far cheaper:** 2–5.5× fewer iterations and
  input tokens. In v1 the model wasted steps calling `run_tests("…")` with
  arguments, writing code that printed nothing, and calling `final_answer`
  before making any edit.
- **On sympy-18189, v1 was cheaper.** That is not because the prompt helped.
  In v1 the model edited the right line on its first try at step 6 and
  submitted at step 8 *without ever running the tests* (its only `run_tests`
  call had arguments and errored). In v2 it spent 17 steps getting the edit
  syntactically right (see §4), but submitted only after seeing 0 failures.
  With one run per cell, we read this as luck on where the first edit landed,
  not as an effect of the prompt.
- **The difference that matters is verified submissions.** With v2 the agent
  saw the task's own tests pass before submitting on 3/3 tasks; with v1 on only
  1/3. v1's other two passes were submissions it had not checked against the
  task's tests, and they happened to be right. We keep v2.

---

## 6. Conclusions

### Final pipeline

1. **Primary: `qwen/qwen3.8-27b` on Groq.**
   - The only model that solved 3/3 with a correct, verified `final_answer`
     every time.
   - The cheapest: 13 iterations, 37k input and 733 output tokens for all
     three tasks. That is about 15% of flash-lite's input tokens and 10% of
     nemotron's.
   - The fastest: 51 s of wall time for all three tasks, 740 ms per request.
   - Its exploration (edit at step 2) and submission discipline (gap 1–2) were
     the best of all models.
   - The risk is Groq's per-minute token limit. Qwen stays under it because it
     finishes in about 4 requests; a long run would hit it.
2. **Fallback: `gemini-3.5-flash-lite` on AI Studio.**
   - Also 3/3. It is slower to converge on harder tasks (25 iterations on
     18189) but disciplined (gap 1–2).
   - Its quota is on a different provider, so a Groq rate limit does not
     affect it.
   - It is non-reasoning, so no hidden tokens eat the 10k output budget.
3. **Last resort: `nemotron-3-ultra:free` on OpenRouter.**
   - Only when both of the above are unavailable. It solves easy tasks but
     loops (see below), and the OpenRouter free tier has a daily cap.

We have not made this switch yet: `DEFAULT_MODEL` in `llm/agent.py` is still
`gemini-3.5-flash-lite`. Making qwen the default and moving flash-lite to the
first fallback entry is a 2-line change.

### Models to disregard

- **`openai/gpt-oss-20b`: drop.** Structurally incompatible. It answers with
  native tool calls, which Groq rejects with HTTP 400 before any step runs.
  0/3, crashing in 1–2 s every time.
- **`openai/gpt-oss-120b` (Groq free tier): drop.** 0/3. Each request is about
  4.5k tokens, so the free tier's 8k-tokens-per-minute limit cannot fit even
  two consecutive requests. The model's ability was never tested; this is a
  provider and quota result. It could be reconsidered on a paid tier, or with
  a back-off that honours `retry-after`.
- **`gemini-3.5-flash`: drop for this agent.** 2/3, and one of the two passes
  only came from the auto-submit. It is a reasoning model: hidden thinking
  used up the whole 10,000-token output budget on two of three tasks
  (550–1,000 tokens per step). It also returned empty visible answers (5 steps across
  two runs), and its mean latency is 13.6 s. It cost the most of all models
  (21k output tokens, 750 s).
- **`nemotron-3-ultra:free`: keep only as last resort.** 2/3, one pass via
  auto-submit, and the highest input cost (385k tokens). At temperature 0 it
  can repeat the same invalid output until the iteration limit (20 identical
  steps on 13480).

### Agent changes suggested by this data

- **Key rotation should remember the last working key.** Starting every
  request at key #1 wasted 35 of flash-lite's 69 request attempts on a key
  that was known to be exhausted.
- **Honour `retry-after` on 429**, at least on the primary provider, instead of
  capping the back-off at 5 s.
- **Detect repeated identical outputs** (nemotron) and raise the temperature,
  or inject a corrective message, after two repeats.
- **Keep the end-of-budget auto-submit.** It turned two runs that would have
  failed into passes.
