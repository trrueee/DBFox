import { useEffect, useRef, useState } from "react";
import {
  ReactFlow,
  Panel,
  useReactFlow,
  Handle,
  Position,
  Background,
  Controls,
  type NodeProps,
  type Node,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { DatabaseIcon, FileCodeIcon, GitBranchIcon } from "@/components/icons";
import { EditorState, Compartment } from "@codemirror/state";
import { EditorView, keymap, lineNumbers } from "@codemirror/view";
import { defaultKeymap, history, historyKeymap, indentWithTab } from "@codemirror/commands";
import { defaultHighlightStyle, syntaxHighlighting } from "@codemirror/language";
import { sql } from "@codemirror/lang-sql";
import { kinds, labels, type Step, type Result } from "./flow";

export function Editor({
  code,
  python,
  onChange,
}: {
  code: string;
  python: boolean;
  onChange: (text: string) => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  const latest = useRef(onChange);
  const editor = useRef<EditorView | null>(null);
  const initial = useRef(code);
  useEffect(() => {
    latest.current = onChange;
  });
  useEffect(() => {
    const language = new Compartment();
    const view = new EditorView({
      parent: host.current!,
      state: EditorState.create({
        doc: initial.current,
        extensions: [
          history(),
          lineNumbers(),
          EditorView.lineWrapping,
          syntaxHighlighting(defaultHighlightStyle),
          EditorView.contentAttributes.of({ "aria-label": python ? "Python 程序" : "只读 SQL" }),
          keymap.of([indentWithTab, ...defaultKeymap, ...historyKeymap]),
          language.of(python ? [] : sql()),
          EditorView.updateListener.of((update) => {
            if (update.docChanged) latest.current(update.state.doc.toString());
          }),
        ],
      }),
    });
    editor.current = view;
    if (python)
      void import("@codemirror/language-data").then(async ({ languages }) => {
        const support = await languages.find((item) => item.name === "Python")?.load();
        if (support && editor.current === view) view.dispatch({ effects: language.reconfigure(support) });
      });
    return () => {
      editor.current = null;
      view.destroy();
    };
  }, [python]);
  useEffect(() => {
    const view = editor.current;
    if (view && code !== view.state.doc.toString())
      view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: code } });
  }, [code]);
  return <div className="prep-code" ref={host} />;
}

type CardNode = Node<{ running: boolean; step: Step; result?: Result; active: boolean }, "step">;
function Card({ data: { step, result, active, running } }: NodeProps<CardNode>) {
  const source = step.kind === "source" || step.kind === "dataset";
  const Icon = source ? DatabaseIcon : step.kind === "profile" ? GitBranchIcon : FileCodeIcon;
  return (
    <div className="prep-card" data-active={active} data-state={running ? "running" : result?.status}>
      {!source && <Handle type="target" position={Position.Left} />}
      <header title={step.id}>
        <Icon size={16} />
        <strong>{step.id}</strong>
      </header>
      <div>
        {kinds[step.kind]}
        <span>
          {running
            ? "运行中"
            : result
              ? labels[result.status] + (result.rows != null ? " · " + result.rows + " 行" : "")
              : "未运行"}
        </span>
      </div>
      {step.grain && <small title={step.grain}>{step.grain}</small>}
      <Handle type="source" position={Position.Right} />
    </div>
  );
}
const nodeTypes = { step: Card };

function Focus({ active, steps }: { active: string; steps: Step[] }) {
  const { fitView } = useReactFlow<CardNode>();
  const current = steps.find((step) => step.id === active);
  if (!current) return null;
  function focus(neighbors: boolean) {
    const nodes = steps.filter(
      (n) => n.id === active || (neighbors && (n.inputs.includes(active) || current?.inputs.includes(n.id))),
    );
    void fitView({
      nodes: nodes.map(({ id }) => ({ id })),
      maxZoom: 1.15,
      padding: 0.23,
      duration: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 180,
    });
  }
  return (
    <Panel position="bottom-right" className="prep-row">
      <button onClick={() => focus(false)}>聚焦节点</button>
      <button onClick={() => focus(true)}>上下游</button>
    </Panel>
  );
}
export function Canvas({
  nodes,
  active,
  results,
  select,
  patch,
  connect,
  busy,
  running,
}: {
  running?: string;
  nodes: Step[];
  active: string;
  results: Result[];
  select: (id: string) => void;
  patch: (id: string, p: Partial<Step>) => void;
  connect: (source: string, target: string) => void;
  busy: boolean;
}) {
  const [positions, setPositions] = useState<Record<string, { x: number; y: number }>>({});
  return (
    <ReactFlow<CardNode>
      nodeTypes={nodeTypes}
      fitView
      minZoom={0.2}
      maxZoom={1.6}
      deleteKeyCode={null}
      nodes={nodes.map((step) => ({
        id: step.id,
        type: "step",
        position: positions[step.id] ?? { x: step.x, y: step.y },
        data: {
          step,
          running: step.id === running,
          result: results.find((r) => r.id === step.id),
          active: step.id === active,
        },
      }))}
      edges={nodes.flatMap((n) =>
        n.inputs.map((source) => ({
          id: source + "-" + n.id,
          source,
          target: n.id,
          style: {
            stroke: active === source || active === n.id ? "var(--color-primary)" : "var(--color-text-secondary)",
            strokeWidth: 1.6,
          },
        })),
      )}
      onNodesChange={(changes) => {
        for (const change of changes)
          if (change.type === "position" && change.position) {
            if (change.dragging) setPositions({ [change.id]: change.position });
            else {
              setPositions({});
              patch(change.id, change.position);
            }
          }
      }}
      fitViewOptions={{ maxZoom: 1.15, padding: 0.18 }}
      nodesDraggable={!busy}
      nodesConnectable={!busy}
      onConnect={(c) => connect(c.source, c.target)}
      onNodeClick={(_, n) => select(n.id)}
    >
      <Focus active={active} steps={nodes} />
      <Background gap={18} size={1} color="var(--line-subtle)" />
      <Controls orientation="horizontal" showInteractive={false} />
    </ReactFlow>
  );
}
