import CodeMirror from "@uiw/react-codemirror";
import { sql, PostgreSQL } from "@codemirror/lang-sql";
import { python } from "@codemirror/lang-python";
import { json } from "@codemirror/lang-json";
import { useMemo } from "react";
import type { Source } from "./api";

type Props = {
  mode:"sql"|"python"|"json", value:string, onChange:(value:string)=>void,
  sources?:Source[], run:()=>void,
};

export default function Editor({mode,value,onChange,sources,run}:Props) {
  const extensions = useMemo(() => {
    if (mode === "json") return [json()];
    if (mode === "python") return [python()];
    const schema = Object.fromEntries((sources ?? []).map(s => [
      s.source_id,Object.fromEntries(s.tables.map(t => [t.table,t.columns.map(c=>c.name)]))
    ]));
    return [sql({dialect:PostgreSQL,schema,upperCaseKeywords:true})];
  },[mode,sources]);
  return <div className="editor" onKeyDown={e => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); run(); }
  }}>
    <CodeMirror key={mode} height="100%" value={value} onChange={onChange} extensions={extensions}
      basicSetup={{foldGutter:false,highlightActiveLine:true}} aria-label={mode+" 编辑器"}/>
  </div>;
}
