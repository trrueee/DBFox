---
name: interactive-documents
description: Create interactive answers, custom SVG, reactive controls, snapshot or project-data views, and standalone Web apps in the DBFox conversation and workspace.
---

# Compose an answer

Prefer prose when sufficient. Put a visual where it explains a relationship, or controls where a reader benefits from exploring alternatives. Keep related marks, numbers and controls in one block for shared state. Use Markdown around it, double dollars for display math, citations outside fences. Do not repeat the same heading or wrap everything in panels.

Start a dbfox-ui fence at column zero. First line is one JSON object ({} is valid), then HTML fragments. Emit complete lines for progressive display. Default inline. Optional title labels the view and its tab, display "panel" adds a visible toolbar.

```dbfox-ui
{"title":"Compare","state":{"items":[{"id":1,"x":3},{"id":2,"x":5}],"next":3,"picked":0},"computed":{"series":{"from":"items","filter":"datum.x >= 0","map":"{id:datum.id,y:datum.x*datum.x}","sort":"datum.y"},"total":"sum(series,'y')"}}
<div class="spread"><output class="metric" data-text="format(total)"></output><button data-update="{items:append(items,{id:next,x:0}),next:next+1}">Add</button></div>
<label class="row" data-each="items" data-key="id"><span data-text="datum.id"></span><input type="number" data-bind="items[].x"><button data-update="{items:remove(items,datum)}">Remove</button></label>
<figure aria-label="Squares" data-values="series" data-chart='{"mark":"bar","encoding":{"x":{"field":"id","type":"ordinal"},"y":{"field":"y","type":"quantitative"}}}' data-select="picked" data-field="id"></figure>
<p data-if="picked" data-text="'Selected '+picked"></p>
```

## Local interaction

- Use native headings, text, lists, tables, details, fieldset, labels, outputs, controls, meter and progress. Use row, spread, stack, grid, center, muted, accent, metric or panel classes. For custom proportions use style="display:grid;grid-template-columns:minmax(0,2fr) 1fr;gap:1rem". Inline CSS supports flex/grid, spacing, sizing, type, borders, opacity, color and background-color. Prefer inherited colors or var(--color-primary). No selectors, positioning, external media, URLs or raw handlers. Raster img accepts base64 PNG/JPEG/WebP/GIF.
- For original graphics, use SVG viewBox, groups, paths, shapes, labels, transforms, defs, linearGradient, radialGradient, stops and clipPath with local url(#id). Bind attributes like :r="radius" or :fill="picked === datum.id ? '#3281ce' : 'currentColor'". Give interactive marks aria-label. For statistics, figure takes a Vega-Lite mark (bar, line, area, point, circle, rect, tick, rule, arc), optional height and encoding. Channels x, y, color, size, theta, shape, detail, opacity accept field, type, optional title, aggregate, sort or timeUnit. Use simple field names. No external spec, transforms or scripts. data-values defaults to rows. Optional data-select stores one scalar data-field from a clicked mark.
- Initialize state with scalars, flat records or arrays of either. Bind range, number, checkbox, radio, text, month, date, time, color or select via data-bind="x", "settings.x" or "items[].x" on original records (filter/sort preserve identity, map creates new records). Radio and select use string values. Use stable unique data-key field names on repeated rows. Use data-if for visibility, data-text for scalar text. Repeated elements see datum, datum.field, datum['field name'] and zero-based i.
- computed definitions run in order. Each is an expression or a collection with from and optional filter, map, sort, descending. Sort sees mapped records. Use arithmetic, comparisons, logical operators, ternaries, literals, PI, abs, min, max, floor, ceil, pow, sqrt, sin, cos, round, log, number, fixed, format, len, sum(array,'numericField'), append and remove. Escape HTML special characters. No arbitrary JS.
- Buttons and SVG marks support data-set="x" data-value="x+1" or data-update with an object expression updating declared keys together. data-ask appends literal text to the user's draft for review. Users can expand, reset, inspect, save parameters with source or request changes. Edit a saved file with Pi file tools. Keep variable names stable. Never store secrets.

## Data

Bind at the top level for rows, or use named sources together. Each has an independent current page and read action. Use the alias directly in computed, data-each or data-values. Show empty states. Each page contains up to 20 records. Clearly distinguish page calculations from whole-source totals.

```json
{"state":{"since":"2026-01-01"},"sources":{"series":{"file":"summary.parquet","fields":["day"],"measures":{"amount":{"op":"sum","field":"value"}},"filters":[{"field":"day","operator":"gte","bind":"since"}],"sort":[{"field":"day","direction":"asc"}]},"targets":{"file":"plan.arrow","fields":["day","target"]}}}
```

- Python, Polars or DuckDB can write Parquet or Arrow IPC file/stream (.parquet, .arrow, .ipc) at the project root. When measures are present, fields are grouping columns. Filter before grouping, sort after it. Operations sum, avg, min, max, count(field). Dates are ISO strings, decimals and unsafe integers arrive as strings. Preserve identifiers and exact values. Use number only for approximate display. Small relative UTF-8 JSON arrays of flat records (1 MiB) support projection only.
- For a complete current-run query snapshot inspected and cited through submit_answer use {"source":1,"version":1,"fields":["label","value"]} with actual one-based citation and exact version. Select 1–12 distinct fields. Snapshots support filters and sort on selected columns. Operators equals, not_equals, gt, gte, lt, lte, contains, starts_with, ends_with. After the user reads a source, changing a bound scalar refreshes page one. Refresh does not rerun SQL. Use authorized tools or programs for new queries. Saved files cannot inherit conversation snapshot authority.

## Open applications

Use dbfox-app for arbitrary JavaScript, animation, Canvas or WebGL. One JSON header line with title, optional state and the same bindings, then self-contained HTML with inline CSS/scripts. It runs on demand in an isolated workspace view. No network, frames, credentials or database APIs. Read JSON.parse(document.getElementById('dbfox-input').textContent) for {state,data}, where data.rows and named pages start empty. Render data as text. Page changes restart the app. Keep immediate interactions local. To propose updated declared parameters call window.dbfoxPreview.submit(JSON.stringify({key:value})) for user review (4000 characters maximum). Plain text feedback can go to the conversation draft. Saved bound apps use Markdown with references, standalone apps use HTML. Never rely on browser storage or embed privileged data.
