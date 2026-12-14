import { readFile } from "node:fs/promises";
import { View, Warn, compile, parse, expressionInterpreter } from "../../dlcs/dbfox.visualization/frontend/vendor/vega-runtime.js";
const source = JSON.parse(await readFile(process.env.DBFOX_SYNTHETIC_REPORT_TRACE, "utf8")).second;
const { fields } = source.read.payload;
const rows = fields[0].values.map((_,i)=>Object.fromEntries(fields.map(f=>[f.name,f.values[i]])));
for(const chart of source.catalog.filter(b=>b.kind==="chart")){
  const y=chart.spec.encoding.y.field;
  const data=rows.filter(r=>r.dept==="东").map(row=>({...row, [y]: row[y]==null?null:Number(row[y])}));
  const runtime=parse(compile(chart.spec).spec,null,{ast:true});
  const view=new View(runtime,{renderer:"none",expr:expressionInterpreter,logLevel:Warn});
  view.data("dbfox_source",data);
  const img=await view.toSVG();
  const count=img.match(/role="graphics-symbol"/g)?.length||0;
  if(!img.startsWith("<svg") || count<1 || !img.includes("cents") || img.includes("NaN")) throw new Error(chart.id+" bad drawing");
  console.log(chart.id+" "+img.length+" SVG chars, "+count+" graphics symbols, "+data.length+" rows, present");
  view.finalize();
}
