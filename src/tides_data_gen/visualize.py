from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from tides_data_gen.models import ColumnGroupPlan, IntegratedSchemaBundle, OrganizationSchema


def render_schema_markdown(schema: OrganizationSchema) -> str:
    lines = [f"# {schema.organization_name}", "", schema.description, ""]
    lines.append("```mermaid")
    lines.append("erDiagram")
    for table in schema.tables:
        lines.append(f"  {table.name} {{")
        for column in table.columns:
            pk_marker = " PK" if column.name in table.primary_key else ""
            lines.append(f"    {column.physical_type} {column.name}{pk_marker}")
        lines.append("  }")
    for table in schema.tables:
        for fk in table.foreign_keys:
            lines.append(f"  {fk.reference_table} ||--o{{ {table.name} : {', '.join(fk.columns)}")
    lines.append("```")
    lines.append("")
    for table in schema.tables:
        lines.append(f"## {table.name}")
        lines.append("")
        lines.append(table.description)
        lines.append("")
        lines.append(f"Row semantics: {table.row_semantics}")
        lines.append("")
        for column in table.columns:
            nullability = "nullable" if column.nullable else "required"
            lines.append(
                f"- `{column.name}`: `{column.physical_type}` / `{column.semantic_type}` / {nullability}. {column.description}"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_linkages_markdown(bundle: IntegratedSchemaBundle) -> str:
    lines = ["# Cross-Organization Linkages", ""]
    if not bundle.linkages:
        lines.append("No cross-organization linkages were identified.")
        return "\n".join(lines) + "\n"
    lines.append("```mermaid")
    lines.append("graph LR")
    for linkage in bundle.linkages:
        left = f"{linkage.left.organization_slug}_{linkage.left.table_name}_{linkage.left.column_name}"
        right = f"{linkage.right.organization_slug}_{linkage.right.table_name}_{linkage.right.column_name}"
        left_label = (
            f"{linkage.left.organization_slug}.{linkage.left.table_name}.{linkage.left.column_name}"
        )
        right_label = (
            f"{linkage.right.organization_slug}.{linkage.right.table_name}.{linkage.right.column_name}"
        )
        lines.append(f'  {left}["{left_label}"] -->|{linkage.canonical_semantic_type}| {right}["{right_label}"]')
    lines.append("```")
    lines.append("")
    for linkage in bundle.linkages:
        lines.append(
            "- "
            f"`{linkage.left.organization_slug}.{linkage.left.table_name}.{linkage.left.column_name}` "
            f"<-> `{linkage.right.organization_slug}.{linkage.right.table_name}.{linkage.right.column_name}` "
            f"as `{linkage.canonical_semantic_type}` ({linkage.confidence}). {linkage.rationale}"
        )
    lines.append("")
    return "\n".join(lines)


def render_column_groups_markdown(plan: ColumnGroupPlan) -> str:
    lines = ["# Column Groups", ""]
    for group in plan.groups:
        lines.append(
            f"- `{group.group_id}` in `{group.organization_slug}.{group.table_name}`: "
            f"{', '.join(group.column_names)}. {group.rationale}"
        )
        if group.runtime_managed:
            lines.append("  Runtime-managed due to structural integrity requirements.")
        elif group.generator_function_name:
            lines.append(f"  Generator: `{group.generator_function_name}`.")
    return "\n".join(lines).replace("\n  ", "\n") + "\n"


def write_visualizations(
    *,
    stage1_dir: Path,
    stage2_dir: Path,
    stage3_dir: Path,
    schemas: list[OrganizationSchema],
    integrated: IntegratedSchemaBundle,
    column_groups: ColumnGroupPlan,
) -> None:
    for schema in schemas:
        (stage1_dir / f"{schema.organization_slug}.md").write_text(render_schema_markdown(schema))
    (stage2_dir / "linkages.md").write_text(render_linkages_markdown(integrated))
    (stage3_dir / "column_groups.md").write_text(render_column_groups_markdown(column_groups))

def _build_table_preview(
    connection: sqlite3.Connection,
    *,
    schema: OrganizationSchema,
    row_limit: int,
) -> list[dict[str, Any]]:
    previews: list[dict[str, Any]] = []
    connection.row_factory = sqlite3.Row
    cursor = connection.cursor()
    for table in schema.tables:
        sql_table = f"{schema.organization_slug}__{table.name}"
        row_count = int(cursor.execute(f'SELECT COUNT(*) FROM "{sql_table}"').fetchone()[0])
        rows = cursor.execute(f'SELECT * FROM "{sql_table}" LIMIT {row_limit}').fetchall()
        previews.append(
            {
                "organization_slug": schema.organization_slug,
                "organization_name": schema.organization_name,
                "table_name": table.name,
                "sql_table_name": sql_table,
                "description": table.description,
                "row_count": row_count,
                "columns": [
                    {
                        "name": column.name,
                        "physical_type": column.physical_type,
                        "semantic_type": column.semantic_type,
                        "description": column.description,
                        "nullable": column.nullable,
                        "pii": column.pii,
                    }
                    for column in table.columns
                ],
                "rows": [dict(row) for row in rows],
                "primary_key": table.primary_key,
            }
        )
    return previews


def build_visualizer_payload(
    *,
    task_root: Path,
    output_dir: Path,
    model: str,
    scale_factor: int,
    schemas: list[OrganizationSchema],
    integrated: IntegratedSchemaBundle,
    column_groups: ColumnGroupPlan,
    db_path: Path,
    query_results: list[dict[str, Any]],
    row_limit: int = 250,
) -> dict[str, Any]:
    connection = sqlite3.connect(db_path)
    table_previews: list[dict[str, Any]] = []
    for schema in integrated.schemas:
        table_previews.extend(_build_table_preview(connection, schema=schema, row_limit=row_limit))
    connection.close()
    return {
        "meta": {
            "task_root": str(task_root),
            "output_dir": str(output_dir),
            "model": model,
            "scale_factor": scale_factor,
            "database_path": str(db_path),
            "row_preview_limit": row_limit,
        },
        "schemas": [schema.model_dump(mode="json") for schema in schemas],
        "integrated": integrated.model_dump(mode="json"),
        "column_groups": column_groups.model_dump(mode="json"),
        "query_results": query_results,
        "table_previews": table_previews,
    }


def _json_for_script(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=True)


def render_visualizer_html(payload: dict[str, Any]) -> str:
    payload_json = _json_for_script(payload)
    return f"""<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>TIDES Visualizer</title>
    <style>
      :root {{
        --bg: #f3efe6;
        --panel: rgba(255, 251, 244, 0.88);
        --panel-strong: #fffaf2;
        --ink: #1f1d1a;
        --muted: #6b6258;
        --line: rgba(68, 54, 36, 0.14);
        --accent: #116466;
        --accent-soft: #d8ece6;
        --accent-warm: #d97a2b;
        --accent-cool: #2f5d80;
        --danger: #8b2e2e;
        --shadow: 0 20px 45px rgba(61, 44, 28, 0.12);
        --radius: 18px;
      }}
      * {{
        box-sizing: border-box;
      }}
      body {{
        margin: 0;
        font-family: "Iowan Old Style", "Palatino Linotype", "Book Antiqua", Georgia, serif;
        color: var(--ink);
        background:
          radial-gradient(circle at top left, rgba(17, 100, 102, 0.14), transparent 28%),
          radial-gradient(circle at top right, rgba(217, 122, 43, 0.16), transparent 24%),
          linear-gradient(180deg, #f8f4ec 0%, #f1e8d9 100%);
        min-height: 100vh;
      }}
      .shell {{
        max-width: 1500px;
        margin: 0 auto;
        padding: 24px;
      }}
      .hero {{
        background: linear-gradient(135deg, rgba(255,255,255,0.86), rgba(249, 240, 224, 0.82));
        border: 1px solid var(--line);
        border-radius: 28px;
        box-shadow: var(--shadow);
        padding: 28px;
        position: relative;
        overflow: hidden;
      }}
      .hero::after {{
        content: "";
        position: absolute;
        inset: auto -100px -120px auto;
        width: 320px;
        height: 320px;
        border-radius: 50%;
        background: radial-gradient(circle, rgba(17, 100, 102, 0.14), transparent 68%);
      }}
      .eyebrow {{
        letter-spacing: 0.14em;
        text-transform: uppercase;
        font-size: 12px;
        color: var(--accent);
        margin-bottom: 10px;
      }}
      h1 {{
        margin: 0;
        font-size: clamp(34px, 5vw, 58px);
        line-height: 0.95;
      }}
      .subhead {{
        max-width: 820px;
        margin-top: 12px;
        color: var(--muted);
        font-size: 18px;
        line-height: 1.45;
      }}
      .stats {{
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
        gap: 12px;
        margin-top: 22px;
      }}
      .stat {{
        background: var(--panel);
        border: 1px solid var(--line);
        border-radius: 16px;
        padding: 14px 16px;
      }}
      .stat strong {{
        display: block;
        font-size: 28px;
        color: var(--accent-cool);
      }}
      .stat span {{
        color: var(--muted);
        font-size: 13px;
      }}
      .toolbar {{
        display: flex;
        flex-wrap: wrap;
        gap: 10px;
        margin: 18px 0 24px;
      }}
      .tab {{
        border: 1px solid var(--line);
        background: rgba(255,255,255,0.65);
        color: var(--ink);
        border-radius: 999px;
        padding: 10px 16px;
        cursor: pointer;
        transition: transform 0.18s ease, background 0.18s ease, border-color 0.18s ease;
      }}
      .tab:hover {{
        transform: translateY(-1px);
      }}
      .tab.active {{
        background: var(--ink);
        color: #fff9f1;
        border-color: var(--ink);
      }}
      .view {{
        display: none;
      }}
      .view.active {{
        display: block;
        animation: rise 0.28s ease;
      }}
      @keyframes rise {{
        from {{ opacity: 0; transform: translateY(8px); }}
        to {{ opacity: 1; transform: translateY(0); }}
      }}
      .layout {{
        display: grid;
        grid-template-columns: 300px minmax(0, 1fr);
        gap: 18px;
      }}
      .sidebar, .panel {{
        background: var(--panel);
        border: 1px solid var(--line);
        border-radius: var(--radius);
        box-shadow: var(--shadow);
      }}
      .sidebar {{
        padding: 16px;
        align-self: start;
        position: sticky;
        top: 24px;
      }}
      .panel {{
        padding: 18px;
      }}
      .section-title {{
        margin: 0 0 12px;
        font-size: 13px;
        color: var(--muted);
        text-transform: uppercase;
        letter-spacing: 0.12em;
      }}
      .list-button {{
        width: 100%;
        text-align: left;
        border: 1px solid transparent;
        background: transparent;
        padding: 12px 12px;
        border-radius: 14px;
        cursor: pointer;
        color: inherit;
        margin-bottom: 8px;
      }}
      .list-button:hover {{
        background: rgba(17,100,102,0.06);
      }}
      .list-button.active {{
        background: linear-gradient(135deg, rgba(17,100,102,0.14), rgba(47,93,128,0.12));
        border-color: rgba(17,100,102,0.18);
      }}
      .org-label {{
        font-size: 17px;
        font-weight: 700;
      }}
      .meta {{
        color: var(--muted);
        font-size: 13px;
        margin-top: 4px;
      }}
      .table-grid {{
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
        gap: 14px;
      }}
      .table-card {{
        border: 1px solid var(--line);
        border-radius: 18px;
        padding: 16px;
        background: rgba(255,255,255,0.7);
      }}
      .table-card header {{
        display: flex;
        justify-content: space-between;
        gap: 10px;
        align-items: start;
        margin-bottom: 10px;
      }}
      .table-name {{
        font-size: 22px;
        margin: 0;
      }}
      .pill-row {{
        display: flex;
        flex-wrap: wrap;
        gap: 8px;
        margin: 8px 0 12px;
      }}
      .pill {{
        display: inline-flex;
        align-items: center;
        gap: 6px;
        font-size: 12px;
        border-radius: 999px;
        border: 1px solid var(--line);
        background: var(--panel-strong);
        padding: 6px 10px;
      }}
      .pill.pk {{
        border-color: rgba(17,100,102,0.25);
        color: var(--accent);
      }}
      .pill.linked {{
        border-color: rgba(47,93,128,0.25);
        color: var(--accent-cool);
      }}
      .pill.pii {{
        border-color: rgba(217,122,43,0.35);
        color: var(--accent-warm);
      }}
      .column-list {{
        display: grid;
        gap: 8px;
      }}
      .column-row {{
        border: 1px solid var(--line);
        border-radius: 14px;
        padding: 10px 12px;
        background: rgba(255, 250, 243, 0.8);
      }}
      .column-row strong {{
        font-size: 15px;
      }}
      .column-meta {{
        color: var(--muted);
        font-size: 12px;
        margin-top: 4px;
      }}
      .column-desc {{
        margin-top: 6px;
        font-size: 13px;
        line-height: 1.35;
      }}
      .filters {{
        display: flex;
        flex-wrap: wrap;
        gap: 10px;
        margin-bottom: 16px;
      }}
      .filters input, .filters select {{
        border-radius: 12px;
        border: 1px solid var(--line);
        background: rgba(255,255,255,0.78);
        padding: 10px 12px;
        font: inherit;
        min-width: 180px;
      }}
      .group-card, .link-card, .query-card {{
        border: 1px solid var(--line);
        border-radius: 18px;
        padding: 16px;
        background: rgba(255,255,255,0.72);
        margin-bottom: 14px;
      }}
      .group-columns {{
        display: flex;
        flex-wrap: wrap;
        gap: 8px;
        margin-top: 10px;
      }}
      .group-columns span {{
        border-radius: 999px;
        padding: 6px 10px;
        background: var(--accent-soft);
        color: var(--accent);
        font-size: 12px;
      }}
      .group-columns span.runtime {{
        background: rgba(217,122,43,0.14);
        color: var(--accent-warm);
      }}
      .link-map {{
        display: grid;
        grid-template-columns: repeat(3, minmax(0, 1fr));
        gap: 14px;
        margin-top: 16px;
      }}
      .link-org {{
        border: 1px solid var(--line);
        border-radius: 18px;
        padding: 14px;
        background: rgba(255,255,255,0.7);
      }}
      .link-org h3 {{
        margin: 0 0 10px;
      }}
      .link-badge {{
        display: block;
        width: 100%;
        text-align: left;
        margin-bottom: 8px;
        padding: 10px 12px;
        border-radius: 14px;
        border: 1px solid rgba(17,100,102,0.18);
        background: rgba(216,236,230,0.45);
        cursor: pointer;
      }}
      .link-badge.active {{
        background: var(--accent);
        color: white;
      }}
      .data-grid {{
        overflow: auto;
        border-radius: 16px;
        border: 1px solid var(--line);
      }}
      table {{
        width: 100%;
        border-collapse: collapse;
        font-size: 13px;
      }}
      th, td {{
        padding: 10px 12px;
        border-bottom: 1px solid var(--line);
        text-align: left;
        vertical-align: top;
      }}
      th {{
        position: sticky;
        top: 0;
        background: #f4ece0;
        z-index: 1;
      }}
      .empty {{
        border: 1px dashed var(--line);
        border-radius: 18px;
        padding: 20px;
        color: var(--muted);
        background: rgba(255,255,255,0.4);
      }}
      .markdown {{
        line-height: 1.6;
      }}
      .markdown h1, .markdown h2, .markdown h3 {{
        line-height: 1.1;
        margin-top: 24px;
      }}
      .markdown h4 {{
        line-height: 1.15;
        margin-top: 20px;
        margin-bottom: 8px;
        font-size: 18px;
      }}
      .markdown ul {{
        padding-left: 20px;
      }}
      .markdown code {{
        font-family: "SFMono-Regular", Consolas, "Liberation Mono", Menlo, monospace;
        font-size: 0.94em;
        padding: 2px 6px;
        border-radius: 8px;
        background: rgba(17, 100, 102, 0.08);
        color: var(--accent-cool);
      }}
      .split {{
        display: grid;
        grid-template-columns: 1.15fr 0.85fr;
        gap: 18px;
      }}
      pre.sql {{
        white-space: pre-wrap;
        word-break: break-word;
        background: #1d1b18;
        color: #f7f1e7;
        border-radius: 16px;
        padding: 14px;
        overflow: auto;
        font-size: 12px;
      }}
      @media (max-width: 1080px) {{
        .layout, .split, .link-map {{
          grid-template-columns: 1fr;
        }}
        .sidebar {{
          position: static;
        }}
      }}
    </style>
  </head>
  <body>
    <script id="payload" type="application/json">{payload_json}</script>
    <div class="shell">
      <section class="hero">
        <div class="eyebrow">TIDES Visualizer</div>
        <h1>Schemas, Linkages, Generators, and Data in One Surface</h1>
        <div class="subhead" id="subhead"></div>
        <div class="stats" id="stats"></div>
      </section>

      <div class="toolbar" id="tabs"></div>
      <main id="views"></main>
    </div>

    <script>
      const payload = JSON.parse(document.getElementById("payload").textContent);
      const tabs = [
        {{ id: "overview", label: "Overview" }},
        {{ id: "schemas", label: "Schemas" }},
        {{ id: "groups", label: "Column Groups" }},
        {{ id: "linkages", label: "Linkages" }},
        {{ id: "data", label: "Data Explorer" }},
        {{ id: "queries", label: "Queries" }},
      ];

      const state = {{
        activeTab: "overview",
        schemaOrg: payload.schemas[0]?.organization_slug ?? "",
        groupOrg: "all",
        groupSearch: "",
        linkType: "all",
        selectedLinkColumn: "",
        dataTable: payload.table_previews[0]?.sql_table_name ?? "",
        dataSearch: "",
      }};

      const schemaMap = Object.fromEntries(payload.schemas.map((schema) => [schema.organization_slug, schema]));
      const previewMap = Object.fromEntries(payload.table_previews.map((preview) => [preview.sql_table_name, preview]));
      const groupMap = payload.column_groups.groups.reduce((acc, group) => {{
        const key = `${{group.organization_slug}}.${{group.table_name}}`;
        acc[key] = acc[key] || [];
        acc[key].push(group);
        return acc;
      }}, {{}});
      const linkedColumns = new Set();
      for (const linkage of payload.integrated.linkages) {{
        linkedColumns.add(`${{linkage.left.organization_slug}}.${{linkage.left.table_name}}.${{linkage.left.column_name}}`);
        linkedColumns.add(`${{linkage.right.organization_slug}}.${{linkage.right.table_name}}.${{linkage.right.column_name}}`);
      }}

      function countTables() {{
        return payload.schemas.reduce((sum, schema) => sum + schema.tables.length, 0);
      }}

      function countColumns() {{
        return payload.schemas.reduce((sum, schema) => sum + schema.tables.reduce((inner, table) => inner + table.columns.length, 0), 0);
      }}

      function statCard(value, label) {{
        return `<div class="stat"><strong>${{value}}</strong><span>${{label}}</span></div>`;
      }}

      function escapeHtml(value) {{
        return String(value ?? "")
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;")
          .replace(/"/g, "&quot;");
      }}

      function renderTabs() {{
        document.getElementById("tabs").innerHTML = tabs
          .map((tab) => `<button class="tab ${{state.activeTab === tab.id ? "active" : ""}}" data-tab="${{tab.id}}">${{tab.label}}</button>`)
          .join("");
        document.querySelectorAll(".tab").forEach((button) => {{
          button.addEventListener("click", () => {{
            state.activeTab = button.dataset.tab;
            render();
          }});
        }});
      }}

      function renderHero() {{
        document.getElementById("subhead").textContent =
          `Task: ${{payload.meta.task_root}}. Model: ${{payload.meta.model}}. Scale factor: ${{payload.meta.scale_factor}}.`;
        document.getElementById("stats").innerHTML = [
          statCard(payload.schemas.length, "Organizations"),
          statCard(countTables(), "Tables"),
          statCard(countColumns(), "Columns"),
          statCard(payload.integrated.linkages.length, "Cross-org Linkages"),
          statCard(payload.column_groups.groups.length, "Column Groups"),
          statCard(payload.query_results.length, "Query Views"),
        ].join("");
      }}

      function orgButtons(activeSlug, handler) {{
        return payload.schemas.map((schema) => `
          <button class="list-button ${{activeSlug === schema.organization_slug ? "active" : ""}}" data-org="${{schema.organization_slug}}">
            <div class="org-label">${{schema.organization_name}}</div>
            <div class="meta">${{schema.tables.length}} tables</div>
          </button>
        `).join("");
      }}

      function tableCard(schema, table) {{
        const groups = groupMap[`${{schema.organization_slug}}.${{table.name}}`] || [];
        const groupIndex = new Map();
        groups.forEach((group, idx) => group.column_names.forEach((column) => groupIndex.set(column, idx)));
        return `
          <article class="table-card">
            <header>
              <div>
                <h3 class="table-name">${{table.name}}</h3>
                <div class="meta">${{table.row_semantics}}</div>
              </div>
              <div class="pill-row">
                <span class="pill">${{table.entity_type}}</span>
                <span class="pill">${{table.scale_factor_multiplier}}x scale</span>
              </div>
            </header>
            <p>${{escapeHtml(table.description)}}</p>
            <div class="column-list">
              ${{
                table.columns
                  .map((column) => {{
                    const columnKey = `${{schema.organization_slug}}.${{table.name}}.${{column.name}}`;
                    const classes = ["column-row"];
                    const pills = [
                      `<span class="pill">${{column.physical_type}}</span>`,
                      `<span class="pill">${{escapeHtml(column.semantic_type)}}</span>`,
                    ];
                    if (table.primary_key.includes(column.name)) pills.push(`<span class="pill pk">PK</span>`);
                    if (column.pii) pills.push(`<span class="pill pii">PII</span>`);
                    if (linkedColumns.has(columnKey)) pills.push(`<span class="pill linked">Linked</span>`);
                    if (groupIndex.has(column.name)) pills.push(`<span class="pill">Group ${{groupIndex.get(column.name) + 1}}</span>`);
                    return `
                      <div class="${{classes.join(" ")}}">
                        <strong>${{column.name}}</strong>
                        <div class="pill-row">${{pills.join("")}}</div>
                        <div class="column-meta">${{column.nullable ? "nullable" : "required"}}</div>
                        <div class="column-desc">${{escapeHtml(column.description)}}</div>
                      </div>
                    `;
                  }})
                  .join("")
              }}
            </div>
          </article>
        `;
      }}

      function renderOverview() {{
        const orgCards = payload.schemas.map((schema) => {{
          const tables = schema.tables.map((table) => `<span class="pill">${{table.name}}</span>`).join("");
          return `
            <article class="table-card">
              <h3 class="table-name">${{schema.organization_name}}</h3>
              <p>${{escapeHtml(schema.description)}}</p>
              <div class="pill-row">
                <span class="pill">${{schema.tables.length}} tables</span>
              </div>
              <div class="pill-row">${{tables}}</div>
            </article>
          `;
        }}).join("");

        const topLinks = payload.integrated.linkages.slice(0, 8).map((linkage) => `
          <div class="link-card">
            <strong>${{linkage.canonical_semantic_type}}</strong>
            <div class="meta">${{linkage.left.organization_slug}}.${{linkage.left.table_name}}.${{linkage.left.column_name}} ↔ ${{linkage.right.organization_slug}}.${{linkage.right.table_name}}.${{linkage.right.column_name}}</div>
            <p>${{escapeHtml(linkage.rationale)}}</p>
          </div>
        `).join("") || `<div class="empty">No cross-organization linkages were identified.</div>`;

        return `
          <section class="view active">
            <div class="split">
              <div class="panel">
                <div class="section-title">Organizations</div>
                <div class="table-grid">${{orgCards}}</div>
              </div>
              <div class="panel">
                <div class="section-title">Linkage Snapshot</div>
                ${{topLinks}}
              </div>
            </div>
          </section>
        `;
      }}

      function renderSchemas() {{
        const schema = schemaMap[state.schemaOrg] || payload.schemas[0];
        return `
          <section class="view active">
            <div class="layout">
              <aside class="sidebar">
                <div class="section-title">Organizations</div>
                ${{orgButtons(schema.organization_slug)}}
              </aside>
              <div class="panel">
                <div class="section-title">${{schema.organization_name}}</div>
                <p>${{escapeHtml(schema.description)}}</p>
                <div class="table-grid">
                  ${{schema.tables.map((table) => tableCard(schema, table)).join("")}}
                </div>
              </div>
            </div>
          </section>
        `;
      }}

      function renderGroups() {{
        const groups = payload.column_groups.groups.filter((group) => {{
          const matchesOrg = state.groupOrg === "all" || group.organization_slug === state.groupOrg;
          const needle = state.groupSearch.trim().toLowerCase();
          const haystack = `${{group.organization_slug}} ${{group.table_name}} ${{group.group_id}} ${{group.column_names.join(" ")}} ${{group.rationale}}`.toLowerCase();
          return matchesOrg && (!needle || haystack.includes(needle));
        }});
        const cards = groups.map((group) => `
          <article class="group-card">
            <strong>${{group.group_id}}</strong>
            <div class="meta">${{group.organization_slug}} / ${{group.table_name}}${{group.generator_function_name ? ` / ${{group.generator_function_name}}` : ""}}</div>
            <p>${{escapeHtml(group.rationale)}}</p>
            <div class="group-columns">
              ${{group.column_names.map((name) => `<span class="${{group.runtime_managed ? "runtime" : ""}}">${{name}}</span>`).join("")}}
            </div>
          </article>
        `).join("") || `<div class="empty">No column groups match the current filters.</div>`;
        return `
          <section class="view active">
            <div class="panel">
              <div class="section-title">Column Group Explorer</div>
              <div class="filters">
                <select id="group-org">
                  <option value="all">All organizations</option>
                  ${{payload.schemas.map((schema) => `<option value="${{schema.organization_slug}}" ${{state.groupOrg === schema.organization_slug ? "selected" : ""}}>${{schema.organization_name}}</option>`).join("")}}
                </select>
                <input id="group-search" type="search" placeholder="Search groups, tables, columns" value="${{escapeHtml(state.groupSearch)}}">
              </div>
              ${{cards}}
            </div>
          </section>
        `;
      }}

      function getFilteredLinkages() {{
        return payload.integrated.linkages.filter((linkage) => state.linkType === "all" || linkage.canonical_semantic_type === state.linkType);
      }}

      function getVisibleLinkages() {{
        const filtered = getFilteredLinkages();
        return filtered.filter((linkage) => {{
          const leftKey = `${{linkage.left.organization_slug}}.${{linkage.left.table_name}}.${{linkage.left.column_name}}`;
          const rightKey = `${{linkage.right.organization_slug}}.${{linkage.right.table_name}}.${{linkage.right.column_name}}`;
          return !state.selectedLinkColumn || state.selectedLinkColumn === leftKey || state.selectedLinkColumn === rightKey;
        }});
      }}

      function renderLinkageCardsHtml() {{
        const visibleLinkages = getVisibleLinkages();
        return visibleLinkages.map((linkage) => {{
          const leftKey = `${{linkage.left.organization_slug}}.${{linkage.left.table_name}}.${{linkage.left.column_name}}`;
          const rightKey = `${{linkage.right.organization_slug}}.${{linkage.right.table_name}}.${{linkage.right.column_name}}`;
          return `
            <article class="link-card">
              <strong>${{linkage.canonical_semantic_type}}</strong>
              <div class="meta">${{linkage.confidence}} confidence</div>
              <p><code>${{leftKey}}</code> ↔ <code>${{rightKey}}</code></p>
              <p>${{escapeHtml(linkage.rationale)}}</p>
            </article>
          `;
        }}).join("") || `<div class="empty">No linkages match the current filter.</div>`;
      }}

      function renderLinkageOrgBlocksHtml() {{
        const filtered = getFilteredLinkages();
        return payload.schemas.map((schema) => {{
          const relatedColumns = new Set();
          filtered.forEach((linkage) => {{
            if (linkage.left.organization_slug === schema.organization_slug) {{
              relatedColumns.add(`${{linkage.left.table_name}}.${{linkage.left.column_name}}`);
            }}
            if (linkage.right.organization_slug === schema.organization_slug) {{
              relatedColumns.add(`${{linkage.right.table_name}}.${{linkage.right.column_name}}`);
            }}
          }});
          const buttons = [...relatedColumns].sort().map((key) => {{
            const fullKey = `${{schema.organization_slug}}.${{key}}`;
            return `<button class="link-badge ${{state.selectedLinkColumn === fullKey ? "active" : ""}}" data-column="${{fullKey}}">${{key}}</button>`;
          }}).join("") || `<div class="meta">No linked columns under current filter.</div>`;
          return `<div class="link-org"><h3>${{schema.organization_name}}</h3>${{buttons}}</div>`;
        }}).join("");
      }}

      function bindLinkageControls() {{
        const linkType = document.getElementById("link-type");
        if (linkType) linkType.addEventListener("change", (event) => {{
          state.linkType = event.target.value;
          state.selectedLinkColumn = "";
          updateLinkageView();
        }});
        document.querySelectorAll(".link-badge").forEach((button) => {{
          button.addEventListener("click", () => {{
            state.selectedLinkColumn = state.selectedLinkColumn === button.dataset.column ? "" : button.dataset.column;
            updateLinkageView();
          }});
        }});
      }}

      function updateLinkageView() {{
        const mapNode = document.getElementById("linkage-map");
        const detailNode = document.getElementById("linkage-details");
        if (!mapNode || !detailNode) return;
        mapNode.innerHTML = renderLinkageOrgBlocksHtml();
        detailNode.innerHTML = renderLinkageCardsHtml();
        bindLinkageControls();
      }}

      function renderLinkages() {{
        const semanticTypes = [...new Set(payload.integrated.linkages.map((linkage) => linkage.canonical_semantic_type))].sort();
        const filtered = payload.integrated.linkages.filter((linkage) => state.linkType === "all" || linkage.canonical_semantic_type === state.linkType);

        return `
          <section class="view active">
            <div class="split">
              <div class="panel">
                <div class="section-title">Linkage Filters</div>
                <div class="filters">
                  <select id="link-type">
                    <option value="all">All semantic link types</option>
                    ${{semanticTypes.map((type) => `<option value="${{escapeHtml(type)}}" ${{state.linkType === type ? "selected" : ""}}>${{type}}</option>`).join("")}}
                  </select>
                </div>
                <div class="link-map" id="linkage-map">${{renderLinkageOrgBlocksHtml()}}</div>
              </div>
              <div class="panel">
                <div class="section-title">Linkage Details</div>
                <div id="linkage-details">${{renderLinkageCardsHtml()}}</div>
              </div>
            </div>
          </section>
        `;
      }}

      function renderData() {{
        const preview = previewMap[state.dataTable] || payload.table_previews[0];
        const search = state.dataSearch.trim().toLowerCase();
        const rows = preview.rows.filter((row) => {{
          if (!search) return true;
          return Object.values(row).some((value) => String(value ?? "").toLowerCase().includes(search));
        }});
        const headers = preview.columns.map((column) => `<th>${{column.name}}<div class="meta">${{column.physical_type}}</div></th>`).join("");
        const body = rows.map((row) => `
          <tr>${{preview.columns.map((column) => `<td>${{escapeHtml(row[column.name] ?? "")}}</td>`).join("")}}</tr>
        `).join("") || `<tr><td colspan="${{preview.columns.length}}">No rows match the current filter.</td></tr>`;
        return `
          <section class="view active">
            <div class="panel">
              <div class="section-title">Generated Data Explorer</div>
              <div class="filters">
                <select id="data-table">
                  ${{payload.table_previews.map((table) => `<option value="${{table.sql_table_name}}" ${{table.sql_table_name === preview.sql_table_name ? "selected" : ""}}>${{table.organization_name}} / ${{table.table_name}}</option>`).join("")}}
                </select>
                <input id="data-search" type="search" placeholder="Search preview rows" value="${{escapeHtml(state.dataSearch)}}">
              </div>
              <p><strong>${{preview.organization_name}} / ${{preview.table_name}}</strong> · showing ${{rows.length}} of up to ${{payload.meta.row_preview_limit}} sample rows</p>
              <p>${{escapeHtml(preview.description)}}</p>
              <div class="data-grid">
                <table>
                  <thead><tr>${{headers}}</tr></thead>
                  <tbody>${{body}}</tbody>
                </table>
              </div>
            </div>
          </section>
        `;
      }}

      function renderQueries() {{
        const cards = payload.query_results.map((query) => {{
          const headers = query.rows.length ? Object.keys(query.rows[0]) : [];
          return `
            <article class="query-card">
              <strong>${{query.name}}</strong>
              <p>${{escapeHtml(query.description)}}</p>
              <pre class="sql">${{escapeHtml(query.sql)}}</pre>
              ${{
                query.rows.length
                  ? `
                    <div class="data-grid">
                      <table>
                        <thead><tr>${{headers.map((header) => `<th>${{header}}</th>`).join("")}}</tr></thead>
                        <tbody>
                          ${{
                            query.rows
                              .map((row) => `<tr>${{headers.map((header) => `<td>${{escapeHtml(row[header] ?? "")}}</td>`).join("")}}</tr>`)
                              .join("")
                          }}
                        </tbody>
                      </table>
                    </div>
                  `
                  : `<div class="empty">This query has no preview rows.</div>`
              }}
            </article>
          `;
        }}).join("");
        return `
          <section class="view active">
            <div class="panel">
              <div class="section-title">Example Analytical Queries</div>
              ${{cards}}
            </div>
          </section>
        `;
      }}

      function renderViews() {{
        const viewHtml = {{
          overview: renderOverview(),
          schemas: renderSchemas(),
          groups: renderGroups(),
          linkages: renderLinkages(),
          data: renderData(),
          queries: renderQueries(),
        }}[state.activeTab];
        document.getElementById("views").innerHTML = viewHtml;

        document.querySelectorAll("[data-org]").forEach((button) => {{
          button.addEventListener("click", () => {{
            state.schemaOrg = button.dataset.org;
            render();
          }});
        }});
        const groupOrg = document.getElementById("group-org");
        if (groupOrg) groupOrg.addEventListener("change", (event) => {{
          state.groupOrg = event.target.value;
          render();
        }});
        const groupSearch = document.getElementById("group-search");
        if (groupSearch) groupSearch.addEventListener("input", (event) => {{
          state.groupSearch = event.target.value;
          render();
        }});
        const linkType = document.getElementById("link-type");
        if (linkType && state.activeTab !== "linkages") linkType.addEventListener("change", (event) => {{
          state.linkType = event.target.value;
          state.selectedLinkColumn = "";
          render();
        }});
        if (state.activeTab === "linkages") {{
          bindLinkageControls();
        }}
        const dataTable = document.getElementById("data-table");
        if (dataTable) dataTable.addEventListener("change", (event) => {{
          state.dataTable = event.target.value;
          render();
        }});
        const dataSearch = document.getElementById("data-search");
        if (dataSearch) dataSearch.addEventListener("input", (event) => {{
          state.dataSearch = event.target.value;
          render();
        }});
      }}

      function render() {{
        renderHero();
        renderTabs();
        renderViews();
      }}

      render();
    </script>
  </body>
</html>
"""


def write_interactive_visualizer(
    *,
    output_dir: Path,
    task_root: Path,
    model: str,
    scale_factor: int,
    schemas: list[OrganizationSchema],
    integrated: IntegratedSchemaBundle,
    column_groups: ColumnGroupPlan,
    db_path: Path,
    query_results: list[dict[str, Any]],
) -> Path:
    payload = build_visualizer_payload(
        task_root=task_root,
        output_dir=output_dir,
        model=model,
        scale_factor=scale_factor,
        schemas=schemas,
        integrated=integrated,
        column_groups=column_groups,
        db_path=db_path,
        query_results=query_results,
    )
    html = render_visualizer_html(payload)
    path = output_dir / "visualizer.html"
    path.write_text(html)
    return path
