from __future__ import annotations

import ast
import importlib.util
import json
import random
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from itertools import combinations
from pathlib import Path
from typing import Any

from tides_data_gen.generator_runtime import (
    RuntimeContext,
    default_value_for_semantic,
    make_person_pool,
    normalize_sql_value,
)
from tides_data_gen.llm import LLM, save_prompt
from tides_data_gen.models import (
    ColumnGroup,
    ColumnGroupPlan,
    ExampleQuery,
    ExampleQuerySet,
    GeneratorModuleSpec,
    IntegratedSchemaBundle,
    LinkageSet,
    MarkdownArtifact,
    OrganizationSchema,
    TableSchema,
)
from tides_data_gen.task_io import (
    TaskInput,
    ensure_dir,
    load_column_groups,
    load_generator_spec,
    load_integrated_schema,
    load_org_schema,
    load_query_set,
    write_json,
)
from tides_data_gen.visualize import write_interactive_visualizer, write_visualizations


@dataclass(frozen=True)
class PipelineOptions:
    output_dir: Path
    scale_factor: int = 100
    seed: int = 13
    force: bool = False


def build_stage1_prompt(task: TaskInput, organization_name: str, organization_description: str, slug: str) -> str:
    sections = [
        "Overall task description:",
        task.task_description,
        "",
        f"Organization slug: {slug}",
        f"Organization name: {organization_name}",
        "",
    ]
    if task.is_single_organization and organization_description.strip() == task.task_description.strip():
        sections.extend(
            [
                "Organization description:",
                "No separate organization markdown file was provided. Infer the schema for this single organization directly from the overall task description above.",
            ]
        )
    else:
        sections.extend(
            [
                "Organization description:",
                organization_description,
            ]
        )
    return "\n".join(sections).strip()


STAGE1_INSTRUCTIONS = """
You are designing a compact but realistic semantic database schema for one organization's data domain.
Return a single OrganizationSchema object.
Requirements:
- Use snake_case table and column names.
- Prefer 3 to 6 tables and keep each table to 4 to 12 columns.
- Include fields directly needed for the study, fields explicitly described by the organization narrative, and a small number of reasonable inferred fields.
- When the task describes a single organization's database, focus on internal entities and relationships instead of inventing external organizations.
- Use physical types from: integer, real, text, boolean, date, datetime.
- Use reusable canonical semantic types such as Social security number, Date of birth, Full legal name, School attendance date, HIV diagnosis status, Housing assistance enrollment status.
- Set entity_type to the best fit from: person, household, event, episode, program, facility, other.
- Set scale_factor_multiplier as an approximate proportional row-count multiplier relative to a scale factor of one core population unit.
- Mark personally identifying fields with pii=true.
- Prefer explicit primary keys and internal foreign keys.
- Keep the schema analytically useful rather than exhaustive.
""".strip()


STAGE2_INSTRUCTIONS = """
You are identifying joinable cross-organization columns between two organization schemas.
Return a single LinkageSet object.
Requirements:
- Identify only plausible cross-organization joins.
- Focus on person-level joins and high-value analytical joins.
- Prefer a small number of strong linkages over many speculative ones.
- Do not invent impossible direct joins when the narratives imply only indirect alignment.
- Use canonical semantic labels such as Social security number, Date of birth, Full legal name, Residential address.
- Use the canonical physical type that both linked columns should share after harmonization.
""".strip()


STAGE3_GROUP_INSTRUCTIONS = """
You are identifying column groups for synthetic data generation.
Return a single ColumnGroupPlan object.
Requirements:
- Group columns within the same table that should be generated together because they are correlated.
- Put independent columns into singleton groups.
- Mark runtime_managed=true for groups composed entirely of structural columns such as primary keys and foreign keys.
- For non-runtime-managed groups, provide a generator_function_name in snake_case.
- Keep group_id unique and use the pattern organization_table_group_purpose.
""".strip()


STAGE3_CODE_INSTRUCTIONS = """
You are generating Python source for synthetic column-group generators.
Return a single GeneratorModuleSpec object.
Requirements:
- Generate one function for each non-runtime-managed column group.
- Each function must have signature: def FUNCTION_NAME(rng, context):
- Each function must be a generator function using an infinite while True loop and yield a dict of column values.
- Use only Python stdlib syntax and the helper methods on context:
  context.person_value(semantic_type, default=None)
  context.current(column_name, default=None)
  context.choice(options)
  context.boolean(probability_true=0.5)
  context.randint(minimum, maximum)
  context.uniform(minimum, maximum)
  context.normal_int(mean, stddev, minimum, maximum)
  context.iso_date(start_year=2018, end_year=2024)
  context.iso_datetime(start_year=2018, end_year=2024)
  context.fake_identifier(prefix)
- Prefer current row values and person-linked values when that helps maintain correlations.
- When grouped temporal fields imply an ordering, generate values that respect it. Examples: start <= end, entry <= exit, specimen collection <= result reported, first positive test <= diagnosis <= last update.
- Do not import third-party packages.
- Return raw Python source strings without markdown fences.
""".strip()


STAGE3_SUMMARY_INSTRUCTIONS = """
You are documenting the correlations captured by a synthetic data generation plan.
Return a single MarkdownArtifact object.
Requirements:
- Write concise markdown suitable for direct saving to a .md file.
- Focus on substantive correlations, not implementation boilerplate.
- Organize the summary by organization and table where helpful.
- Explain what is correlated, why the correlation matters analytically, and any notable simplifications.
- Mention runtime-managed structural groups only when they affect correlation integrity.
- Do not include markdown code fences unless they add clear value.
""".strip()


STAGE4_QUERY_INSTRUCTIONS = """
You are writing SQLite queries over a synthetic database generated from semantic schemas.
Return a single ExampleQuerySet object.
Requirements:
- Produce 3 aggregate analytical queries.
- Keep the queries relevant to the task description and represented schema.
- When multiple organizations are present, prefer cross-organization joins when feasible.
- When only one organization is present, use internal joins and aggregates that exercise the core relationships of that organization.
- Use only SQLite-compatible SQL.
- Avoid selecting direct identifiers in query outputs.
- Prefer cohort counts, rates, grouped summaries, or density/coverage metrics over raw row dumps.
""".strip()


