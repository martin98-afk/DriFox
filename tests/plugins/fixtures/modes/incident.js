function solve(input) {
  const {clocks,links,witnesses,tickets,packets}=input;
  const hosts=[...new Set(clocks.map(row=>row[0]))];
  const options=hosts.map(b=>{
    const limit=clocks.filter(row=>row[0]===b);
    const [_,time,a,z]=limit[0];
    return Array.from({length:z-a+1},(_,i)=>a+i-time)
       .filter(d=>limit.every(([,t,l,h])=>t+d>=l&&t+d<=h));
  });
  const result={};
  for(const [name] of tickets)result[name]=[new Set(),[0,0,0],new Set(),[0,0,0]];
  function check(ds){
    if(ds.length<hosts.length) {for(const d of options[ds.length]) check([...ds,d]);return}
    const clock=Object.fromEntries(packets.map(([id,b,t])=>[id,t+ds[hosts.indexOf(b)]]));
    if(links.some(([a,b])=>clock[a]>clock[b]))return;
    const legal=([i,boot,t,run,num,rev])=>tickets.find(([name,r,n,ver,lo,hi])=>r===run&&n===num&&ver===rev&&lo<=clock[i]&&clock[i]<hi);
    const earlier=([i],[j])=>clock[i]<clock[j]||(clock[i]===clock[j]&&i<j);
    const old=packets.filter(p=>legal(p)&&!packets.some(q=>q[1]===p[1]&&q[4]===p[4]&&earlier(q,p)));
    if(witnesses.some(([id,yes])=>old.some(r=>r[0]===id)!==Boolean(yes)))return;
    const fixed=packets.filter(p=>legal(p)&&!packets.some(q=>q[3]===p[3]&&q[4]===p[4]&&legal(q)&&earlier(q,p)));
    for(const [name,run,id] of tickets){
       for(const [events,j] of [[old,0],[fixed,2]]){
          const ids=events.filter(row=>row[3]===run&&row[4]===id).map(row=>row[0]);
          for(const i of ids)result[name][j].add(i);
          result[name][j+1][Math.min(2,ids.length)]++;
       }
    }
  }
  check([]);
  for(const fields of Object.values(result))for(const j of [0,2])fields[j]=Array.from(fields[j]).sort((a,b)=>a-b);
  return result;
}
