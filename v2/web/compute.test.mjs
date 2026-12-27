import assert from "node:assert/strict";
import test from "node:test";
import { surfaceSchema, validateBindings } from "../src/surfaces/index.ts";
import { choices, evaluate, format, pivot, reduceCells } from "./compute.ts";

const sales = "result_"+"a".repeat(32);
const visits = "result_"+"b".repeat(32);
const sources = [
  {id:sales,offset:0,total:4,
    columns:[{name:"region",type:"VARCHAR"},{name:"net",type:"DECIMAL(25,2)"},{name:"sku",type:"VARCHAR"}],
    rows:[["North","9007199254740993.01","B"],["East","-1.02","B"],["North","0.01","B"],["South",null,"C"]]},
  {id:visits,offset:0,total:3,
    columns:[{name:"region",type:"VARCHAR"},{name:"visits",type:"INTEGER"}],
    rows:[["North",12],["West",15],["South",500]]},
];
const app = surfaceSchema.parse({
  title:"分区比较",
  blocks:[
    {type:"filter",id:"region",source:sales,title:"地区",field:"region",selected:[3]},
    {type:"metric",id:"n",source:sales,title:"净额",field:"net",aggregate:"sum"},
    {type:"parameter",id:"rate",title:"比例",min:0,max:1,step:0.01,value:0.5},
    {type:"formula",id:"fee",title:"费用",left:"n",op:"multiply",right:"rate"},
    {type:"formula",id:"ratio",title:"反算",left:"fee",op:"divide",right:"rate"},
    {type:"metric",id:"count",source:visits,title:"访问",field:"visits",aggregate:"sum",where:["region"]},
    {type:"pivot",id:"pivot",source:sales,title:"汇总",rows:"region",columns:"sku",field:"net",aggregate:"sum",rowLink:"region"}
  ]
});
validateBindings(app,sources);

test("representative row filters across sources; the linked pivot keeps all alternatives",()=>{
  const {values,views} = evaluate(app,sources,{},{});
  assert.equal(format(values.get("fee"),3),"4,503,599,627,370,496.510");
  assert.equal(format(values.get("ratio"),2),"9,007,199,254,740,993.02");
  assert.equal(values.get("count").toNumber(),12);
  const data = pivot(views.get("pivot"),app.blocks.at(-1));
  assert.deepEqual(data.columns,["B","C"]);
  assert.deepEqual(data.rows.map(([k])=>k),["North","East","South"]);
  assert.equal(format(reduceCells(data.rows[0][1].get("B"),"sum"),2),"9,007,199,254,740,993.02");
  const changed = evaluate(app,sources,{region:[2]},{rate:0});
  assert.equal(changed.values.get("ratio"),null);
  assert.equal(changed.values.get("count"),null);
  assert.equal(format(changed.values.get("fee")),"0");
  const clear = evaluate(app,sources,{region:[]},{});
  assert.equal(clear.values.get("count").toNumber(),527);
});

test("range controls sort actual numbers, omit NULL and take inclusive endpoints",()=>{
  const filter = {type:"filter",id:"net",field:"net",title:"范围",mode:"range",source:sales};
  const spec = surfaceSchema.parse({title:"范围",blocks:[filter,app.blocks[1]]});
  assert.deepEqual(choices(filter,sources[0]).map(([,i])=>i),[2,3,1]);
  const {views} = evaluate(spec,sources,{net:[3,2]},{});
  assert.equal(views.get("n").total,2);
  assert.equal(format(reduceCells(["1.01",null,"2.00"],"median")),"1.505");
  assert.equal(format(reduceCells([null],"sum")),"—");
  assert.equal(format(reduceCells([null,0,"A","A"],"distinct")),"2");
});