STAGE4_QUERY_REPAIR_INSTRUCTIONS = """
You are repairing SQLite analytical queries so they run against the provided schema.
Return a single ExampleQuerySet object.
Requirements:
- Fix only the schema/table/column/join/cohort issues reflected in the execution errors.
- Use only the provided SQLite table names and columns.
- Keep the queries aggregate and privacy-preserving.
- Preserve domain relevance where possible instead of replacing everything with trivial record counts.
- For single-organization schemas, do not introduce cross-organization joins.
- Each query must return at least one row on the provided database, even if that means simplifying the cohort logic.
- Produce 3 queries.
""".strip()


def _ordered_tables(schema: OrganizationSchema) -> list[TableSchema]:
    by_name = {table.name: table for table in schema.tables}
    pending = set(by_name)
    resolved: set[str] = set()
    ordered: list[TableSchema] = []
    while pending:
        progressed = False
        for table_name in list(pending):
            table = by_name[table_name]
            deps = {fk.reference_table for fk in table.foreign_keys}
            if deps.issubset(resolved):
                ordered.append(table)
                pending.remove(table_name)
                resolved.add(table_name)
                progressed = True
        if not progressed:
            for table_name in sorted(pending):
                ordered.append(by_name[table_name])
            break
    return ordered


def _find_column(schema: OrganizationSchema, table_name: str, column_name: str):
    for table in schema.tables:
        if table.name != table_name:
            continue
        for column in table.columns:
            if column.name == column_name:
                return column
    return None


def _find_table(schema: OrganizationSchema, table_name: str) -> TableSchema | None:
    for table in schema.tables:
        if table.name == table_name:
            return table
    return None


def _table_sql_name(schema: OrganizationSchema, table: TableSchema) -> str:
    return f"{schema.organization_slug}__{table.name}"


def _detect_person_table(table: TableSchema) -> bool:
    person_semantics = {
        "Social security number",
        "Date of birth",
        "Full legal name",
        "Full name",
        "First name",
        "Last name",
        "Residential address",
        "Street address",
        "ZIP code",
        "Gender",
        "Sex",
        "Sex at birth",
    }
    return any(column.semantic_type in person_semantics for column in table.columns)


def _default_pk_value(table: TableSchema, column_name: str, row_index: int) -> Any:
    column = next(column for column in table.columns if column.name == column_name)
    if column.physical_type == "integer":
        return row_index + 1
    return f"{table.name}_{row_index + 1:06d}"


def _sql_string_expr(alias: str, column_name: str) -> str:
    return f'COALESCE(CAST({alias}."{column_name}" AS TEXT), \'unknown\')'


def _semantic_key(value: str) -> str:
    return value.strip().lower()


def _find_column_by_semantics(table: TableSchema, phrases: tuple[str, ...]) -> str | None:
    for column in table.columns:
        semantic = _semantic_key(column.semantic_type)
        if any(phrase in semantic for phrase in phrases):
            return column.name
    return None


def _table_row_count(connection: sqlite3.Connection, sql_table: str) -> int:
    return int(connection.execute(f'SELECT COUNT(*) FROM "{sql_table}"').fetchone()[0])


def _person_tables(bundle: IntegratedSchemaBundle) -> dict[str, TableSchema]:
    result: dict[str, TableSchema] = {}
    for schema in bundle.schemas:
        selected = next((table for table in schema.tables if table.entity_type == "person"), None)
        if selected is None and schema.tables:
            selected = next((table for table in schema.tables if _detect_person_table(table)), schema.tables[0])
        if selected is not None:
            result[schema.organization_slug] = selected
    return result


def _join_clause_for_pair(
    *,
    left_table: TableSchema,
    right_table: TableSchema,
    left_alias: str,
    right_alias: str,
) -> str | None:
    left_ssn = _find_column_by_semantics(left_table, ("social security number",))
    right_ssn = _find_column_by_semantics(right_table, ("social security number",))
    if left_ssn and right_ssn:
        return (
            f'{left_alias}."{left_ssn}" IS NOT NULL AND {right_alias}."{right_ssn}" IS NOT NULL AND '
            f"replace({left_alias}.\"{left_ssn}\", '-', '') = replace({right_alias}.\"{right_ssn}\", '-', '')"
        )
    left_name = _find_column_by_semantics(left_table, ("full legal name", "full name"))
    right_name = _find_column_by_semantics(right_table, ("full legal name", "full name"))
    left_dob = _find_column_by_semantics(left_table, ("date of birth",))
    right_dob = _find_column_by_semantics(right_table, ("date of birth",))
    if left_name and right_name and left_dob and right_dob:
        clauses = [
            f"lower(trim({left_alias}.\"{left_name}\")) = lower(trim({right_alias}.\"{right_name}\"))",
            f'{left_alias}."{left_dob}" = {right_alias}."{right_dob}"',
        ]
        left_sex = _find_column_by_semantics(left_table, ("sex at birth", "gender identity", "gender"))
        right_sex = _find_column_by_semantics(right_table, ("sex at birth", "gender identity", "gender"))
        if left_sex and right_sex:
            clauses.append(
                f"COALESCE(lower({left_alias}.\"{left_sex}\"), '') = "
                f"COALESCE(lower({right_alias}.\"{right_sex}\"), '')"
            )
        return " AND ".join(clauses)
    return None


def _default_non_empty_query(
    *,
    name: str,
    description: str,
    sql_table: str,
) -> ExampleQuery:
    return ExampleQuery(
        name=name,
        description=description,
        sql=f"SELECT '{sql_table}' AS source_table, COUNT(*) AS record_count FROM \"{sql_table}\";",
    )


