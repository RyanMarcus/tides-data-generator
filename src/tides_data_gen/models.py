from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator


PhysicalType = Literal["integer", "real", "text", "boolean", "date", "datetime"]
EntityType = Literal["person", "household", "event", "episode", "program", "facility", "other"]


class ForeignKey(BaseModel):
    columns: list[str] = Field(min_length=1)
    reference_table: str
    reference_columns: list[str] = Field(min_length=1)
    description: str


class ColumnSchema(BaseModel):
    name: str
    physical_type: PhysicalType
    nullable: bool
    description: str
    semantic_type: str
    example_values: list[str] = Field(default_factory=list)
    pii: bool = False
    unique: bool = False


class TableSchema(BaseModel):
    name: str
    description: str
    row_semantics: str
    entity_type: EntityType = "other"
    scale_factor_multiplier: float = Field(ge=0.1, le=20.0)
    primary_key: list[str] = Field(default_factory=list)
    foreign_keys: list[ForeignKey] = Field(default_factory=list)
    columns: list[ColumnSchema] = Field(min_length=1)

    @field_validator("columns")
    @classmethod
    def ensure_unique_columns(cls, value: list[ColumnSchema]) -> list[ColumnSchema]:
        names = [column.name for column in value]
        if len(names) != len(set(names)):
            raise ValueError("column names must be unique within a table")
        return value


class OrganizationSchema(BaseModel):
    organization_slug: str
    organization_name: str
    description: str
    tables: list[TableSchema] = Field(min_length=1)


class ColumnRef(BaseModel):
    organization_slug: str
    table_name: str
    column_name: str


class CrossOrganizationLinkage(BaseModel):
    left: ColumnRef
    right: ColumnRef
    canonical_semantic_type: str
    canonical_physical_type: PhysicalType
    rationale: str
    confidence: Literal["low", "medium", "high"]


class IntegratedSchemaBundle(BaseModel):
    schemas: list[OrganizationSchema] = Field(min_length=1)
    linkages: list[CrossOrganizationLinkage] = Field(default_factory=list)


class LinkageSet(BaseModel):
    linkages: list[CrossOrganizationLinkage] = Field(default_factory=list)


class ColumnGroup(BaseModel):
    organization_slug: str
    table_name: str
    group_id: str
    column_names: list[str] = Field(min_length=1)
    rationale: str
    runtime_managed: bool = False
    generator_function_name: str | None = None


class ColumnGroupPlan(BaseModel):
    groups: list[ColumnGroup] = Field(min_length=1)


class GeneratorFunctionSpec(BaseModel):
    function_name: str
    group_id: str
    source_code: str


class GeneratorModuleSpec(BaseModel):
    module_docstring: str
    functions: list[GeneratorFunctionSpec] = Field(default_factory=list)


class ExampleQuery(BaseModel):
    name: str
    description: str
    sql: str


class ExampleQuerySet(BaseModel):
    queries: list[ExampleQuery] = Field(min_length=1)


class MarkdownArtifact(BaseModel):
    markdown: str = Field(min_length=1)
