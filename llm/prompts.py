from models.models import SWEBenchTaskInput, MBPPTaskInput
from pathlib import Path
import os

_PROMPTS_DIR = Path(__file__).resolve().parent

def swe_user_prompt(task: SWEBenchTaskInput) -> str:
    prompt = (
        f"Fix the following GitHub issue in the repository `{task.repo}` "
        f"(Instance: `{task.instance_id}`), located inside `/testbed`.\n\n"
        f"### Problem Statement\n"
        f"{task.problem_statement}\n"
    )

    if task.hints_text and task.hints_text.strip():
        prompt += f"\n### Hints\n{task.hints_text.strip()}\n"

    prompt += (
        "\nExplore the repository in `/testbed` using your tools, implement a clean fix, "
        "verify it with `run_tests()`, and submit your patch with `final_answer(get_patch())`."
    )
    return prompt

def mbpp_user_prompt(task: MBPPTaskInput) -> str:
    prompt = (
        f"Solve the following Python task:"
        f"Task Description: {task.task_definition}"
        f"Required Function Signature: {task.function_definition}\n"
        f"Test Imports:"
        f"{task.test_imports}\n"
        f"Public Test Cases to Pass:"
        f"{task.test_list}"
    )
    return prompt

def swe_prompt(task: SWEBenchTaskInput):
    prompt_path = os.getenv("AGENT_SWE_PROMPT") or (_PROMPTS_DIR / 'swe_system_prompt.txt')
    with open(prompt_path, 'r', encoding='utf-8') as file:
        system_prompt = file.read()
    return system_prompt, swe_user_prompt(task)

def mbpp_prompt(task: MBPPTaskInput):
    with open(_PROMPTS_DIR / 'mbpp_system_prompt.txt', 'r', encoding='utf-8') as file:
        system_prompt = file.read()
    return system_prompt, mbpp_user_prompt(task)