def _build_non_empty_fallback_queries(
    integrated: IntegratedSchemaBundle,
    db_path: Path,
) -> ExampleQuerySet:
    connection = sqlite3.connect(db_path)
    schema_map = {schema.organization_slug: schema for schema in integrated.schemas}
    sql_name_map = {
        schema.organization_slug: {table.name: _table_sql_name(schema, table) for table in schema.tables}
        for schema in integrated.schemas
    }
    queries: list[ExampleQuery] = []

    person_tables = _person_tables(integrated)
    cross_org_query: ExampleQuery | None = None
    pair_candidates = [
        ("housing_authority", "public_health"),
        ("housing_authority", "school_district"),
        ("public_health", "school_district"),
    ]
    for left_slug, right_slug in pair_candidates:
        left_table = person_tables.get(left_slug)
        right_table = person_tables.get(right_slug)
        if left_table is None or right_table is None:
            continue
        join_clause = _join_clause_for_pair(
            left_table=left_table,
            right_table=right_table,
            left_alias="l",
            right_alias="r",
        )
        if join_clause is None:
            continue
        left_sql = sql_name_map[left_slug][left_table.name]
        right_sql = sql_name_map[right_slug][right_table.name]
        linked_count = int(
            connection.execute(
                f'SELECT COUNT(*) FROM "{left_sql}" l JOIN "{right_sql}" r ON {join_clause}'
            ).fetchone()[0]
        )
        if linked_count <= 0:
            continue
        group_column = (
            _find_column_by_semantics(left_table, ("race and ethnicity",))
            or _find_column_by_semantics(left_table, ("sex at birth", "gender identity", "gender"))
            or left_table.primary_key[0]
        )
        cross_org_query = ExampleQuery(
            name=f"Linked {schema_map[left_slug].organization_name} and {schema_map[right_slug].organization_name} people",
            description=(
                f"Aggregate count of linked person records between "
                f"{schema_map[left_slug].organization_name} and {schema_map[right_slug].organization_name}, "
                f"grouped by a demographic field from the left organization."
            ),
            sql=(
                f'SELECT {_sql_string_expr("l", group_column)} AS demographic_group, '
                f'COUNT(*) AS linked_record_count '
                f'FROM "{left_sql}" l '
                f'JOIN "{right_sql}" r ON {join_clause} '
                f'GROUP BY demographic_group '
                f'ORDER BY linked_record_count DESC, demographic_group;'
            ),
        )
        break
    if cross_org_query is not None:
        queries.append(cross_org_query)

    school_schema = schema_map.get("school_district")
    if school_schema is not None:
        school_table = next(
            (
                table
                for table in school_schema.tables
                if _find_column_by_semantics(table, ("school year",))
                and _table_row_count(connection, _table_sql_name(school_schema, table)) > 0
            ),
            None,
        )
        if school_table is not None:
            school_year = _find_column_by_semantics(school_table, ("school year",))
            chronic = _find_column_by_semantics(school_table, ("chronic absenteeism",))
            days_absent = _find_column_by_semantics(school_table, ("days absent",))
            school_sql = _table_sql_name(school_schema, school_table)
            select_parts = [
                f'{_sql_string_expr("t", school_year)} AS school_year',
                "COUNT(*) AS record_count",
            ]
            if chronic:
                select_parts.append(
                    f'SUM(CASE WHEN t."{chronic}" = 1 THEN 1 ELSE 0 END) AS chronic_absenteeism_count'
                )
            if days_absent:
                select_parts.append(f'ROUND(AVG(CAST(t."{days_absent}" AS REAL)), 2) AS avg_days_absent')
            queries.append(
                ExampleQuery(
                    name="School-year attendance summary",
                    description="Aggregate school-district summary by school year using the generated synthetic data.",
                    sql=(
                        f'SELECT {", ".join(select_parts)} '
                        f'FROM "{school_sql}" t '
                        f'GROUP BY school_year '
                        f'ORDER BY school_year;'
                    ),
                )
            )

    public_schema = schema_map.get("public_health")
    if public_schema is not None:
        encounter_table = next(
            (
                table
                for table in public_schema.tables
                if _find_column_by_semantics(table, ("encounter type",))
                and _table_row_count(connection, _table_sql_name(public_schema, table)) > 0
            ),
            None,
        )
        if encounter_table is not None:
            encounter_col = _find_column_by_semantics(encounter_table, ("encounter type",))
            instability_col = _find_column_by_semantics(encounter_table, ("housing instability indicator",))
            public_sql = _table_sql_name(public_schema, encounter_table)
            select_parts = [
                f'{_sql_string_expr("t", encounter_col)} AS encounter_type',
                "COUNT(*) AS encounter_count",
            ]
            if instability_col:
                select_parts.append(
                    f'SUM(CASE WHEN t."{instability_col}" = 1 THEN 1 ELSE 0 END) AS housing_instability_noted_count'
                )
            queries.append(
                ExampleQuery(
                    name="Public health encounter summary",
                    description="Aggregate public-health encounter counts by encounter type.",
                    sql=(
                        f'SELECT {", ".join(select_parts)} '
                        f'FROM "{public_sql}" t '
                        f'GROUP BY encounter_type '
                        f'ORDER BY encounter_count DESC, encounter_type;'
                    ),
                )
            )

    housing_schema = schema_map.get("housing_authority")
    if housing_schema is not None and len(queries) < 3:
        housing_table = next(
            (
                table
                for table in housing_schema.tables
                if (
                    _find_column_by_semantics(table, ("housing program type", "program type"))
                    or _find_column_by_semantics(table, ("homelessness status", "housing assistance enrollment status"))
                )
                and _table_row_count(connection, _table_sql_name(housing_schema, table)) > 0
            ),
            None,
        )
        if housing_table is not None:
            program_col = _find_column_by_semantics(housing_table, ("housing program type", "program type"))
            status_col = _find_column_by_semantics(
                housing_table,
                ("homelessness status", "housing assistance enrollment status"),
            )
            housing_sql = _table_sql_name(housing_schema, housing_table)
            group_column = program_col or status_col or housing_table.primary_key[0]
            select_parts = [
                f'{_sql_string_expr("t", group_column)} AS category',
                "COUNT(*) AS record_count",
            ]
            success_col = _find_column_by_semantics(housing_table, ("housing placement success flag",))
            if success_col:
                select_parts.append(
                    f'SUM(CASE WHEN t."{success_col}" = 1 THEN 1 ELSE 0 END) AS successful_placement_count'
                )
            queries.append(
                ExampleQuery(
                    name="Housing program summary",
                    description="Aggregate housing-authority program or homelessness summary by category.",
                    sql=(
                        f'SELECT {", ".join(select_parts)} '
                        f'FROM "{housing_sql}" t '
                        f'GROUP BY category '
                        f'ORDER BY record_count DESC, category;'
                    ),
                )
            )

    used_names = {query.name for query in queries}
    for schema in integrated.schemas:
        for table in schema.tables:
            if len(queries) >= 3:
                break
            sql_table = _table_sql_name(schema, table)
            if _table_row_count(connection, sql_table) <= 0:
                continue
            query_name = f"{schema.organization_name} {table.name} record count"
            if query_name in used_names:
                continue
            queries.append(
                _default_non_empty_query(
                    name=query_name,
                    description=f"Simple aggregate record count for {schema.organization_name} {table.name}.",
                    sql_table=sql_table,
                )
            )
            used_names.add(query_name)
        if len(queries) >= 3:
            break

    connection.close()
    return ExampleQuerySet(queries=queries[:3])


