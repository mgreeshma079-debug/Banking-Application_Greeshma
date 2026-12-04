"""Versioned prompt templates loaded from the prompts/ folder (YAML, never hard-coded).

Layout: prompts/<name>/<version>.yaml with keys
  name, version, description, output (json|text), defaults{temperature,top_p,max_tokens},
  system, few_shot[{user, assistant}], user_template
Placeholders use {{double_braces}} and are substituted literally (no str.format), so JSON in
templates and user text containing braces cannot break or inject into rendering.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

from .config import settings


@dataclass
class PromptTemplate:
    name: str
    version: str
    description: str
    system: str
    user_template: str
    output: str = "text"
    few_shot: list[dict] = field(default_factory=list)
    defaults: dict = field(default_factory=dict)

    @property
    def id(self) -> str:
        return f"{self.name}@{self.version}"

    def render(self, **variables: str) -> list[dict]:
        messages = [{"role": "system", "content": self.system.strip()}]
        for ex in self.few_shot:
            messages.append({"role": "user", "content": ex["user"].strip()})
            messages.append({"role": "assistant", "content": ex["assistant"].strip()})
        user = self.user_template
        for key, value in variables.items():
            user = user.replace("{{" + key + "}}", str(value))
        messages.append({"role": "user", "content": user.strip()})
        return messages


@lru_cache(maxsize=64)
def load(name: str, version: str) -> PromptTemplate:
    path = Path(settings.prompts_dir) / name / f"{version}.yaml"
    if not path.exists():
        raise FileNotFoundError(f"Prompt template not found: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return PromptTemplate(name=data["name"], version=str(data["version"]), description=data.get("description", ""),
                          system=data["system"], user_template=data["user_template"], output=data.get("output", "text"),
                          few_shot=data.get("few_shot") or [], defaults=data.get("defaults") or {})


def catalogue() -> list[dict]:
    root = Path(settings.prompts_dir)
    out = []
    for f in sorted(root.glob("*/*.yaml")):
        t = load(f.parent.name, f.stem)
        out.append({"name": t.name, "version": t.version, "file": f"{f.parent.name}/{f.name}", "output": t.output,
                    "few_shot_examples": len(t.few_shot), "description": t.description})
    return out
