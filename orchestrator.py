from models.models import MBPPTaskInput, SWEBenchTaskInput, StepMetrics, SolutionOutput
from sandbox.executor import SandboxExecutor, SandboxConfig
from sandbox.stdio_client import stdio_tools
from llm.prompts import swe_prompt, mbpp_prompt
from docker_manager.manager import DockerManager
from typing import Dict, List, Optional
from sandbox.config import read_config
from llm.extractor import extract_code
from dataclasses import dataclass
from llm.agent import LLMClient
from pathlib import Path
import re
import textwrap
import tempfile
import asyncio
import json
import sys
import os


@dataclass
class AgentLimits:
    max_iterations: int
    max_input_tokens: int
    max_output_tokens: int
    timeout_seconds: float
    per_step_max_tokens: int

MBPP_LIMITS = AgentLimits(
    max_iterations=10,
    max_input_tokens=6_000,
    max_output_tokens=1_500,
    timeout_seconds=120.0,
    per_step_max_tokens=450,
)

SWEBENCH_LIMITS = AgentLimits(
    max_iterations=30,
    max_input_tokens=300_000,
    max_output_tokens=10_000,
    timeout_seconds=900.0,
    per_step_max_tokens=1_500,
)

def _compact_history(messages, keep_last=6, max_chars=1200):
    """Shorten old tool observations in place (system/task prompts untouched)."""
    marker = "\n[... older output trimmed to save tokens; re-run the tool if you need it ...]"
    for m in messages[2:-keep_last] if len(messages) > keep_last + 2 else []:
        # Only "role"/"content" keys: these dicts are sent to the API as-is.
        if m["role"] == "user" and len(m["content"]) > max_chars and not m["content"].endswith(marker):
            m["content"] = m["content"][: max_chars // 3] + marker


class Orchestrator():
    def __init__(self, type: str, task: MBPPTaskInput | SWEBenchTaskInput, model_name, api_url, task_file):
        self.benchmark = type
        self.task:MBPPTaskInput | SWEBenchTaskInput = task
        self.solution: SolutionOutput | None = None
        self.model_name = model_name
        self.api_url = api_url
        self.task_file = task_file

    async def answer(self):
        if (self.benchmark == "mbpp"):
            return await self.answermbpp()
        elif (self.benchmark == "swe"):
            return await self.answerswe()
        else:
            print("batata")
            exit(1)

    async def answermbpp(self):
        solution_dict = {
            "task_id": str(self.task.task_id),
            "benchmark": "mbpp",
            "success": False,
            "solution": "",
            "system_prompt": "",
            "iterations": 0,
            "total_requests": 0,
            "total_input_tokens": 0,
            "total_output_tokens": 0,
            "total_time_seconds": 0.0,
            "steps": [],
            "error": None
        }
        config = SandboxConfig()
        executor = SandboxExecutor(config)
        curr_step = 1
        client = LLMClient(self.model_name, self.api_url, MBPP_LIMITS.timeout_seconds, MBPP_LIMITS.per_step_max_tokens)
        system_prompt, mbpp_user_prompt = mbpp_prompt(self.task)
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": mbpp_user_prompt},
        ]
        while True:
            remaining_output = MBPP_LIMITS.max_output_tokens - solution_dict["total_output_tokens"]
            # Below ~60 tokens the model cannot write a function anyway.
            if remaining_output < 60:
                solution_dict["error"] = "Max output tokens exceeded"
                break
            # Input tokens are cumulative across requests and every request
            # resends the history, so keep only the task + the latest attempt.
            if len(messages) > 4:
                messages = messages[:2] + messages[-2:]
            # Stop BEFORE a request that would push us over the input budget
            # (rough estimate: ~3 characters per token, on the safe side).
            estimated_input = sum(len(m["content"]) for m in messages) // 3 + 50
            if solution_dict["total_input_tokens"] + estimated_input > MBPP_LIMITS.max_input_tokens:
                solution_dict["error"] = "Max input tokens exceeded"
                break
            step_max_tokens = min(MBPP_LIMITS.per_step_max_tokens, remaining_output)
            sol = client.llm_asker(messages, max_tokens=step_max_tokens)
            messages.append({"role": "assistant", "content": sol.answer or ""})

            code, warning = extract_code(sol.answer or "")
            result = None
            if code is None:
                sandbox_output = warning or "Extraction failed"
            else:
                # [MCP]: Inject `run_tests` from `mcp_tools_mbpp.py` and detect
                # `final_answer(solution_code)` calls from the sandbox result
                test_imports = "\n".join(self.task.test_imports)
                test_cases = "\n".join(self.task.test_list)
                test_code = "\n\n".join([
                    test_imports,
                    code,
                    test_cases,
                    'print("ALL TESTS PASSED")'
                ])
                async with stdio_tools("uv run python3 mcp_tools_mbpp.py --task-file " + self.task_file) as session:
                    tools = (await session.list_tools()).tools
                    executor.start_repl(tools)
                    try:
                        result = await executor.execute_repl(test_code, session)
                    finally:
                        executor.stop_repl()
                status = getattr(result.status_code, "value", result.status_code)
                sandbox_output = "\n".join([
                    f"Execution status: {status}",
                    "STDOUT:",
                    result.stdout or "",
                    "STDERR:",
                    result.stderr or "",
                    "ERROR:",
                    result.error_message or "None"
                ])
            step_metr = StepMetrics(
                step=curr_step,
                input_tokens=sol.input_tokens,
                output_tokens=sol.output_tokens,
                request_time_ms=sol.request_time_ms,
                api_url=sol.url,
                model_name=sol.model_name,
                llm_output=sol.answer or "",
                sandbox_input=code or "",
                sandbox_output=sandbox_output,
                retries=1
            )
            solution_dict["iterations"] = curr_step
            curr_step += 1
            solution_dict["total_requests"] += 1 + sol.retries
            solution_dict["total_input_tokens"] += step_metr.input_tokens
            solution_dict["total_output_tokens"] += step_metr.output_tokens
            solution_dict["total_time_seconds"] += (step_metr.request_time_ms / 1000)
            solution_dict["steps"].append(step_metr)

            # [MCP]: Set `solution_dict["success"] = True` and `solution_dict["solution"] = final_answer_value`
            # once `final_answer(...)` is called inside the sandbox.


            if result is not None:
                status_value = getattr(result.status_code, "value", result.status_code)
                if (str(status_value).lower() == "success" and "ALL TESTS PASSED" in (result.stdout or "")):
                    solution_dict["success"] = True
                    solution_dict["solution"] = code
                    break
            feedback = [
                "Your previous solution failed during execution.",
                "",
                "Here is the sandbox output:",
                "",
                sandbox_output,
                "",
            ]
            # A NameError on a *test* line (e.g. `math` in `assert math.isclose(...)`)
            # means the solution must import that module, not that the function is wrong.
            err = (result.error_message or "") if result is not None else ""
            missing = re.search(r"NameError: name '(\w+)' is not defined \(line \d+: (.*)\)$", err)
            if missing and missing.group(2) in [t.strip() for t in self.task.test_list]:
                feedback += [
                    f"NOTE: the failing line is a TEST, not your function. The test uses `{missing.group(1)}`,",
                    "and the tests run in the same file right after your code.",
                    f"Your function may be correct: add `import {missing.group(1)}` at the top of your solution.",
                    "",
                ]
            if sol.output_tokens >= step_max_tokens:
                feedback += [
                    f"Your reply was CUT OFF at the {step_max_tokens}-token limit, so the code was incomplete.",
                    "Reply much shorter: one short Thought line, then only the function code.",
                    "",
                ]
            feedback += [
                "Please analyze the error, fix your implementation,",
                "and provide the complete corrected solution."
            ]
            messages.append({"role": "user", "content": "\n".join(feedback)})
            if solution_dict["iterations"] >= MBPP_LIMITS.max_iterations:
                solution_dict["error"] = "Max iterations exceeded"
                break
            if solution_dict["total_input_tokens"] >= MBPP_LIMITS.max_input_tokens:
                solution_dict["error"] = "Max input tokens exceeded"
                break
            if solution_dict["total_output_tokens"] >= MBPP_LIMITS.max_output_tokens:
                solution_dict["error"] = "Max output tokens exceeded"
                break
            if solution_dict["total_time_seconds"] >= MBPP_LIMITS.timeout_seconds:
                solution_dict["error"] = "Time exceeded"
                break

        solution_dict["system_prompt"] = system_prompt
        final_result = SolutionOutput(**solution_dict)
        if not final_result.error:
            final_result.error = "Worked perfectly"
        if not final_result.solution:
            final_result.solution = "No solution"
        print(final_result.error)
        print(final_result.solution)
        print(len(final_result.steps))
        print(f'\n\n\n\n{final_result.success}')
        print(self.task.test_list)
        return final_result


    async def answerswe(self):
        solution_dict = {
            "task_id": self.task.instance_id,
            "benchmark": "swebench",
            "success": False,
            "solution": "",
            "system_prompt": "",
            "iterations": 0,
            "total_requests": 0,
            "total_input_tokens": 0,
            "total_output_tokens": 0,
            "total_time_seconds": 0.0,
            "steps": [],
            "error": None,
        }
        config = SandboxConfig(max_execution_time_seconds=300)
        executor = SandboxExecutor(config)
        curr_step = 1
        client = LLMClient(self.model_name, self.api_url, SWEBENCH_LIMITS.timeout_seconds, SWEBENCH_LIMITS.per_step_max_tokens)
        system_prompt, swe_user_prompt = swe_prompt(self.task)
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": swe_user_prompt},
        ]

        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False, encoding="utf-8") as tf:
            tf.write(self.task.model_dump_json())
            temp_task_path = tf.name

        mcp_script = Path(__file__).resolve().parent / "mcp_tools_swebench.py"
        server_cmd = f"{sys.executable} {mcp_script} --task-file {temp_task_path}"

        try:
            async with stdio_tools(server_cmd) as session:
                tools_response = await session.list_tools()
                tools = tools_response.tools

                while True:
                    remaining_output = (
                        SWEBENCH_LIMITS.max_output_tokens
                        - solution_dict["total_output_tokens"]
                    )
                    if remaining_output < 100:
                        solution_dict["error"] = "Max output tokens exceeded"
                        break
                    # Input tokens are cumulative and every request resends the
                    # whole history: shrink old tool outputs, keep recent ones.
                    _compact_history(messages, keep_last=6, max_chars=1200)
                    estimated_input = sum(len(m["content"]) for m in messages) // 3 + 200
                    if solution_dict["total_input_tokens"] + estimated_input > SWEBENCH_LIMITS.max_input_tokens:
                        solution_dict["error"] = "Max input tokens exceeded"
                        break
                    sol = client.llm_asker(
                        messages,
                        max_tokens=min(SWEBENCH_LIMITS.per_step_max_tokens, remaining_output),
                    )
                    raw_llm_output = sol.answer or ""
                    messages.append({"role": "assistant", "content": raw_llm_output})

                    code, warning = extract_code(raw_llm_output)

                    result = None
                    if code is None:
                        sandbox_output = warning or "Extraction failed"
                    else:
                        executor.start_repl(tools)
                        try:
                            result = await executor.execute_repl(code, session)
                        finally:
                            executor.stop_repl()
                        status = getattr(result.status_code, "value", result.status_code)
                        sandbox_output = "\n".join([
                            f"Execution status: {status}",
                            "STDOUT:",
                            result.stdout or "",
                            "STDERR:",
                            result.stderr or "",
                            "ERROR:",
                            result.error_message or "None"
                        ])
                        if warning:
                            sandbox_output = "\n".join([warning, sandbox_output])

                    step_metr = StepMetrics(
                        step=curr_step,
                        input_tokens=sol.input_tokens,
                        output_tokens=sol.output_tokens,
                        request_time_ms=sol.request_time_ms,
                        api_url=sol.url,
                        model_name=sol.model_name,
                        llm_output=raw_llm_output,
                        sandbox_input=code or "",
                        sandbox_output=sandbox_output,
                        retries=sol.retries,
                    )

                    solution_dict["steps"].append(step_metr)
                    solution_dict["iterations"] = curr_step
                    solution_dict["total_requests"] += 1 + sol.retries
                    solution_dict["total_input_tokens"] += step_metr.input_tokens
                    solution_dict["total_output_tokens"] += step_metr.output_tokens
                    solution_dict["total_time_seconds"] += step_metr.request_time_ms / 1000.0

                    rejected_answer = None
                    if result is not None and result.final_answer is not None:
                        patch = str(result.final_answer)
                        if "diff --git" in patch:
                            solution_dict["success"] = True
                            solution_dict["solution"] = patch
                            break
                        # Empty or non-diff submission: don't claim success,
                        # tell the model and let it keep working.
                        rejected_answer = (
                            "final_answer was REJECTED: the submitted patch is empty."
                            if not patch.strip() else
                            "final_answer was REJECTED: the submitted value is not a git diff "
                            "(it must start with 'diff --git')."
                        )

                    if solution_dict["iterations"] >= SWEBENCH_LIMITS.max_iterations:
                        solution_dict["error"] = "Max iterations exceeded"
                        break
                    if solution_dict["total_input_tokens"] >= SWEBENCH_LIMITS.max_input_tokens:
                        solution_dict["error"] = "Max input tokens exceeded"
                        break
                    if solution_dict["total_output_tokens"] >= SWEBENCH_LIMITS.max_output_tokens:
                        solution_dict["error"] = "Max output tokens exceeded"
                        break
                    if solution_dict["total_time_seconds"] >= SWEBENCH_LIMITS.timeout_seconds:
                        solution_dict["error"] = "Time exceeded"
                        break
                    if rejected_answer:
                        feedback = "\n".join([
                            rejected_answer,
                            "This usually means your edit_file call did not apply.",
                            "",
                            "Here is the sandbox output:",
                            "",
                            sandbox_output,
                            "",
                            "Check what edit_file printed, re-read the file with read_file,",
                            "redo the edit, and confirm print(get_patch()) shows your change",
                            "BEFORE calling final_answer(get_patch()) in a separate block.",
                        ])
                    else:
                        feedback_lines = ["Observation:", sandbox_output]
                        printed_nothing = (
                            result is not None
                            and not (result.stdout or "").strip()
                            and not result.error_message
                        )
                        if printed_nothing:
                            feedback_lines += [
                                "",
                                "NOTE: your code printed nothing. Defining functions or variables here",
                                "does NOT change the repository. Only edit_file(...) modifies files,",
                                "and you must print(...) tool results to see them.",
                            ]
                        feedback = "\n".join(feedback_lines)
                    messages.append({"role": "user", "content": feedback})

                    curr_step += 1

                # Out of budget without a final_answer: submit whatever the
                # repository diff is. The moulinette tests the patch itself.
                if not solution_dict["success"]:
                    try:
                        patch_res = await session.call_tool("get_patch", {})
                        patch = "".join(
                            getattr(c, "text", "") for c in (patch_res.content or [])
                        )
                        if "diff --git" in patch:
                            solution_dict["solution"] = patch
                    except Exception:
                        pass
        finally:

            if os.path.exists(temp_task_path):
                try:
                    os.remove(temp_task_path)
                except Exception:
                    pass

        solution_dict["system_prompt"] = system_prompt
        final_result = SolutionOutput(**solution_dict)
        if not final_result.error:
            final_result.error = ("Worked perfectly" if final_result.success else "Solution was not validated")

        if not final_result.solution:
            final_result.solution = "No solution"

        self.solution = final_result

        print(final_result.error)
        print(final_result.solution)
        print(len(final_result.steps))
        print(f"\n\n\n\n{final_result.success}")

        return final_result
