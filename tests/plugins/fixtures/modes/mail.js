function solve(x) {
 const all=[];
 for(const r of new Set(x.events.map(a=>a[2]))) {
   const q=new Map();let leader=null;
   const events=x.events.filter(a=>a[2]===r&&a[0]<=x.now).sort((a,b)=>a[0]-b[0]||a[1]-b[1]);
   const release=(e,t)=>{
      const dead=e[4]>=x.max;
      e[2]=dead?"dead":"ready";e[3]=dead?"":leader;e[5]=dead?0:t+x.backoff*e[4];e[6]="";
   };
   const end=(e,status)=>{e[2]=status;if(status!=="done")e[3]="";e[5]=0;e[6]=""};
   const live=e=>["held","posted"].includes(e[2]);
   const expire=t=>{for(const e of q.values())if(live(e)&&e[5]<=t)release(e,e[5])};
   const seen=new Set();
   for(const [t,i,_,op,m,a,b] of events){
     if(seen.has(i)) continue;
     seen.add(i); expire(t);
     if(op==="end"){for(const e of q.values())if(live(e)||e[2]==="ready")end(e,"cancel");break}
     if(op==="lead"){
       if(m!==leader){leader=m; for(const e of q.values())if(e[2]==="ready")e[3]=m;else if(e[2]==="held")release(e,t)}
       continue;
     }
     if(!leader)continue;
     const e=q.get(m);
     if(!e){if(op==="new")q.set(m,[r,m,"ready",leader,0,t,""]);continue}
     if(op==="take"&&e[2]==="ready"&&t>=e[5]&&a===leader){e[2]="held";e[4]++;e[5]=t+x.lease;e[6]=b;continue}
     if(op==="drop"&&["ready","held"].includes(e[2])){end(e,"cancel");continue}
     if(!live(e)||a!==e[6])continue;
     if(op==="fail")release(e,t);
     if(op==="put"&&e[2]==="held"){e[2]="posted";e[5]=t+x.ack}
     if(op==="ack"&&e[2]==="posted")end(e,"done");
   }
   expire(x.now);all.push(...q.values());
 }
 const cmp=(a,b)=>a<b?-1:a>b?1:0;
 return all.sort((a,b)=>cmp(a[0],b[0])||cmp(a[1],b[1]));
}