def _create_tables(connection: sqlite3.Connection, integrated: IntegratedSchemaBundle) -> None:
    cursor = connection.cursor()
    for schema in integrated.schemas:
        for table in _ordered_tables(schema):
            column_defs = []
            pk = ""
            for column in table.columns:
                sql_type = {
                    "integer": "INTEGER",
                    "real": "REAL",
                    "text": "TEXT",
                    "boolean": "INTEGER",
                    "date": "TEXT",
                    "datetime": "TEXT",
                }[column.physical_type]
                nullability = "" if column.nullable else " NOT NULL"
                column_defs.append(f'"{column.name}" {sql_type}{nullability}')
            if table.primary_key:
                pk = f", PRIMARY KEY ({', '.join(f'\"{name}\"' for name in table.primary_key)})"
            sql = f'CREATE TABLE IF NOT EXISTS "{_table_sql_name(schema, table)}" ({", ".join(column_defs)}{pk})'
            cursor.execute(sql)
    connection.commit()


def _prefill_structural_columns(
    *,
    row: dict[str, Any],
    table: TableSchema,
    row_index: int,
    generated_rows: dict[tuple[str, str], list[dict[str, Any]]],
    schema_slug: str,
    rng: random.Random,
) -> None:
    for pk_name in table.primary_key:
        row.setdefault(pk_name, _default_pk_value(table, pk_name, row_index))
    for fk in table.foreign_keys:
        reference_rows = generated_rows.get((schema_slug, fk.reference_table), [])
        if not reference_rows:
            continue
        selected = rng.choice(reference_rows)
        for column_name, reference_column in zip(fk.columns, fk.reference_columns, strict=True):
            row.setdefault(column_name, selected[reference_column])


def _get_group_map(plan: ColumnGroupPlan) -> dict[tuple[str, str], list[ColumnGroup]]:
    grouped: dict[tuple[str, str], list[ColumnGroup]] = defaultdict(list)
    for group in plan.groups:
        grouped[(group.organization_slug, group.table_name)].append(group)
    return grouped


@dataclass(frozen=True)
class TemporalConstraint:
    earlier_column: str
    later_column: str
    relation: str


def _temporal_text(table: TableSchema, column_name: str) -> str:
    column = next(column for column in table.columns if column.name == column_name)
    return f"{column.name} {column.semantic_type} {column.description}".lower()


def _matching_temporal_column(
    table: TableSchema,
    include_tokens: tuple[str, ...],
    exclude_tokens: tuple[str, ...] = (),
) -> str | None:
    for column in table.columns:
        if column.physical_type not in {"date", "datetime"}:
            continue
        text = _temporal_text(table, column.name)
        if all(token in text for token in include_tokens) and not any(token in text for token in exclude_tokens):
            return column.name
    return None


def _infer_temporal_constraints(table: TableSchema) -> list[TemporalConstraint]:
    constraints: list[TemporalConstraint] = []
    seen: set[tuple[str, str]] = set()
    rule_specs = [
        (("start",), ("end",), "start_end"),
        (("entry",), ("exit",), "entry_exit"),
        (("collection",), ("report",), "collection_report"),
        (("first positive",), ("diagnosis",), "positive_diagnosis"),
        (("positive test",), ("diagnosis",), "positive_diagnosis"),
        (("diagnosis",), ("update",), "diagnosis_update"),
    ]
    for earlier_tokens, later_tokens, relation in rule_specs:
        earlier_column = _matching_temporal_column(table, earlier_tokens)
        later_column = _matching_temporal_column(table, later_tokens)
        if earlier_column is None or later_column is None or earlier_column == later_column:
            continue
        pair = (earlier_column, later_column)
        if pair in seen:
            continue
        seen.add(pair)
        constraints.append(
            TemporalConstraint(
                earlier_column=earlier_column,
                later_column=later_column,
                relation=relation,
            )
        )
    return constraints


def _parse_temporal_value(value: Any, physical_type: str) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, time.min)
    if physical_type == "date":
        return datetime.combine(date.fromisoformat(str(value)), time.min)
    return datetime.fromisoformat(str(value))


def _format_temporal_value(value: datetime, physical_type: str) -> str:
    if physical_type == "date":
        return value.date().isoformat()
    return value.replace(microsecond=0).isoformat(sep=" ")


