import { lazy, Suspense, useMemo, useState } from "react";
import { ChevronLeft, ChevronRight, CodeXml, Download, MessageCirclePlus, RotateCcw, Save } from "lucide-react";
import { surfaceSchema, validateBindings, type Block, type FilterBlock, type SurfaceSpec } from "../src/surfaces";
import type { DataPage, Cell } from "../src/types";
import { api, downloadJson, shortId, type Application, type AppInfo, type Ask, type Report } from "./api";
import { choices, evaluate, format, indexOf, pivot, reduceCells, type Picks } from "./compute";
import { display } from "./ui";
import Editor from "./Editor";

const Chart = lazy(() => import("./Chart"));
const Graphic = lazy(() => import("./Graphic"));

function Filter({block,page,selected,change}:{
  block:FilterBlock,page:DataPage,selected:number[],change:(rows:number[])=>void,
}) {
  const options = useMemo(()=>choices(block,page),[block,page]);
  const values = selected.map(n => page.rows[n-1][indexOf(page,block.field)]);
  const active = values.map(v => String(options.find(([value])=>v===value)?.[1] ?? ""));
  const items = options.map(([value,n]) => <option key={n} value={n}>{value===null?"(空值)":String(value)}</option>);
  if (block.mode === "range") return <div className="row">
    {["起点","终点"].map((title,i)=><select key={i} aria-label={block.title+title} value={active[i] ?? ""}
      onChange={e => {
        const pair = [Number(active[0]) || options[0][1], Number(active[1]) || options.at(-1)![1]];
        pair[i] = Number(e.target.value);
        change(pair[i] ? pair : []);
      }}><option value="">{title}</option>{items}</select>)}
  </div>;
  return <select aria-label={block.title} multiple={block.mode==="multi"} className="full"
    value={block.mode==="multi" ? active : active[0] ?? ""}
    onChange={e => change(Array.from(e.target.selectedOptions,o=>Number(o.value)).filter(Boolean))}>
    <option value="">全部</option>{items}
  </select>;
}

function Matrix({page,block,choose}:{
  page:DataPage,block:Extract<Block,{type:"pivot"|"table"}>,choose:(id:string,value:Cell)=>void,
}) {
  const [y,setY] = useState(0), [x,setX] = useState(0);
  const matrix = useMemo(()=>block.type === "pivot" ? pivot(page,block) : null,[page,block]);
  const offset = (n:number,p:number,size:number) => Math.max(0,Math.min(p,(Math.ceil(n/size)-1)*size));
  const total = matrix?.rows.length ?? page.total;
  const start = offset(total,y,12);
  const left = offset(matrix?.columns.length ?? 0,x,16);
  const cols = matrix?.columns.slice(left,left+16);
  const category = (cell:Cell,key?:string) => key ?
    <button className="link" onClick={()=>choose(key,cell)}>{display(cell)}</button> : display(cell);
  return <>
    <div className="scroll">
      {block.type==="pivot" && matrix && cols ? <table>
        <thead><tr><th>{block.rows} / {block.columns}</th>{cols.map((c,i)=>
          <th key={i}>{category(c,block.columnLink)}</th>)}</tr></thead>
        <tbody>{matrix.rows.slice(start,start+12).map(([r,cells],i)=><tr key={i}>
          <th>{category(r,block.rowLink)}</th>
          {cols.map((c,j)=><td key={j}>{cells.has(c) ? format(reduceCells(cells.get(c)!,block.aggregate),block.digits)+(block.unit??"") : "—"}</td>)}
        </tr>)}</tbody>
      </table> : block.type === "table" && <table>
        <thead><tr>{block.fields.map(f=><th key={f}>{f}</th>)}</tr></thead>
        <tbody>{page.rows.slice(start,start+12).map((r,i)=><tr key={i}>
          {block.fields.map(f=><td key={f}>{display(r[indexOf(page,f)])}</td>)}
        </tr>)}</tbody>
      </table>}
    </div>
    <div className="row muted">
      {total ? (start+1)+"–"+Math.min(total,start+12)+" / " : ""}{total} 行
      {total>12 && <>
        <button className="icon" aria-label="上一页" disabled={!start} onClick={()=>setY(start-12)}><ChevronLeft/></button>
        <button className="icon" aria-label="下一页" disabled={start+12>=total} onClick={()=>setY(start+12)}><ChevronRight/></button>
      </>}
      {matrix && matrix.columns.length>16 && <>
        <button disabled={!left} onClick={()=>setX(left-16)}>前 16 列</button>
        <button disabled={left+16>=matrix.columns.length} onClick={()=>setX(left+16)}>后 16 列</button>
      </>}
    </div>
  </>;
}

