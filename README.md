*This project has been created as part of the 42 curriculum by student1, student2, student3.*

# Agent Smith

> Autonomous reasoning, code generation, and execution.

---

## Table of Contents

1. [Description](#description)
2. [Instructions](#instructions)
3. [System Architecture](#system-architecture)
4. [Agent Loop Explanation](#agent-loop-explanation)
5. [Sandbox Design](#sandbox-design)
6. [Tool Implementation Details](#tool-implementation-details)
7. [LLM Provider Layer](#llm-provider-layer)
8. [Benchmark Results and Analysis](#benchmark-results-and-analysis)
9. [Team & Task Split](#team--task-split)
10. [Resources](#resources)

---

## Description

**Agent Smith** is a *code agent*: an autonomous system that solves programming
tasks by repeatedly **thinking**, **writing Python code**, **running it in a
secure sandbox**, and **reading the result**, until the task is solved.

Instead of asking the model for JSON tool calls, the model writes ordinary
Python that calls tools as functions:

```python
print(search_code("def is_valid_email"))
print(read_file("/testbed/src/mail.py", 60, 75))
```

This is more expressive than JSON tool calling: variables persist between
steps, and the model can use loops and conditionals to combine several tool
calls.

The framework is evaluated on two benchmarks:

| Benchmark | What the agent must do | Output |
| --- | --- | --- |
| **MBPP** (Mostly Basic Python Problems) | Write a Python function that passes a list of `assert` tests | Function source code |
| **SWE-bench Verified** | Fix a real GitHub issue inside a real repository running in Docker | A `git diff` patch |

Key constraints of the project:

- **No agent frameworks** (LangChain, smolagents, LangGraph, CrewAI, AutoGen…):
  the orchestration loop is our own code.
- **Sandbox built with the Python standard library only** (no `RestrictedPython`):
  import allowlist, filesystem restrictions, no network, timeout, memory limit,
  restricted builtins.
- **Model Context Protocol (MCP)**: tools are served by MCP servers (stdio and
  streamable HTTP) and discovered dynamically by the sandbox.
- **Free-tier LLMs only**, with multi-key rotation and provider fallback.
- **Hard limits** per task (cumulative over all iterations):

| | MBPP | SWE-bench |
| --- | --- | --- |
| Max iterations | 10 | 30 |
| Max input tokens | 6,000 | 300,000 |
| Max output tokens | 1,500 | 10,000 |
| Timeout | 120 s | 900 s |

---

## Instructions

### Requirements

- Linux (the sandbox relies on `resource`, `signal.SIGALRM` and `fork`)
- Python **3.10+**
- [`uv`](https://docs.astral.sh/uv/) package manager
- Docker (only for SWE-bench), with the daemon running
- At least one free-tier API key (Gemini, Groq, OpenRouter…)

### Installation

```bash
git clone <this-repo> agent_smith
cd agent_smith
uv sync
```

### API keys

Copy `.env.example` to `.env` and fill in your keys. Keys are **never** hard
coded; they are read from the environment (`python-dotenv`).

```env
GEMINI_API_KEY=key_a
GROQ_API_KEY_1=key_b
GROQ_API_KEY_2=key_c
OPENROUTER_API_KEY_1=key_d
OPENROUTER_API_KEY_2=key_e
```

For each provider, both `PREFIX` and numbered `PREFIX_1`, `PREFIX_2`… are
loaded, and each value may also hold comma-separated keys. Every key found is
part of the rotation pool.

### Sandbox CLI

```bash
# Interactive sandbox (REPL), default configuration
uv run sandbox

# Custom configuration
uv run sandbox sandbox_template.json

# With MBPP tools (stdio transport)
uv run sandbox --mcp-stdio "python mcp_tools_mbpp.py" sandbox_template.json

# With an MCP server over streamable HTTP
uv run sandbox --mcp-server http://localhost:8000/mcp

# With SWE-bench tools
uv run sandbox --mcp-stdio "python mcp_tools_swebench.py" sandbox_template.json

# Non-interactive: run code from an argument or from stdin
uv run sandbox --code 'print(1 + 1)'
echo 'import os' | uv run sandbox
```

In the REPL, end a line with `\` to continue on the next one, and type
`exit()` or press `Ctrl-D` to quit. Inside the sandbox, `get_tool_manual()`
prints the documentation of all tools exposed by the connected MCP server.

### MBPP agent

```bash
# 1. Dump a task
cd moulinette
uv run moulinette_eval dump mbpp --output ../cache/mbpp_task.json

# 2. Run the agent
cd ../agent_smith
uv run python -m agent_mbpp --task-file ../cache/mbpp_task.json \
    --output ../cache/mbpp_solution.json \
    --model-name "gemini-3.5-flash-lite" \
    --provider-url "https://generativelanguage.googleapis.com/v1beta/openai/"

# 3. Validate
cd ../moulinette
uv run moulinette_eval validate mbpp ../cache/mbpp_task.json ../cache/mbpp_solution.json
```

`--model-name` and `--provider-url` are optional; without them the default
model (`gemini-3.5-flash-lite` on Google AI Studio) is used.

### SWE-bench agent

```bash
cd moulinette
uv run moulinette_eval dump swebench --output ../cache/swebench_task.json

cd ../agent_smith
uv run python -m agent_swebench --task-file ../cache/swebench_task.json \
    --output ../cache/swebench_solution.json \
    --model-name "model/name" --provider-url "https://provider.api/v1"

cd ../moulinette
uv run moulinette_eval validate swebench ../cache/swebench_task.json ../cache/swebench_solution.json
```

The agent pulls the task's Docker image (if needed), starts a container, and
always removes it at the end, even on crash or `SIGTERM`.

### Exam scripts

```bash
./exam_sandbox.sh  --student-path ./agent_smith --moulinette-path ./moulinette --env-file /path/to/.env
./exam_mbpp.sh     --student-path ./agent_smith --moulinette-path ./moulinette --env-file /path/to/.env
./exam_swebench.sh --student-path ./agent_smith --moulinette-path ./moulinette --env-file /path/to/.env
```

See [`moulinette.md`](moulinette.md) for a known issue with SWE-bench
validation under **rootless Docker** and its fix.

---

## System Architecture

### Directory layout

```
agent_smith/
├── agent_mbpp/            # CLI entry point: python -m agent_mbpp
├── agent_swebench/        # CLI entry point: python -m agent_swebench
├── orchestrator.py        # The agent loop (MBPP + SWE-bench) and the limits
├── llm/
│   ├── agent.py           # LLMClient: OpenAI-compatible calls, key rotation, fallback, telemetry
│   ├── extractor.py       # Extracts executable Python from the raw LLM output
│   ├── prompts.py         # Builds system + user prompts from the task
│   ├── mbpp_system_prompt.txt
│   └── swe_system_prompt.txt
├── sandbox/
│   ├── cli.py             # `uv run sandbox` (REPL / --code / stdin)
│   ├── executor.py        # SandboxExecutor: worker subprocess, IPC, timeouts
│   ├── security.py        # Restricted builtins, import hook, AST checks
│   ├── security_globals.py# Builtins allowlist
│   ├── permissions.py     # Path-restricted open()
│   ├── network_guard.py   # Disables socket APIs
│   ├── limits.py          # RLIMIT_AS memory limit, SIGALRM timeout handler
│   ├── final_answer.py    # Built-in final_answer() (not an MCP tool)
│   ├── tool_wrappers.py   # MCP tool -> Python callable proxies
│   ├── tool_manual.py     # Generates the tool manual from MCP schemas
│   ├── stdio_client.py    # MCP client, stdio transport
│   ├── http_client.py     # MCP client, streamable HTTP transport
│   ├── config.py          # Loads SandboxConfig from JSON
│   └── schemas.py         # SandboxConfig, ExecutionResult, ExecutionStatus
├── mcp_tools_mbpp.py      # MCP server: run_tests for MBPP
├── mcp_tools_swebench.py  # MCP server: the 9 mandatory SWE-bench tools
├── docker_manager/
│   └── manager.py         # Docker container lifecycle (pull, run, remove)
├── models/
│   └── models.py          # MBPPTaskInput, SWEBenchTaskInput, StepMetrics, SolutionOutput
├── sandbox_template.json  # Example sandbox configuration
└── pyproject.toml
```

### Component diagram

```
                     ┌───────────────────────────────────────────────┐
 task.json ────────► │  agent_mbpp / agent_swebench  (CLI, Pydantic) │
                     └───────────────────────┬───────────────────────┘
                                             ▼
┌──────────────┐   messages   ┌──────────────────────────┐
│  LLMClient   │ ◄─────────── │       Orchestrator       │ ──► solution.json
│ (llm/agent)  │ ───────────► │  loop, limits, feedback  │     (SolutionOutput)
│ key rotation │  raw output  └────────────┬─────────────┘
│  + fallback  │                           │ raw output
└──────┬───────┘                           ▼
       │ HTTPS                 ┌──────────────────────────┐
       ▼                       │   Extractor (llm/)       │
  Gemini / Groq /              └────────────┬─────────────┘
  OpenRouter / …                            │ Python code
                                            ▼
              ┌────────────────────────────────────────────────────────┐
              │ SandboxExecutor (host process)                          │
              │   AST validation ─► Pipe ─► Worker subprocess           │
              │                             ├ restricted builtins       │
              │                             ├ import allowlist          │
              │                             ├ guarded open()            │
              │                             ├ network disabled          │
              │                             ├ RLIMIT_AS + SIGALRM       │
              │                             ├ final_answer()            │
              │                             └ MCP tool proxies ─┐       │
              │   MCP ClientSession ◄──── tool call over Pipe ──┘       │
              └─────────────┬──────────────────────────────────────────┘
                            │ MCP (stdio or streamable HTTP)
                            ▼
              ┌────────────────────────────┐        docker exec
              │ mcp_tools_mbpp.py          │   ┌──────────────────────┐
              │ mcp_tools_swebench.py ─────┼──►│ SWE-bench container  │
              └────────────────────────────┘   │ /testbed, no network │
                                               └──────────────────────┘
```

Two independent security domains:

- The **sandbox** restricts what LLM-generated Python can do (imports, paths,
  network, time, memory).
- **MCP tools** run outside the sandbox, in the MCP server process. For
  SWE-bench they act inside an isolated Docker container (`network_mode="none"`,
  4 GB memory limit), and every path is checked to stay inside `/testbed`.

For SWE-bench we chose **option (b)** from the subject: the sandbox runs on the
host, and the MCP tools bridge into Docker.

### Data contracts

All inputs and outputs are Pydantic models (`models/models.py`) that match the
subject exactly: `MBPPTaskInput`, `SWEBenchTaskInput`, `StepMetrics` (one per
iteration: tokens, latency, `api_url`, `model_name`, `llm_output`,
`sandbox_input`, `sandbox_output`, `retries`) and `SolutionOutput` (totals,
the full `system_prompt`, every step, and `error`).

---

## Agent Loop Explanation

The loop lives in `orchestrator.py` (`Orchestrator.answermbpp` and
`Orchestrator.answerswe`). Each iteration is one **Thought → Code →
Observation** cycle:

```
           ┌──────────────────────────────────────────────────────┐
           ▼                                                      │
  1. Check budget (tokens left, estimated input, iterations, time)│
  2. LLM call  (system prompt + task + history, stop sequences)   │
  3. Extract Python code from the response                        │
  4. Execute in the sandbox (MCP tools reachable as functions)    │
  5. Record StepMetrics                                           │
  6. final_answer() / tests passed? ── yes ──► write SolutionOutput
           │ no                                                   │
  7. Build feedback ("Observation: …" + diagnostics) ─────────────┘
```

### 1. Prompting

`llm/prompts.py` loads the system prompt from a `.txt` file and builds the user
prompt from the task. The system prompts contain:

- the **strict output format**: `Thought:` + exactly one
  ` ```python ... ```<end_code> ` block;
- **anti-hallucination rules**: stop after `<end_code>`, never write
  `Observation:` yourself, always `print(...)` tool results;
- the **available tools** (`get_tool_manual()` and `final_answer`);
- a **methodology** (SWE-bench: explore → inspect → edit → verify → submit);
- a **worked example** of a full Thought/Code/Observation exchange.

### 2. LLM call

`LLMClient.llm_asker()` sends the history with `temperature=0` and the stop
sequences `<end_code>`, `</tool_call>`, `</invoke>`, `\nObservation:`, so the
model cannot invent tool output. Each call returns token counts, latency, the
endpoint and model actually used, and the retry count (see
[LLM Provider Layer](#llm-provider-layer)).

### 3. Code extraction

`llm/extractor.py` turns the raw output into code to run:

1. Collects every ` ```python ` / ` ```py ` / bare ` ``` ` fenced block; also
   accepts an **unclosed** block cut at `<end_code>` by the stop sequence; falls
   back to the whole response if there is no fence.
2. MBPP: if the code assigns `candidate_code = '''…'''`, the string literal is
   read with the AST (never evaluated). Otherwise top-level test harness lines
   are stripped and only definitions, imports and assignments are kept.
3. The result is parsed with `ast.parse`. On failure the model gets an explicit
   message, e.g. `[System Error: SyntaxError at line 4: …]`,
   `[System Error: No Python code found.]` or `[System Error: Empty LLM response.]`.

### 4. Execution

The code goes to `SandboxExecutor.execute_repl()`. The sandbox output is
formatted as:

```
Execution status: success | exception | timeout | memory_limit_exceeded | security_violation
STDOUT: …
STDERR: …
ERROR: …
```

### 5. Termination

- **MBPP**: the extracted function is executed together with the task's
  `test_imports` and `test_list` asserts, followed by
  `print("ALL TESTS PASSED")`. The task succeeds when execution status is
  `success` and that marker is printed. The model can also call
  `run_tests(candidate_code)` (MCP) and `final_answer(code)`.
- **SWE-bench**: the task ends when the model calls `final_answer(get_patch())`.
  The value is only accepted if it contains `diff --git`. An empty or non-diff
  submission is **rejected** with an explanation, and the loop continues. If
  the budget runs out without a valid `final_answer`, the orchestrator calls
  `get_patch()` itself and submits the current diff.

### 6. Feedback (the model is never left guessing)

| Situation | What the model is told |
| --- | --- |
| No code block / empty response / syntax error | `[System Error: …]` from the extractor, with line number |
| Timeout | `Execution status: timeout` + "Execution exceeded the maximum allowed time." (tool timeouts say "Output below is partial") |
| Truncated tool output | `[TRUNCATED: … characters omitted …]` or `[TRUNCATED: showing N of M lines. <hint>]` |
| Edit introduced a syntax error | `edit_file` reports "Edit applied, but the file now has a syntax error (line N: …)" |
| Bare `assert` failure | Exception type + failing line, e.g. `AssertionError (line 7: assert f(3) == 9)` |
| MBPP: `NameError` on a test line | Note that the test uses a module the solution must import |
| Reply cut off at the token limit | "Your reply was CUT OFF … Reply much shorter" |
| SWE-bench: code printed nothing | Reminder that defining functions does not change files; only `edit_file` does, and results must be printed |
| SWE-bench: empty patch submitted | "final_answer was REJECTED …", with steps to fix |

### 7. Budget management

The limits are defined in `AgentLimits` (`MBPP_LIMITS`, `SWEBENCH_LIMITS`).
Because input tokens are **cumulative** and each request resends the history:

- **Before** each request, the input size is estimated (~3 characters per
  token) and the loop stops if the request would exceed the budget.
- `max_tokens` per request is capped (450 for MBPP, 1,500 for SWE-bench) and
  never exceeds the remaining output budget.
- **MBPP** keeps only the system prompt, the task, and the latest
  attempt/feedback pair.
- **SWE-bench** compacts history (`_compact_history`): the last 6 messages stay
  intact; older long observations are cut to 400 characters with a note telling
  the model to re-run the tool if it needs the output again.
- After each step, iterations, tokens and time are checked again.

---

## Sandbox Design

### Isolation model: separate process

Untrusted code never runs in the agent's process. `SandboxExecutor` starts a
**persistent worker subprocess** (`multiprocessing.Process`) and talks to it
through a `multiprocessing.Pipe`:

```
 Host (SandboxExecutor)                      Worker subprocess
 ─────────────────────                       ─────────────────
 validate_code(AST)  ──── code ───────────►  exec(code, restricted_globals)
                     ◄─── mcp_tool_call ───  tool proxy (e.g. read_file(...))
 session.call_tool() ──── mcp_tool_result ►
                     ◄─── ExecutionResult ─  stdout, stderr, status, final_answer,
                                             picklable user variables
```

Why a subprocess:

- **Security boundary**: memory limits and network patching only affect the
  worker. The agent and the MCP client keep full access.
- **Timeouts that always work**: if the worker hangs (even in C code that
  ignores signals), the host kills it with `SIGKILL`.
- **Simple communication**: results and tool calls are small picklable
  messages over a pipe.

**State persistence**: variables persist between steps, as the subject asks.
After each block the worker sends back its picklable variables and imported
module names. If the worker has to be killed (timeout), a new one is started
and that state is restored.

### Security layers

| Requirement | Implementation | File |
| --- | --- | --- |
| **Import allowlist** | `__import__` is replaced by `restricted_import`, which only accepts modules matching `authorized_imports` (exact names, `pkg.*` for submodules). Anything else raises `ImportError` → `security_violation`. | `security.py` |
| **Restricted builtins** | `__builtins__` is an explicit allowlist (`EXECUTION_BUILTINS`). `eval`, `exec`, `compile`, `globals`, `locals`, `vars`, `getattr`, `setattr`, `delattr`, `input`, `breakpoint`, `help` and the real `open` are absent. | `security_globals.py` |
| **No sandbox escapes via introspection** | Before execution the AST is checked: any dunder attribute (`x.__class__`, `__subclasses__`, `__globals__`…) and names like `__builtins__`, `__loader__`, `__spec__` are refused. | `security.py` |
| **Filesystem restriction** | `open` is replaced by `guarded_open`: the path is resolved with `os.path.realpath` (so symlinks and `..` cannot escape) and must be inside an `allowed_directories` entry (`os.path.commonpath`). Custom `opener=` is refused. `os`, `pathlib`, `shutil` are not importable by default. | `permissions.py` |
| **No network** | In the worker, `socket.socket`, `create_connection`, `getaddrinfo`, `gethostbyname`… and their `_socket` counterparts are replaced by a stub that raises `PermissionError`. | `network_guard.py` |
| **Execution timeout** | Two layers: `signal.alarm(max_execution_time_seconds)` raises `TimeoutError` in the worker; and the host polls the pipe with a deadline and kills the worker if it does not answer. Time spent in MCP tool calls is excluded, since the timeout only applies to sandboxed code. | `limits.py`, `executor.py` |
| **Memory limit** | `resource.setrlimit(RLIMIT_AS, max_memory_mb)` in the worker; `MemoryError` → `memory_limit_exceeded`. | `limits.py` |
| **Control-flow exceptions** | `KeyboardInterrupt` and `SystemExit` are not swallowed: the worker sends a control message and the host **re-raises** them so the agent loop can shut down properly. | `executor.py` |

### Configuration

Everything is set by a Pydantic `SandboxConfig`, loaded from JSON
(`sandbox_template.json`):

```json
{
  "authorized_imports": ["math", "math.*", "collections", "collections.*", "itertools",
                         "re", "json", "typing", "typing.*", "functools", "operator",
                         "heapq", "bisect", "copy", "string", "random",
                         "datetime", "datetime.*", "array", "cmath"],
  "allowed_directories": ["/testbed", "/tmp/agent"],
  "max_execution_time_seconds": 30,
  "max_memory_mb": 512
}
```

### `final_answer`

`final_answer(answer)` is injected into the sandbox globals by the sandbox
itself. **It is not an MCP tool** and is present whichever MCP server is
connected. It raises an internal `FinalAnswerSignal`; the worker catches it and
puts the value in `ExecutionResult.final_answer`, which the orchestrator reads
to end the loop.

### MCP integration

- **Transports**: `stdio_tools(command)` starts the server as a subprocess
  (stdio); `http_tools(url)` connects to a streamable HTTP endpoint. Both
  return an initialized `mcp.ClientSession`.
- **Dynamic discovery**: `session.list_tools()` is called at start-up. For each
  tool, `tool_wrapper()` builds a Python function with the tool's name that:
  maps positional arguments to the JSON-schema properties, checks unknown,
  duplicate and missing required arguments, sends the call to the host over
  the pipe, and returns the structured result or the text content.
  **No tool name is hard-coded**, so the sandbox works with an unknown MCP
  server.
- **Sandbox manual**: `generate_tool_manual()` builds documentation (name,
  description, parameters with type and required/optional) from the server's
  schemas. It is available in the sandbox as `get_tool_manual()` (also
  `tool_manual`, `sandbox_manual`, `get_manual()`), and the system prompt tells
  the model to call it. A different server automatically produces a different
  manual.

---

## Tool Implementation Details

### MBPP server (`mcp_tools_mbpp.py`)

| Tool | Behaviour |
| --- | --- |
| `run_tests(code="", test_list=None)` | Runs `code` (or `/tmp/agent/solution.py` if empty) against the task's tests in a **separate Python process** with a 10 s timeout. A small harness loads `test_imports`, executes the solution, then runs each assert separately and reports `FAIL test i` / `ERROR test i: <type>: <msg>` and `RESULT p/n tests passed`. Returns JSON `{"success": bool, "output": str}`; output is truncated to 1,000 characters (head + tail, with a `[TRUNCATED]` note). |

The task (tests and imports) is passed to the server with `--task-file`.

### SWE-bench server (`mcp_tools_swebench.py`)

All tools run **inside the task's Docker container** through `docker exec`,
with argument lists (no shell interpolation, except in `run_command`, which is
meant to run shell commands). The container is started lazily on the first
tool call and removed by `atexit`, `SIGTERM` handling and a `finally` block.
A **local mode** (`TESTBED_PATH` set, no `--task-file`) runs the same tools on
a host directory, mapping `/testbed` paths in and out; this is useful for
testing the tools without Docker.

**Path safety** (`validate_container_path`): relative paths are resolved
against `/testbed`; `..` components are refused; the resolved real path
(symlinks followed, checked *inside* the container) must stay under `/testbed`.

| Tool | Implementation | Output format |
| --- | --- | --- |
| `read_file(filepath, start_line, end_line)` | `awk` prints the requested range. At most 400 lines per call, with a hint to continue. Validates line numbers. | `N: content` (like `cat -n`) |
| `edit_file(filepath, old_str, new_str)` | Python script in the container: counts occurrences of `old_str`. 0 → "not found, copy the text exactly", >1 → "matches N places, add context" (**no change made**), 1 → replace. Then, for `.py` files, `compile()` checks the result and reports any syntax error with its line. | Status message |
| `list_files(directory, pattern="*")` | `find -type f -name pattern`, skipping `.git`, `.venv`, `__pycache__`, `node_modules`, `.tox`, `build`, `dist`. Max 100 lines. | One absolute path per line |
| `search_code(pattern, file_pattern="*.py")` | `git grep -n -E --untracked`. If the regex is invalid or finds nothing (models often pass literal code such as `def f(self, x):`), it retries as a fixed string and says `[searched as literal text]`. Max 100 lines. | `/abs/path:line content` |
| `search_function_or_class_definition_in_code(name)` | `git grep -E` for `def name(`, `async def name(` or `class name` at the start of a line. The name must be a plain identifier. | `/abs/path:line content` |
| `find_references(name, filepath, line)` | Checks that `name` really appears on `filepath:line`, then walks all `.py` files and parses them with **`ast`**, collecting `Name`, `Attribute`, `def`/`class`, argument and import nodes matching the symbol. So matches in comments and strings are ignored. Results from the anchor file come first. | `/abs/path:line content` |
| `run_tests()` | Runs the task's `eval_script` with `bash -lc` and a 300 s timeout. Keeps 20 % head / 80 % tail of stdout (the summary is at the end), up to 5,000 characters. | `exit_code`, `--- stdout ---`, `--- stderr ---` |
| `get_patch()` | `git -c core.fileMode=false diff` in `/testbed`. | Unified diff |
| `run_command(command, workdir="/testbed")` | `bash -lc command` in a validated `workdir`, 120 s timeout (`timeout --signal=TERM`). | `exit_code`, stdout, stderr; `[TIMEOUT … partial]` if killed |

Common design choices:

- **Errors are returned as text, never raised**, so the model can read them and
  correct itself.
- **Every output is size-limited** with an explicit `[TRUNCATED …]` note and a
  hint, to protect the token budget.
- **Tools are independent of the agent loop**: they can be called from the
  sandbox CLI (`uv run sandbox --mcp-stdio "python mcp_tools_swebench.py"`) or
  from any MCP client.

### Docker manager (`docker_manager/manager.py`)

`DockerManager` wraps the Docker SDK: `pull_image()` (only if missing),
`start()` (detached container kept alive with a sleep loop, `working_dir=/testbed`,
`mem_limit=4g`, **`network_mode="none"`**, label `agent-smith=swebench`) and
`stop()` (`remove(force=True, v=True)`, safe to call twice).

---

## LLM Provider Layer

`llm/agent.py` contains `LLMClient`, which works with any **OpenAI-compatible**
endpoint (Gemini AI Studio, Groq, OpenRouter, Together, Mistral…) through the
`openai` SDK. Changing provider only means changing `--provider-url` and
`--model-name`.

- **Key pools**: keys are chosen from the URL (`openrouter` →
  `OPENROUTER_API_KEY*`, `groq` → `GROQ_API_KEY*`, `generativelanguage` →
  `GEMINI_API_KEY*`, …).
- **Rotation**: on `429` (rate limit), connection errors, timeouts and
  `401/402/403/408/5xx`, the next key is tried, with a short exponential
  backoff on rate limits.
- **Provider fallback**: if every key of the requested provider fails (or the
  model is invalid, `400/404`), the client goes through a fallback list:
  `gemini-3.5-flash-lite` → `gemini-flash-lite-latest` (Gemini) →
  `openai/gpt-oss-120b` (Groq) → `openrouter/free` (OpenRouter).
  Non-reasoning models come first, because reasoning tokens count toward the
  output limit.
- **Telemetry**: every call returns `input_tokens`, `output_tokens`,
  `request_time_ms`, `retries`, and the `url`/`model_name` **actually used**
  (which can differ from the requested ones after a fallback). These go
  straight into `StepMetrics`.

---

## Benchmark Results and Analysis

> **TODO (Student 3):** fill in this section from `BENCHMARK_REPORT.md` once
> the benchmark runs are done. The backing `solution.json` files must be
> committed to the repository. The tables below are the expected structure;
> they do not contain results yet.

### Setup

- **Models compared** (≥ 5): _TBD_
- **Tasks** (≥ 3 SWE-bench Verified tasks, same for every model): _TBD_
  (candidates suggested by the subject: `sympy__sympy-14711`,
  `sympy__sympy-13480`, `pydata__xarray-4629`)
- **Why these tasks**: _TBD_

### Results

| Model | Task | Pass | Iterations | Input tokens | Output tokens | Time (s) |
| --- | --- | --- | --- | --- | --- | --- |
| _TBD_ | _TBD_ | | | | | |

### Provider reliability

| Model / provider | Avg. response time / request | Retries | Availability |
| --- | --- | --- | --- |
| _TBD_ | | | |

### Intermediary metrics

| Model | Task | Step of first read of patched file | Step of first edit of patched file | Iterations between tests passing and `final_answer` |
| --- | --- | --- | --- | --- |
| _TBD_ | | | | |

### Ablation study

_TBD_ — one before/after change (prompt, tools or parameters), same tasks,
same model. Changes made during development that could be measured:

- explicit worked example in the system prompt vs. a vague "fix the bug" prompt;
- history compaction on vs. off (effect on input tokens);
- rejecting empty `final_answer` patches vs. accepting them.

### Conclusions

_TBD_ — the model chosen for the final pipeline and why, and which models
can be ruled out, based on the data above. The current default is
`gemini-3.5-flash-lite` (non-reasoning, so no hidden thinking tokens use up
the output budget).

---

## Team & Task Split

The work was split according to [`plan.md`](plan.md):

| Student | Role | Main responsibilities |
| --- | --- | --- |
| **student1** | Systems & Security Lead | Sandbox engine (`sandbox/`): process isolation, import allowlist, restricted builtins, filesystem guard, network block, memory and time limits, `final_answer`, exception propagation; MCP clients (stdio + HTTP), dynamic tool wrappers, tool manual generator; sandbox CLI. |
| **student2** | Agent & Orchestration Lead | LLM client (`llm/agent.py`) with multi-key rotation, provider fallback and telemetry; code extraction; system prompts; orchestrator loop (`orchestrator.py`); Pydantic models; MBPP agent and MCP server. |
| **student3** | SWE-bench & Benchmark Lead | Mandatory tools (`mcp_tools_swebench.py`); Docker integration (`docker_manager/`); SWE-bench agent; benchmark runs and `BENCHMARK_REPORT.md`. |

Integration (MCP bridge, orchestrator ↔ sandbox wiring, moulinette testing,
hardening and this README) was shared.

---

## Resources

### References

- **Code agents & ReAct**
  - Yao et al., *ReAct: Synergizing Reasoning and Acting in Language Models* (2022) — https://arxiv.org/abs/2210.03629
  - Wang et al., *Executable Code Actions Elicit Better LLM Agents* (CodeAct, 2024) — https://arxiv.org/abs/2402.01030
  - Hugging Face, *smolagents* documentation (read for ideas; not used as a dependency) — https://huggingface.co/docs/smolagents
- **Benchmarks**
  - Austin et al., *Program Synthesis with Large Language Models* (MBPP, 2021) — https://arxiv.org/abs/2108.07732
  - Jimenez et al., *SWE-bench: Can Language Models Resolve Real-World GitHub Issues?* (2023) — https://arxiv.org/abs/2310.06770
  - SWE-bench Verified and leaderboard — https://www.swebench.com
  - Yang et al., *SWE-agent: Agent-Computer Interfaces Enable Automated Software Engineering* (2024) — https://arxiv.org/abs/2405.15793
- **Model Context Protocol**
  - Specification — https://modelcontextprotocol.io
  - MCP Python SDK (FastMCP, stdio and streamable HTTP) — https://github.com/modelcontextprotocol/python-sdk
- **Python standard library (sandbox)**
  - `multiprocessing` — https://docs.python.org/3/library/multiprocessing.html
  - `resource` — https://docs.python.org/3/library/resource.html
  - `signal` — https://docs.python.org/3/library/signal.html
  - `ast` — https://docs.python.org/3/library/ast.html
  - `builtins` / `exec` — https://docs.python.org/3/library/functions.html#exec
- **Tooling & providers**
  - Pydantic — https://docs.pydantic.dev
  - uv — https://docs.astral.sh/uv/
  - Docker SDK for Python — https://docker-py.readthedocs.io
  - OpenAI Python SDK (OpenAI-compatible endpoints) — https://github.com/openai/openai-python
  - Google AI Studio OpenAI compatibility — https://ai.google.dev/gemini-api/docs/openai
  - Groq — https://console.groq.com/docs · OpenRouter — https://openrouter.ai/docs

### How AI was used

> **TODO (all students):** check and complete this section so that it matches
> what each of you actually did.

AI assistants were used as a coding partner, and every change was reviewed and
understood by the team before being merged:

- **Prompt engineering**: ideas for the system prompt rules and worked
  examples, then tested and adjusted by hand on real tasks.
- **Tool robustness**: suggestions for clearer tool error messages, output
  truncation with hints, and the literal-text fallback in `search_code`.
- **Documentation**: docstrings, type hints, and the first draft of this
  README, which the team then reviewed and edited.

The architecture (subprocess sandbox, host-side sandbox bridged to Docker
through MCP, custom loop), the security model and the choice of models were
decided by the team.
