from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path.cwd()
CONFIG_PATH = ROOT / "settings.json"
EXAMPLE_PATH = ROOT / "settings.example.json"


def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    if not path.exists():
        if not EXAMPLE_PATH.exists():
            raise FileNotFoundError(f"Missing settings example: {EXAMPLE_PATH}")
        config = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
        resume_path = config.get("profile", {}).get("resume_path", "")
        if resume_path:
            from outreach_agent.profile import guess_name, read_resume
            inferred_name = guess_name(read_resume(resolve_path(resume_path)))
            if inferred_name and config["profile"].get("name") == "Your Name":
                config["profile"]["name"] = inferred_name
        path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        print(f"Created {path}. Review the local profile and Gmail settings before continuing.")
    return json.loads(path.read_text(encoding="utf-8"))


def resolve_path(value: str) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else ROOT / path
