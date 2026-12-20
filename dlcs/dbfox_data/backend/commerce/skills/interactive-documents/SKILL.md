---
name: interactive-documents
description: Create interactive answers, custom SVG, reactive controls, snapshot or project-data views, and standalone Web apps in the DBFox conversation and workspace.
---

# Interactive documents

Keep ordinary prose in Markdown. For local interaction, mix standalone dbfox-ui fences into the final answer. Each block starts with a single JSON header line and then ordinary HTML fragments. Send coherent elements on separate lines so they appear progressively.

```dbfox-ui
{"title":"几何关系","state":{"radius":32}}
<div class="grid">
<label>半径<input type="range" min="1" max="48" data-bind="radius"></label>
<output class="metric" data-text="fixed(PI * radius * radius, 2)"></output>
</div>
<svg viewBox="0 0 160 100"><circle cx="80" cy="50" :r="radius" fill="#3683c9"/></svg>
```

Use normal text, headings, sections, labels, tables, lists, details, meters, progress, outputs and basic SVG shapes, paths, groups and text. Classes row, spread, stack, grid, panel, metric, accent, muted and center inherit workspace styling. Use a viewBox, accessible labels and native controls. No CSS, links, event attributes, external media, scripts or arbitrary host calls in this mode.

- Initialize scalar variables in state. Bind input types range, number, text, date, checkbox, color or a select with option values using data-bind. Select values are strings.
- Optional computed maps names to expressions in dependency order, e.g. {"area":"PI * radius * radius"}. Refer to these values by name. sum(rows,'amount') requires numeric values and totals the current page only.
- data-text evaluates a scalar expression. data-if controls visibility. Prefix a permitted SVG attribute with a colon for a dynamic value. Use JavaScript-style arithmetic, comparisons, logical operators, ternaries, literals and abs, min, max, floor, ceil, pow, sqrt, sin, cos, round, log, number, fixed, format, len. Escape XML special characters inside attributes.
- data-each="rows" or data-each="[1,2,3]" repeats an element. Access datum, datum.field, datum['field name'] and zero-based i. Button data-set="radius" data-value="radius + 1" changes one variable. A button with data-ask="…" appends literal text to the user's draft for review.
- Users can expand into a tab, reset, inspect source or save parameters and markup as a new Markdown file. Modify a saved file with Pi's ordinary file tools. Keep stable variable names when revising it.

## Bind data without putting the rows in the answer

For a program result, add "file":"results/chart.json","fields":["label","value"] to the header. Use a relative project path. Write a UTF-8 JSON array of flat records with Python, DuckDB or another local tool. The workspace text limit is 1 MiB. Reduce large inputs upstream, retain precise decimals and long identifiers as strings. Keep sensitive data within authorized scopes. A project copy can outlive the original database grant.

For a cited database snapshot, use submit_answer with an inspected current-run complete query snapshot as evidence. Add "source":1,"version":1,"fields":["label","value"] using the actual one-based citation and exact snapshot version. Include at most 12 distinct fields. File and snapshot are alternatives. A saved Markdown file cannot inherit the conversation's snapshot authority.

```html
<table><tbody>
<tr data-each="rows"><td data-text="datum.label"></td><td data-text="datum.value"></td></tr>
</tbody></table>
```

For a snapshot only, add e.g. "filters":[{"field":"amount","operator":"gte","bind":"minimum"}],"sort":[{"field":"amount","direction":"desc"}]. Declare minimum in state and amount in fields. The host applies filters and sorting to the whole snapshot when the user reads it. Operators include equals, not_equals, gte, gt, lt, lte, contains, starts_with and ends_with.

The host offers explicit read, refresh and pagination. rows contains only the current page of up to 20 records. Never present local page arithmetic as a global result. Use SQL or the project program for full aggregates. In prose, use double dollar delimiters for math. Keep citations outside code fences.

## Open Web applications

For custom CSS, JavaScript, Canvas or WebGL use a standalone dbfox-app fence. First line is {"title":"…"} only. Follow with a complete self-contained HTML document. The user chooses to run it in the workspace. Inline scripts and styles work, external assets, network requests, frames and privileged APIs are unavailable. There is no database bridge. For larger apps, write an HTML project file starting with <!--dbfox-offline-app--> and edit it in place. Use the program that builds the file to refresh its authorized inputs. Do not embed credentials or rely on persistent browser storage.
