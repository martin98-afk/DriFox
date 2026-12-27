function solve(x) {
 const bits=arr=>arr.reduce((m,i)=>m|1<<i,0);
 const start=bits(x.initial),end=bits(x.target);
 const states=new Map();
 function valid(s) {
  if(states.has(s))return states.get(s);
  const a=x.modules.filter((m,i)=>s&(1<<i));
  let good=x.keep.every(([cap,k])=>a.filter(m=>m.gives.includes(cap)).length>=k)&&
   !x.mutex.some(([i,j])=>s&(1<<i)&&s&(1<<j))&&
   a.every(m=>m.needs.every(opts=>a.some(q=>q!==m&&q.gives.some(t=>opts.includes(t)))));
  let ret=good?a.reduce((r,m)=>r+m.mb,0):-1;
  states.set(s,ret);return ret;
 }
 if(valid(start)<0||valid(end)<0)return null;
 const transitions=x.actions.map(v=>[bits(v.guard)|bits(v.drop),bits(v.drop),bits(v.add),v.id,v.ms,v.extra-v.reuse+v.add.reduce((t,i)=>t+x.modules[i].mb,0)]);
 function reachable(s) {
  const edges=[];
  for(const [req,neg,pos,id,ms,inc] of transitions){
   if((s&req)!==req||(s&pos))continue;
   const dest=(s^neg)|pos,w=valid(dest);
   if(w>=0)edges.push([dest,id,ms,Math.max(w,valid(s),valid(s)+inc)]);
  }
  return edges;
 }
 function less(a,b) {if(!b)return true;for(let i=0;i<a.length;i++){if(a[i]!=b[i])return a[i]<b[i]}return false}

 // 每个激活集合保存互不支配的前缀。某个前缀同时更省内存、次要指标也更好才可剪枝。
 const todo=[], fronts=new Map(),edges=new Map();
 function push(node,peak,cost) {
  const prior=fronts.get(node)||[];
  if(prior.some(r=>r.peak<=peak&&!less(cost,r.cost)))return;
  const entry={node,peak,cost};
  fronts.set(node,prior.filter(r=>r.peak<peak||less(r.cost,cost)).concat([entry]));
  todo.push(entry);
 }
 push(start,valid(start),[0,0]);
 for(let i=0;i<todo.length;i++){
    const entry=todo[i],{node,peak,cost}=entry;
    if(node===end||!fronts.get(node).includes(entry))continue;
    if(!edges.has(node))edges.set(node,reachable(node));
    for(const [target,id,ms,step] of edges.get(node)){
      push(target,Math.max(peak,step),[cost[0]+ms,cost[1]+1,...cost.slice(2),id]);
    }
 }
 let best=null;
 for(const {peak,cost} of fronts.get(end)||[]){
    const cand=[peak,...cost];
    if(less(cand,best))best=cand;
 }
 return best?[best[0],best[1],best.slice(3)]:null;
}
