from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tides_data_gen.models import (
    ColumnGroupPlan,
    ExampleQuerySet,
    GeneratorModuleSpec,
    IntegratedSchemaBundle,
    OrganizationSchema,
)


@dataclass(frozen=True)
class OrganizationInput:
    slug: str
    name: str
    description: str
    path: Path


@dataclass(frozen=True)
class TaskInput:
    root: Path
    task_description: str
    organizations: list[OrganizationInput]

    @property
    def is_single_organization(self) -> bool:
        return len(self.organizations) == 1


def slug_to_name(slug: str) -> str:
    return slug.replace("_", " ").replace("-", " ").title()


def slugify(value: str) -> str:
    value = value.strip().lower()
    value = re.sub(r"[^a-z0-9]+", "_", value)
    return value.strip("_")


def _resolve_task_paths(task_path_or_dir: Path) -> tuple[Path, Path]:
    if task_path_or_dir.is_dir():
        return task_path_or_dir, task_path_or_dir / "task.md"
    if task_path_or_dir.is_file():
        return task_path_or_dir.parent, task_path_or_dir
    raise FileNotFoundError(f"task path does not exist: {task_path_or_dir}")


def _default_single_organization(root: Path, task_path: Path, task_description: str) -> OrganizationInput:
    slug = slugify(root.name) or "organization"
    return OrganizationInput(
        slug=slug,
        name=slug_to_name(slug),
        description=task_description,
        path=task_path,
    )


def load_task(task_path_or_dir: Path) -> TaskInput:
    root, task_path = _resolve_task_paths(task_path_or_dir)
    org_dir = root / "organizations"
    if not task_path.exists():
        raise FileNotFoundError(f"missing task file: {task_path}")
    task_description = task_path.read_text().strip()
    organizations: list[OrganizationInput] = []
    if org_dir.exists():
        for path in sorted(org_dir.glob("*.md")):
            slug = slugify(path.stem)
            organizations.append(
                OrganizationInput(
                    slug=slug,
                    name=slug_to_name(slug),
                    description=path.read_text().strip(),
                    path=path,
                )
            )
    if not organizations:
        organizations.append(_default_single_organization(root, task_path, task_description))
    return TaskInput(
        root=root,
        task_description=task_description,
        organizations=organizations,
    )


def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_json(path: Path, payload: Any) -> None:
    path.write_text(json.dumps(payload, indent=2) + "\n")


def read_json_model(path: Path, model_type: type[Any]) -> Any:
    return model_type.model_validate_json(path.read_text())


def load_org_schema(path: Path) -> OrganizationSchema:
    return read_json_model(path, OrganizationSchema)


def load_integrated_schema(path: Path) -> IntegratedSchemaBundle:
    return read_json_model(path, IntegratedSchemaBundle)


def load_column_groups(path: Path) -> ColumnGroupPlan:
    return read_json_model(path, ColumnGroupPlan)


def load_generator_spec(path: Path) -> GeneratorModuleSpec:
    return read_json_model(path, GeneratorModuleSpec)


def load_query_set(path: Path) -> ExampleQuerySet:
    return read_json_model(path, ExampleQuerySet)
