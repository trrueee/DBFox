# Generated analysis surfaces

> 文档类型：原桌面候选验证
> 状态：草案
> 最后核验：2026-12-15
> 适用范围：原有声明式分析视图及渲染器。新主干见 [V2 研发交接](../../v2/README.md)。

DBFox accepts a declarative component graph composed for the task, not a disposable HTML application. Conversation preview and saved artifacts use the same component catalog and renderer. The catalog includes descriptive text, field selectors, row counts, row tables, and frequency bars. A selector can link any combination of counts, tables and bars locally without another model call.

## Two product paths

- **Save and reopen:** `dbfox.visualization/generated_surface_create` publishes a regular `dbfox.visualization.generated_surface` Artifact through the Visualization DLC's existing tool runtime. It stores only the typed design. The source is a contract-checked query snapshot at the specified Artifact version in the same authorized conversation. Its durable `derived_from` and resource references are emitted by the tool, not accepted from the model. Use the ordinary Artifact embed in the final response, or open it from the Workbench. The renderer checks the source relationship again before offering a fresh read and provides the Workbench's existing **请 Agent 核对** action. That action carries the Artifact reference via the normal Composer; it does not auto-send or include raw cell values.
- **Transient explanation:** an accepted final answer may include one standalone `dbfox-ui-v2` fenced block referencing an Evidence citation to a materialized snapshot produced in the same run. The first line is a header, and each subsequent JSON line atomically puts or removes a catalog component. During streaming, complete frames can show a layout preview only. Data access remains disabled until the answer is accepted and the user requests a read. The original `dbfox-ui-v1` path remains readable.

For example, the following defines a count and table linked to a selector (field names are from an actual snapshot; the version and citation below are illustrative):

~~~~markdown
门店核对。{{cite:artifact_example}}

```dbfox-ui-v2
{"surface":"stores","title":"门店分布","source":1,"version":3,"columns":2}
{"put":{"id":"store","type":"select","title":"选择门店","field":"门店"}}
{"put":{"id":"count","type":"count","title":"匹配行数","where":"store"}}
{"put":{"id":"rows","type":"table","title":"明细","fields":["门店","件数"],"where":"store"}}
```
~~~~

## Boundaries and design

[A2UI messages](https://a2ui.org/concepts/messages/) informed the separation of presentation mutations and data. [AG-UI events](https://docs.ag-ui.com/concepts/events) describe broader transport/lifecycle; DBFox keeps its existing persisted SSE and doesn't proxy it into a second runtime. [json-render core](https://github.com/vercel-labs/json-render/tree/main/packages/core) provides a larger catalog and patch runtime; this change uses a deliberately closed native schema on top of existing Zod/React and keeps source checks in DBFox, rather than accepting external catalog URLs, expression evaluators, arbitrary path patches or action calls. This is not a wire-compatible implementation of those projects.

The renderer asks the existing Representation API for one 20-row page after the user opens data. Tables and frequency metrics declare partial coverage where needed and do not claim to aggregate the entire dataset. Changing context scope/version or closing the surface drops renderer state and aborts in-flight access. No generated HTML, links, SQL, scripts, remote destinations, or inferred claims are executed by this renderer. Authored titles and notes are ordinary untrusted text, not Evidence. It does not save filter selections separately, support multi-source forms, or enable this tool by default in the experimental Pi path.

## Verify

- `cd desktop && npm test -- --maxWorkers=1 src/features/conversation/workspace/__tests__/InlineSnapshotView.test.tsx`: real React app components in the test DOM, with authorized Representation responses simulated; previews, accepted answer, local linkage and Workbench reopen.
- `python -m pytest -q verification/tests/system/test_cross_source_release_review.py verification/tests/system/test_dbfox_visualization_dlc_package.py -k "generated_analysis or visualization"`: scripted provider via the runtime, installed DLC registration and durable Artifact ancestry. No claim about real-model generation quality.