def _adjust_later_temporal_value(
    *,
    earlier: datetime,
    later_physical_type: str,
    relation: str,
    rng: random.Random,
) -> datetime:
    if relation in {"start_end", "entry_exit"}:
        adjusted = earlier + timedelta(days=rng.randint(0, 730))
    elif relation == "collection_report":
        adjusted = datetime.combine(earlier.date(), time(hour=8, minute=0, second=0)) + timedelta(
            days=rng.randint(0, 14),
            hours=rng.randint(0, 12),
            minutes=rng.randint(0, 59),
            seconds=rng.randint(0, 59),
        )
    elif relation == "positive_diagnosis":
        adjusted = earlier + timedelta(days=rng.randint(0, 90))
    elif relation == "diagnosis_update":
        adjusted = earlier + timedelta(days=rng.randint(0, 365), hours=rng.randint(0, 23))
    else:
        adjusted = earlier
    if later_physical_type == "date":
        return datetime.combine(adjusted.date(), time.min)
    return adjusted


def _enforce_temporal_constraints(
    *,
    row: dict[str, Any],
    table: TableSchema,
    constraints: list[TemporalConstraint],
    rng: random.Random,
) -> None:
    if not constraints:
        return
    columns_by_name = {column.name: column for column in table.columns}
    for constraint in constraints:
        earlier_column = columns_by_name[constraint.earlier_column]
        later_column = columns_by_name[constraint.later_column]
        earlier_value = _parse_temporal_value(row.get(earlier_column.name), earlier_column.physical_type)
        later_value = _parse_temporal_value(row.get(later_column.name), later_column.physical_type)
        if earlier_value is None or later_value is None or later_value >= earlier_value:
            continue
        row[later_column.name] = _format_temporal_value(
            _adjust_later_temporal_value(
                earlier=earlier_value,
                later_physical_type=later_column.physical_type,
                relation=constraint.relation,
                rng=rng,
            ),
            later_column.physical_type,
        )


def _build_generators_module(spec: GeneratorModuleSpec) -> str:
    lines = ['"""', spec.module_docstring, '"""', ""]
    for function in spec.functions:
        lines.append(function.source_code.strip())
        lines.append("")
    lines.append("REGISTRY = {")
    for function in spec.functions:
        lines.append(f'    "{function.group_id}": {function.function_name},')
    lines.append("}")
    lines.append("")
    return "\n".join(lines)


def _validate_generator_spec(plan: ColumnGroupPlan, spec: GeneratorModuleSpec) -> list[str]:
    expected = {
        group.group_id: group.generator_function_name
        for group in plan.groups
        if not group.runtime_managed and group.generator_function_name
    }
    actual = {function.group_id: function.function_name for function in spec.functions}
    issues: list[str] = []
    for group_id, function_name in expected.items():
        if group_id not in actual:
            issues.append(f"missing group_id {group_id}")
            continue
        if actual[group_id] != function_name:
            issues.append(
                f"group_id {group_id} expected function {function_name} but got {actual[group_id]}"
            )
    for function in spec.functions:
        expected_name = expected.get(function.group_id)
        if expected_name and f"def {expected_name}(rng, context):" not in function.source_code:
            issues.append(f"source for {function.group_id} does not define {expected_name}")
    return issues


def _import_generated_module(path: Path):
    spec = importlib.util.spec_from_file_location("tides_generated_generators", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"could not load generated module from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _insert_rows(
    connection: sqlite3.Connection,
    integrated: IntegratedSchemaBundle,
    plan: ColumnGroupPlan,
    generators_path: Path,
    *,
    scale_factor: int,
    seed: int,
) -> dict[str, list[dict[str, Any]]]:
    rng = random.Random(seed)
    person_pool = make_person_pool(rng, max(scale_factor * 4, 200))
    generated_rows: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    group_map = _get_group_map(plan)
    temporal_constraints = {
        (schema.organization_slug, table.name): _infer_temporal_constraints(table)
        for schema in integrated.schemas
        for table in schema.tables
    }
    module = _import_generated_module(generators_path)
    registry: dict[str, Any] = getattr(module, "REGISTRY", {})
    cursor = connection.cursor()
    for schema in integrated.schemas:
        for table in _ordered_tables(schema):
            sql_name = _table_sql_name(schema, table)
            row_count = max(1, round(scale_factor * table.scale_factor_multiplier))
            person_table = _detect_person_table(table)
            unique_people = person_table and table.entity_type in {"person", "household"}
            sampled_people = rng.sample(person_pool, k=min(row_count, len(person_pool))) if unique_people else []
            for row_index in range(row_count):
                person = sampled_people[row_index] if sampled_people else (rng.choice(person_pool) if person_table else None)
                row: dict[str, Any] = {}
                _prefill_structural_columns(
                    row=row,
                    table=table,
                    row_index=row_index,
                    generated_rows=generated_rows,
                    schema_slug=schema.organization_slug,
                    rng=rng,
                )
                for column in table.columns:
                    if column.name in row:
                        continue
                    if person is not None:
                        value = default_value_for_semantic(
                            semantic_type=column.semantic_type,
                            physical_type=column.physical_type,
                            rng=rng,
                            person=person,
                        )
                        if value is not None:
                            row[column.name] = value
                for group in group_map.get((schema.organization_slug, table.name), []):
                    if group.runtime_managed or not group.generator_function_name:
                        continue
                    context = RuntimeContext(
                        rng=rng,
                        organization_slug=schema.organization_slug,
                        organization_name=schema.organization_name,
                        table_name=table.name,
                        row_index=row_index,
                        scale_factor=scale_factor,
                        person=person,
                        current_row=row,
                    )
                    generator = registry[group.group_id](rng, context)
                    generated = next(generator)
                    for column_name, value in generated.items():
                        row[column_name] = value
                for column in table.columns:
                    if column.name in row:
                        continue
                    row[column.name] = default_value_for_semantic(
                        semantic_type=column.semantic_type,
                        physical_type=column.physical_type,
                        rng=rng,
                        person=person,
                    )
                _enforce_temporal_constraints(
                    row=row,
                    table=table,
                    constraints=temporal_constraints[(schema.organization_slug, table.name)],
                    rng=rng,
                )
                columns = [column.name for column in table.columns]
                placeholders = ", ".join("?" for _ in columns)
                cursor.execute(
                    f'INSERT INTO "{sql_name}" ({", ".join(f"""\"{column}\"""" for column in columns)}) VALUES ({placeholders})',
                    [normalize_sql_value(row.get(column)) for column in columns],
                )
                generated_rows[(schema.organization_slug, table.name)].append(row)
    connection.commit()
    return {}


