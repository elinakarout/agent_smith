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
        client = LLMClient(self.model_name, self.api_url, MBPP_LIMITS.timeout_seconds, MBPP_LIMITS.max_input_tokens)
        system_prompt, mbpp_user_prompt = mbpp_prompt(self.task)
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": mbpp_user_prompt},
        ]
        while True:
            sol = client.llm_asker(messages)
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
            curr_step += 1
            solution_dict["iterations"] = curr_step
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
            messages.append({
                "role": "user",
                "content": "\n".join([
                    "Your previous solution failed during execution.",
                    "",
                    "Here is the sandbox output:",
                    "",
                    sandbox_output,
                    "",
                    "Please analyze the error, fix your implementation,",
                    "and provide the complete corrected solution."
                ])
            })
            if step_metr.output_tokens >= MBPP_LIMITS.per_step_max_tokens:
                solution_dict["error"] = "Max output token exceeded"
                break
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
        client = LLMClient(self.model_name, self.api_url, SWEBENCH_LIMITS.timeout_seconds, SWEBENCH_LIMITS.max_input_tokens)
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
                    sol = client.llm_asker(messages)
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

                    if result is not None and result.final_answer is not None:
                        solution_dict["success"] = True
                        solution_dict["solution"] = str(result.final_answer)
                        break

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
                    messages.append({
                        "role": "user",
                        "content": "\n".join([
                            "Your previous solution failed during execution.",
                            "",
                            "Here is the sandbox output:",
                            "",
                            sandbox_output,
                            "",
                            "Please analyze the error, fix your implementation,",
                            "and provide the complete corrected solution."
                        ])
                    })

                    curr_step += 1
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
