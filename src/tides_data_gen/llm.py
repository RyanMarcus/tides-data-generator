from __future__ import annotations

from pathlib import Path
from typing import TypeVar

from openai import OpenAI
from pydantic import BaseModel

from tides_data_gen.config import Settings

T = TypeVar("T", bound=BaseModel)


class LLM:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.client = OpenAI(api_key=settings.api_key)

    def parse(
        self,
        *,
        text_format: type[T],
        instructions: str,
        prompt: str,
        max_output_tokens: int = 8000,
    ) -> T:
        last_error: Exception | None = None
        for _attempt in range(3):
            try:
                response = self.client.responses.parse(
                    model=self.settings.model,
                    instructions=instructions,
                    input=prompt,
                    text_format=text_format,
                    max_output_tokens=max_output_tokens,
                    temperature=0.2,
                    text={"verbosity": "medium"},
                    timeout=180.0,
                )
                return response.output_parsed
            except Exception as exc:  # pragma: no cover - integration retry path
                last_error = exc
        assert last_error is not None
        raise last_error


def save_prompt(path: Path, instructions: str, prompt: str) -> None:
    path.write_text(f"# Instructions\n\n{instructions}\n\n# Prompt\n\n{prompt}\n")
