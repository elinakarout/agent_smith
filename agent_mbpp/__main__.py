from models.models import MBPPTaskInput, SolutionOutput
from orchestrator import Orchestrator
from llm.agent import DEFAULT_MODEL, DEFAULT_PROVIDER_URL
from pathlib import Path
from pydantic import ValidationError
import argparse
import asyncio
import json

def run_model(model_name: str, provider_url: str):
    pass

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run an MBPP task using an agent."
    )

    parser.add_argument(
        "--task-file",
        type=Path,
        required=True,
        help="Path to the MBPP task input JSON file."
    )

    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Path where the output will be saved."
    )

    parser.add_argument(
        "--provider-url",
        type=str,
        default=None,
        help="LLM provider API URL (optional)."
    )

    parser.add_argument(
        "--model-name",
        type=str,
        default=None,
        help="Model name (optional)."
    )

    return parser.parse_args()


async def call_orchestrator(task_file: str, output_file: str, model_name: str | None = None, provider_url: str | None = None):
    with open(task_file, 'r', encoding='utf-8') as file:
        data = json.load(file)

    task = MBPPTaskInput(**data)

    orchestrator = Orchestrator(
        type="mbpp",
        task=task,
        model_name=model_name or DEFAULT_MODEL,
        api_url=provider_url or DEFAULT_PROVIDER_URL,
        task_file=task_file
    )

    with open(output_file, "w", encoding="utf-8") as f:
        data = await orchestrator.answer() 
        json.dump(data.model_dump(), f, indent=4)


def main() -> None:
    args = parse_args()

    task_path = str(args.task_file)
    output_path = Path(args.output)
    provider_url = args.provider_url
    model_name = args.model_name

    if not task_path.endswith(".json"):
        print("Error: task is not a json file")
        return
    try:
        with open(task_path, "r") as f:
            task_data = f.read()
            task = MBPPTaskInput.model_validate_json(task_data)
    except FileNotFoundError:
        print(f"Error: Task file not found: {task_path}")
        return

    except IsADirectoryError:
        print(f"Error: Expected a file, but got a directory: {task_path}")
        return

    except ValidationError as e:
        print(f"Error: Invalid task JSON: {e}")
        return

    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)

        asyncio.run(call_orchestrator(task_path, output_path, model_name=model_name, provider_url=provider_url))

    except FileExistsError:
        print(
            "Error: The directory you are trying to create "
            "has the same name as an existing file."
        )
        return

if __name__ == "__main__":
    main()