def _try_execute_queries(
    db_path: Path, query_set: ExampleQuerySet
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    cursor = connection.cursor()
    results: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for query in query_set.queries:
        try:
            rows = cursor.execute(query.sql).fetchmany(10)
            results.append(
                {
                    "name": query.name,
                    "description": query.description,
                    "sql": query.sql,
                    "rows": [dict(row) for row in rows],
                }
            )
            if not rows:
                errors.append(
                    {
                        "name": query.name,
                        "sql": query.sql,
                        "error": "query returned zero rows",
                        "type": "empty_result",
                    }
                )
        except sqlite3.Error as exc:
            errors.append(
                {
                    "name": query.name,
                    "sql": query.sql,
                    "error": str(exc),
                    "type": "execution_error",
                }
            )
    connection.close()
    return results, errors


class Pipeline:
    def __init__(self, llm: LLM):
        self.llm = llm

    def run(self, task: TaskInput, options: PipelineOptions) -> None:
        output_dir = ensure_dir(options.output_dir)
        stage1_dir = ensure_dir(output_dir / "stage1")
        stage2_dir = ensure_dir(output_dir / "stage2")
        stage3_dir = ensure_dir(output_dir / "stage3")
        stage4_dir = ensure_dir(output_dir / "stage4")

        print("Stage 1: semantic schemas")
        schemas = self._run_stage1(task, stage1_dir, force=options.force)
        print("Stage 2: schema harmonization")
        integrated = self._run_stage2(task, schemas, stage2_dir, force=options.force)
        print("Stage 3a: column groups")
        column_groups = self._run_stage3_groups(integrated, stage3_dir, force=options.force)
        print("Stage 3b: generator synthesis")
        generators_path = self._run_stage3_code(integrated, column_groups, stage3_dir, force=options.force)
        print("Stage 3c: correlation summary")
        self._run_stage3_summary(integrated, column_groups, stage3_dir, force=options.force)
        print("Stage 4a: analytical query synthesis")
        query_set = self._run_stage4_queries(task, integrated, stage4_dir, force=options.force)
        print("Stage 4b: SQLite generation")
        db_path, query_results = self._run_stage4_data(
            integrated,
            column_groups,
            generators_path,
            query_set,
            stage4_dir,
            scale_factor=options.scale_factor,
            seed=options.seed,
        )
        print("Stage 5: interactive visualizer")
        visualizer_path = write_interactive_visualizer(
            output_dir=output_dir,
            task_root=task.root,
            model=self.llm.settings.model,
            scale_factor=options.scale_factor,
            schemas=schemas,
            integrated=integrated,
            column_groups=column_groups,
            db_path=db_path,
            query_results=query_results,
        )
        write_visualizations(
            stage1_dir=stage1_dir,
            stage2_dir=stage2_dir,
            stage3_dir=stage3_dir,
            schemas=schemas,
            integrated=integrated,
            column_groups=column_groups,
        )
        summary = {
            "model": self.llm.settings.model,
            "task_root": str(task.root),
            "scale_factor": options.scale_factor,
            "database_path": str(db_path),
            "visualizer_path": str(visualizer_path),
            "organizations": [schema.organization_name for schema in schemas],
            "tables": {
                schema.organization_slug: [table.name for table in schema.tables]
                for schema in integrated.schemas
            },
            "query_results_preview": query_results,
        }
        write_json(output_dir / "run_summary.json", summary)

    def _run_stage1(self, task: TaskInput, stage_dir: Path, *, force: bool) -> list[OrganizationSchema]:
        schemas: list[OrganizationSchema] = []
        prompts_dir = ensure_dir(stage_dir / "prompts")
        for organization in task.organizations:
            schema_path = stage_dir / f"{organization.slug}.json"
            if schema_path.exists() and not force:
                print(f"  reuse {organization.slug}")
                schemas.append(load_org_schema(schema_path))
                continue
            prompt = build_stage1_prompt(task, organization.name, organization.description, organization.slug)
            save_prompt(prompts_dir / f"{organization.slug}.md", STAGE1_INSTRUCTIONS, prompt)
            print(f"  generate {organization.slug}")
            schema = self.llm.parse(
                text_format=OrganizationSchema,
                instructions=STAGE1_INSTRUCTIONS,
                prompt=prompt,
                max_output_tokens=8000,
            )
            write_json(schema_path, schema.model_dump(mode="json"))
            schemas.append(schema)
        return schemas

    def _run_stage2(
        self,
        task: TaskInput,
        schemas: list[OrganizationSchema],
        stage_dir: Path,
        *,
        force: bool,
    ) -> IntegratedSchemaBundle:
        bundle_path = stage_dir / "integrated_schema.json"
        if bundle_path.exists() and not force:
            print("  reuse integrated schema")
            return load_integrated_schema(bundle_path)
        prompts_dir = ensure_dir(stage_dir / "prompts")
        raw_linkages: list[dict[str, Any]] = []
        for left_schema, right_schema in combinations(schemas, 2):
            pair_name = f"{left_schema.organization_slug}__{right_schema.organization_slug}"
            print(f"  analyze {pair_name}")
            prompt = "\n\n".join(
                [
                    "Overall study description:",
                    task.task_description,
                    f"Organization schema A ({left_schema.organization_name}):",
                    left_schema.model_dump_json(),
                    f"Organization schema B ({right_schema.organization_name}):",
                    right_schema.model_dump_json(),
                ]
            )
            save_prompt(prompts_dir / f"{pair_name}.md", STAGE2_INSTRUCTIONS, prompt)
            linkage_set = self.llm.parse(
                text_format=LinkageSet,
                instructions=STAGE2_INSTRUCTIONS,
                prompt=prompt,
                max_output_tokens=4000,
            )
            raw_linkages.extend(linkage.model_dump(mode="json") for linkage in linkage_set.linkages)
        deduped_linkages = []
        seen: set[tuple[str, str, str, str, str, str]] = set()
        for linkage in raw_linkages:
            rationale = linkage["rationale"].lower()
            if linkage["confidence"] == "low":
                continue
            if any(
                phrase in rationale
                for phrase in (
                    "no direct linkage",
                    "not possible",
                    "cannot be directly linked",
                    "cannot be directly joined",
                    "unrelated",
                )
            ):
                continue
            left = linkage["left"]
            right = linkage["right"]
            key = tuple(
                sorted(
                    [
                        f'{left["organization_slug"]}.{left["table_name"]}.{left["column_name"]}',
                        f'{right["organization_slug"]}.{right["table_name"]}.{right["column_name"]}',
                    ]
                )
            ) + (
                linkage["canonical_semantic_type"],
                linkage["canonical_physical_type"],
                linkage["confidence"],
                "",
            )
            if key in seen:
                continue
            seen.add(key)
            deduped_linkages.append(linkage)
        harmonized_schemas = [schema.model_copy(deep=True) for schema in schemas]
        schema_map = {schema.organization_slug: schema for schema in harmonized_schemas}
        for linkage in deduped_linkages:
            for side in ("left", "right"):
                ref = linkage[side]
                column = _find_column(
                    schema_map[ref["organization_slug"]],
                    ref["table_name"],
                    ref["column_name"],
                )
                if column is None:
                    continue
                column.semantic_type = linkage["canonical_semantic_type"]
                column.physical_type = linkage["canonical_physical_type"]
        bundle = IntegratedSchemaBundle.model_validate(
            {
                "schemas": [schema.model_dump(mode="json") for schema in harmonized_schemas],
                "linkages": deduped_linkages,
            }
        )
        write_json(bundle_path, bundle.model_dump(mode="json"))
        return bundle

    def _run_stage3_groups(
        self,
        integrated: IntegratedSchemaBundle,
        stage_dir: Path,
        *,
        force: bool,
    ) -> ColumnGroupPlan:
        plan_path = stage_dir / "column_groups.json"
        if plan_path.exists() and not force:
            print("  reuse column groups")
            return load_column_groups(plan_path)
        prompt = "\n\n".join(
            [
                "Integrated schema bundle:",
                integrated.model_dump_json(),
            ]
        )
        save_prompt(stage_dir / "column_groups_prompt.md", STAGE3_GROUP_INSTRUCTIONS, prompt)
        plan = self.llm.parse(
            text_format=ColumnGroupPlan,
            instructions=STAGE3_GROUP_INSTRUCTIONS,
            prompt=prompt,
            max_output_tokens=10000,
        )
        write_json(plan_path, plan.model_dump(mode="json"))
        return plan

    def _run_stage3_code(
        self,
        integrated: IntegratedSchemaBundle,
        plan: ColumnGroupPlan,
        stage_dir: Path,
        *,
        force: bool,
    ) -> Path:
        spec_path = stage_dir / "generator_module_spec.json"
        code_path = stage_dir / "generators.py"
        if spec_path.exists() and code_path.exists() and not force:
            cached_spec = GeneratorModuleSpec.model_validate_json(spec_path.read_text())
            if not _validate_generator_spec(plan, cached_spec):
                print("  reuse generator module")
                return code_path
            print("  cached generator module is stale, regenerating")
        active_groups = [group.model_dump(mode="json") for group in plan.groups if not group.runtime_managed]
        base_prompt = "\n\n".join(
            [
                "Integrated schema bundle:",
                integrated.model_dump_json(),
                "Column groups requiring generator code. Use the exact group_id and generator_function_name values provided here without renaming either field:",
                json.dumps(active_groups, separators=(",", ":")),
            ]
        )
        prompt = base_prompt
        spec: GeneratorModuleSpec | None = None
        issues: list[str] = []
        for attempt in range(3):
            save_prompt(stage_dir / f"generator_code_prompt_attempt_{attempt + 1}.md", STAGE3_CODE_INSTRUCTIONS, prompt)
            spec = self.llm.parse(
                text_format=GeneratorModuleSpec,
                instructions=STAGE3_CODE_INSTRUCTIONS,
                prompt=prompt,
                max_output_tokens=16000,
            )
            issues = _validate_generator_spec(plan, spec)
            if not issues:
                break
            prompt = (
                f"{base_prompt}\n\nValidation errors from the previous attempt:\n- "
                + "\n- ".join(issues)
                + "\n\nReturn a corrected GeneratorModuleSpec."
            )
        if spec is None:
            raise RuntimeError("generator synthesis did not produce a result")
        if issues:
            raise RuntimeError("generator synthesis validation failed: " + "; ".join(issues))
        module_source = _build_generators_module(spec)
        ast.parse(module_source)
        write_json(spec_path, spec.model_dump(mode="json"))
        code_path.write_text(module_source)
        return code_path

    def _run_stage3_summary(
        self,
        integrated: IntegratedSchemaBundle,
        plan: ColumnGroupPlan,
        stage_dir: Path,
        *,
        force: bool,
    ) -> Path:
        summary_path = stage_dir / "correlations.md"
        if summary_path.exists() and not force:
            print("  reuse correlation summary")
            return summary_path
        spec = load_generator_spec(stage_dir / "generator_module_spec.json")
        prompt = "\n\n".join(
            [
                "Integrated schema bundle:",
                integrated.model_dump_json(),
                "Column groups:",
                plan.model_dump_json(),
                "Synthesized generator module spec:",
                spec.model_dump_json(),
            ]
        )
        save_prompt(stage_dir / "correlation_summary_prompt.md", STAGE3_SUMMARY_INSTRUCTIONS, prompt)
        artifact = self.llm.parse(
            text_format=MarkdownArtifact,
            instructions=STAGE3_SUMMARY_INSTRUCTIONS,
            prompt=prompt,
            max_output_tokens=6000,
        )
        summary_path.write_text(artifact.markdown.strip() + "\n")
        return summary_path

    def _run_stage4_queries(
        self,
        task: TaskInput,
        integrated: IntegratedSchemaBundle,
        stage_dir: Path,
        *,
        force: bool,
    ) -> ExampleQuerySet:
        path = stage_dir / "example_queries.json"
        if path.exists() and not force:
            print("  reuse analytical queries")
            return load_query_set(path)
        table_map = {
            schema.organization_slug: {table.name: _table_sql_name(schema, table) for table in schema.tables}
            for schema in integrated.schemas
        }
        prompt = "\n\n".join(
            [
                "Task description:",
                task.task_description,
                f"Organization count: {len(integrated.schemas)}",
                (
                    "Query planning note: this is a single-organization schema bundle, so do not force cross-organization joins."
                    if len(integrated.schemas) == 1
                    else "Query planning note: use cross-organization joins when they add clear analytical value."
                ),
                "Integrated schema bundle:",
                integrated.model_dump_json(),
                "SQLite table names:",
                json.dumps(table_map, separators=(",", ":")),
            ]
        )
        save_prompt(stage_dir / "queries_prompt.md", STAGE4_QUERY_INSTRUCTIONS, prompt)
        query_set = self.llm.parse(
            text_format=ExampleQuerySet,
            instructions=STAGE4_QUERY_INSTRUCTIONS,
            prompt=prompt,
            max_output_tokens=6000,
        )
        write_json(path, query_set.model_dump(mode="json"))
        (stage_dir / "example_queries.sql").write_text(
            "\n\n".join(f"-- {query.name}\n{query.sql}" for query in query_set.queries) + "\n"
        )
        return query_set

    def _run_stage4_data(
        self,
        integrated: IntegratedSchemaBundle,
        plan: ColumnGroupPlan,
        generators_path: Path,
        query_set: ExampleQuerySet,
        stage_dir: Path,
        *,
        scale_factor: int,
        seed: int,
    ) -> tuple[Path, list[dict[str, Any]]]:
        db_path = stage_dir / "tides.db"
        if db_path.exists():
            db_path.unlink()
        connection = sqlite3.connect(db_path)
        _create_tables(connection, integrated)
        _insert_rows(
            connection,
            integrated,
            plan,
            generators_path,
            scale_factor=scale_factor,
            seed=seed,
        )
        connection.close()
        query_set = self._repair_queries_if_needed(integrated, stage_dir, query_set, db_path)
        query_results, query_errors = _try_execute_queries(db_path, query_set)
        if query_errors:
            raise RuntimeError(f"query validation failed after repair: {query_errors}")
        write_json(stage_dir / "query_results.json", query_results)
        return db_path, query_results

    def _repair_queries_if_needed(
        self,
        integrated: IntegratedSchemaBundle,
        stage_dir: Path,
        query_set: ExampleQuerySet,
        db_path: Path,
    ) -> ExampleQuerySet:
        table_map = {
            schema.organization_slug: {
                table.name: {
                    "sqlite_table": _table_sql_name(schema, table),
                    "columns": [column.name for column in table.columns],
                }
                for table in schema.tables
            }
            for schema in integrated.schemas
        }
        for attempt in range(3):
            results, errors = _try_execute_queries(db_path, query_set)
            if not errors:
                return query_set
            connection = sqlite3.connect(db_path)
            table_row_counts = {
                _table_sql_name(schema, table): _table_row_count(connection, _table_sql_name(schema, table))
                for schema in integrated.schemas
                for table in schema.tables
            }
            connection.close()
            prompt = "\n\n".join(
                [
                    f"Organization count: {len(integrated.schemas)}",
                    (
                        "Repair note: this is a single-organization schema bundle, so keep queries within that organization."
                        if len(integrated.schemas) == 1
                        else "Repair note: cross-organization joins are allowed when supported by the schema."
                    ),
                    "Integrated schema bundle:",
                    integrated.model_dump_json(),
                    "SQLite tables and columns:",
                    json.dumps(table_map, separators=(",", ":")),
                    "SQLite row counts:",
                    json.dumps(table_row_counts, separators=(",", ":")),
                    "Current queries:",
                    query_set.model_dump_json(),
                    "Current query preview rows:",
                    json.dumps(results, separators=(",", ":")),
                    "Execution errors:",
                    json.dumps(errors, separators=(",", ":")),
                ]
            )
            save_prompt(
                stage_dir / f"query_repair_prompt_attempt_{attempt + 1}.md",
                STAGE4_QUERY_REPAIR_INSTRUCTIONS,
                prompt,
            )
            query_set = self.llm.parse(
                text_format=ExampleQuerySet,
                instructions=STAGE4_QUERY_REPAIR_INSTRUCTIONS,
                prompt=prompt,
                max_output_tokens=6000,
            )
            write_json(stage_dir / "example_queries.json", query_set.model_dump(mode="json"))
            (stage_dir / "example_queries.sql").write_text(
                "\n\n".join(f"-- {query.name}\n{query.sql}" for query in query_set.queries) + "\n"
            )
        fallback_query_set = _build_non_empty_fallback_queries(integrated, db_path)
        write_json(stage_dir / "example_queries.json", fallback_query_set.model_dump(mode="json"))
        (stage_dir / "example_queries.sql").write_text(
            "\n\n".join(f"-- {query.name}\n{query.sql}" for query in fallback_query_set.queries) + "\n"
        )
        return fallback_query_set
