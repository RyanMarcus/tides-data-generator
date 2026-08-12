from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    api_key: str
    model: str = "gpt-5.4"


def load_settings(root: Path, model: str | None = None) -> Settings:
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        key_path = root / "keys.json"
        if key_path.exists():
            payload = json.loads(key_path.read_text())
            api_key = payload.get("openai")
    if not api_key:
        raise RuntimeError("OpenAI API key not found in OPENAI_API_KEY or keys.json")
    return Settings(api_key=api_key, model=model or "gpt-5.4")
