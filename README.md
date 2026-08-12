# TIDES Data Generator

TIDES Data Generator turns natural-language descriptions of one or more organizations into a synthetic, queryable SQLite database. It uses an OpenAI model to design semantic schemas, identify cross-organization linkages, plan correlated data generators, synthesize generator code, and create example analytical queries.

The project is intended for preparing and prototyping [TIDES studies](https://www.cis.upenn.edu/~sga001/projects/tides.html): analysts can explore representative schemas and test aggregate queries without using production data. It does not currently model or enforce the privacy regulations that would govern real data sharing.

## What the pipeline produces

Given a study description and optional organization descriptions, the pipeline:

1. Generates a semantic schema for each organization.
2. Identifies plausible joins and harmonizes linked column types.
3. Groups correlated columns and synthesizes Python data generators.
4. Populates a SQLite database at the requested scale.
5. Generates and validates three aggregate example queries.
6. Builds a self-contained HTML visualizer for the schemas, linkages, column groups, database, and query results.

Both multi-organization studies and standalone, single-organization databases are supported. See [`ri_example/`](ri_example/) and [`discord/`](discord/) for examples of each.

## Requirements

- Python 3.12 or newer
- [`uv`](https://docs.astral.sh/uv/)
- An OpenAI API key with access to the selected model

## Setup

Install the project and its dependencies from the repository root:

```bash
uv sync
```

Provide an API key through the environment:

```bash
export OPENAI_API_KEY="your-api-key"
```

Alternatively, create a `keys.json` file in the directory from which you run the command:

```json
{
  "openai": "your-api-key"
}
```

Keep API keys out of version control.

## Quick start

Run the included Rhode Island multi-organization example:

```bash
uv run tides-data-gen run ri_example \
  --output artifacts/ri_example \
  --scale-factor 50
```

Or run the standalone Discord example:

```bash
uv run tides-data-gen run discord \
  --output artifacts/discord \
  --scale-factor 100
```

After a run, open `visualizer.html` in the output directory or inspect the generated database with SQLite:

```bash
sqlite3 artifacts/ri_example/stage4/tides.db
```

SQLite table names are prefixed with the organization slug, such as `school_district__students`, to avoid collisions between organizations.

## Input format

Pass either a task directory or its `task.md` file to the `run` command.

### Multi-organization task

Use `task.md` for the overall study and place one Markdown description per organization in `organizations/`:

```text
my_study/
├── task.md
└── organizations/
    ├── housing_authority.md
    ├── public_health.md
    └── school_district.md
```

File names become organization slugs. Each organization description should explain the data the organization owns, the important entities and relationships, and any study-specific fields or behavior.

### Single-organization task

For a standalone database, only `task.md` is required:

```text
my_database/
└── task.md
```

When no `organizations/` Markdown files are present, the task directory name becomes the organization slug and `task.md` serves as both the task and organization description.

## Command-line options

```text
uv run tides-data-gen run TASK_PATH [OPTIONS]

Options:
  --output PATH         Output directory (default: artifacts/latest)
  --scale-factor INT    Base size used to derive table row counts (default: 100)
  --seed INT            Seed for deterministic local data generation (default: 13)
  --model MODEL         OpenAI model used by generation stages (default: gpt-5.4)
  --force               Regenerate model-produced artifacts instead of reusing them
```

The scale factor is not an exact row count. Each generated table has a model-selected multiplier, and its row count is approximately `scale factor × table multiplier`, with a minimum of one row.

Rerunning against the same output directory reuses existing model-generated stage artifacts by default, which reduces API calls and cost. The SQLite database, query results, run summary, and visualizer are rebuilt on every run. Use `--force` after changing task descriptions or when you want every model-generated stage regenerated.

## Output layout

```text
artifacts/my_run/
├── run_summary.json
├── visualizer.html
├── stage1/
│   ├── prompts/
│   ├── <organization>.json
│   └── <organization>.md
├── stage2/
│   ├── prompts/
│   ├── integrated_schema.json
│   └── linkages.md
├── stage3/
│   ├── column_groups.json
│   ├── column_groups.md
│   ├── correlations.md
│   ├── generator_module_spec.json
│   └── generators.py
└── stage4/
    ├── tides.db
    ├── example_queries.json
    ├── example_queries.sql
    └── query_results.json
```

Saved prompt files make model inputs inspectable. If a generated query fails or returns no rows, the pipeline asks the model to repair it and saves the repair prompts alongside the other stage 4 artifacts.

## Reproducibility and safety

- `--seed` makes local row generation reproducible when the cached schemas, column groups, and generated code are unchanged.
- Model responses can vary when artifacts are regenerated, even with the same seed.
- Runs make several OpenAI API calls, so runtime and cost increase with the number of organizations. Linkage analysis is performed for every pair of organizations.
- The pipeline writes model-generated Python to `stage3/generators.py` and imports it during database generation. Run the project only in an environment where executing generated code is acceptable, and review that file before reuse in a sensitive environment.
- The output is synthetic, but generated schemas and values should still be reviewed before they are shared or used to support decisions.

## Design overview

The pipeline represents each organization's data as a semantic schema containing relational tables, physical column types, keys, descriptions, canonical semantic types, and approximate scale multipliers. For multi-organization tasks, it compares every pair of schemas to identify high-confidence shared identifiers and harmonize their types. It then divides each table into column groups whose values should be generated together, while primary and foreign keys remain under runtime control. An OpenAI model writes generator functions for the non-structural groups, and the local runtime combines those functions with shared synthetic person records to preserve useful correlations and cross-organization overlap. The resulting rows are stored in one SQLite database, where organization-prefixed table names support validated aggregate queries without collisions.

## Acknowledgment

This material is based upon work supported by the National Science Foundation under Grant Number 2452779.