type Props = {app:Application,ask:Ask,report:Report,openResult:(id:string)=>void,saved:(info:AppInfo)=>void,inline?:boolean};
export default function Surface({app,ask,report,openResult,saved,inline}:Props) {
  const {spec,pages,app_id,version} = app;
  const [picks,setPicks] = useState<Picks>({});
  const [params,setParams] = useState<Record<string,number>>({});
  const [source,setSource] = useState<string|null>(null);
  const [busy,setBusy] = useState(false);
  const {values,views,filters} = useMemo(()=>evaluate(spec,pages,picks,params),[spec,pages,picks,params]);
  const edited:SurfaceSpec = {...spec,blocks:spec.blocks.map(b => {
    if (b.type==="filter") return {...b,selected:picks[b.id] ?? b.selected};
    if (b.type==="parameter") return {...b,value:params[b.id] ?? b.value};
    return b;
  })};
  function change(id:string,next:number[]) {
    if (next.length>24) return report("每个筛选条件最多选择 24 项");
    setPicks({...picks,[id]:next});
  }
  function choose(id:string,value:Cell) {
    const f = filters.find(f=>f.id===id)!;
    const page = views.get(id)!;
    const row = page.rows.findIndex(r=>r[indexOf(page,f.field)]===value)+1;
    if (!row) return report("当前分类不在目标筛选字段中");
    const before = picks[id] ?? f.selected ?? [];
    const selected = before.filter(n=>page.rows[n-1][indexOf(page,f.field)]!==value);
    change(id, selected.length < before.length ? selected : f.mode==="multi" ? [...before,row] : [row]);
  }
  async function save() {
    if (busy) return;
    setBusy(true);
    try {
      const next = surfaceSchema.parse(source===null?edited:JSON.parse(source));
      saved(await api<AppInfo>("publish_app",{spec:next,app_id,base_version:version}));
    } catch(e) { report(e); }
    finally { setBusy(false); }
  }
  function follow() {
    const controls = edited.blocks.filter(b=>b.type==="filter" || b.type==="parameter");
    ask("请继续分析「"+spec.title+"」 "+app_id+" v"+version+"。当前交互条件（筛选为原始结果中从 1 开始的代表行号）"+JSON.stringify(controls)+"\n");
  }
  return <section className={"surface"+(inline?" inline":"")}>
    <div className="row wrap surface-actions">
      <h2>{spec.title} <small>v{version}</small></h2>
      <span className="push"/>
      {source===null && <>
        <button className="icon" title="还原保存时的选择" onClick={()=>{setParams({});setPicks({});}}><RotateCcw/></button>
        <button className="icon" title="导出应用定义" onClick={()=>downloadJson(app_id+"-v"+version,edited)}><Download/></button>
        <button onClick={follow}><MessageCirclePlus/>追问</button>
      </>}
      {!inline && <>
        <button onClick={()=>setSource(source===null?JSON.stringify(edited,null,2):null)}>
          <CodeXml/>{source===null?"编辑定义":"放弃编辑"}
        </button>
        <button className="primary" disabled={busy} onClick={save}><Save/>保存新版本</button>
      </>}
    </div>
    {source!==null ? <Editor mode="json" value={source} onChange={setSource} run={save}/> : <>
      {spec.subtitle && <p>{spec.subtitle}</p>}
      <div className="row wrap muted">数据来源
        {pages.map(p=><button className="link" key={p.id} onClick={()=>openResult(p.id)}>{shortId(p.id)} · {p.total} 行</button>)}
      </div>
      <div className="blocks" style={{gridTemplateColumns:"repeat("+(spec.columns??2)+",minmax(0,1fr))"}}>
        {spec.blocks.map(b=>{
          const page = views.get(b.id)!;
          return <article key={b.id} className={"block "+b.type} style={{gridColumn:"span "+(b.span??1)}}>
            {b.type==="text" ? b.text : <h3>{b.title}</h3>}
            {b.type==="filter" && <Filter block={b} page={page} selected={picks[b.id]??b.selected??[]} change={rows=>change(b.id,rows)}/>}
            {b.type==="parameter" && <label className="row">
              <input type="range" min={b.min} max={b.max} step={b.step} value={params[b.id]??b.value}
                aria-label={b.title} onChange={e=>setParams({...params,[b.id]:Number(e.target.value)})}/>
              {params[b.id]??b.value}{b.unit}
            </label>}
            {(b.type==="metric" || b.type==="formula") && <strong>{format(values.get(b.id)!,b.digits)}<small>{b.unit}</small></strong>}
            {b.type==="chart" && <Suspense fallback="正在绘制…"><Chart page={page} block={b}
              field={filters.find(f=>f.id===b.link)?.field} select={v=>b.link && choose(b.link,v)}/></Suspense>}
            {b.type==="vega" && <Suspense fallback="正在绘制…"><Graphic page={page} block={b}/></Suspense>}
            {(b.type==="pivot" || b.type==="table") && <Matrix page={page} block={b} choose={choose}/>}
          </article>;
        })}
      </div>
    </>}
  </section>;
}

export async function loadApp(app_id:string,version:number) {
  const app = await api<Application>("open_app",{app_id,version});
  validateBindings(app.spec,app.pages);
  if (app.pages.some(p=>p.offset!==0 || p.total!==p.rows.length)) throw new Error("应用数据不完整，计算已暂停");
  return app;
}
