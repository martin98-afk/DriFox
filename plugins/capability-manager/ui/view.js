/* 复用设置页的 el、makeSwitch、makeRow 以及同一条本地消息通道。 */
registerPage('capabilities', function (row) {
    const tabs = {overview:'总览',tools:'工具',skills:'技能',mcp:'MCP',hooks:'钩子',lsp:'LSP',agents:'智能体'};
    const hints = {tools:'按插件查看工具、参数和使用说明',skills:'浏览技能主文档与参考文件',mcp:'管理服务器、连接与授权',hooks:'查看触发事件与执行内容',lsp:'查看语言服务、安装与诊断',agents:'查看智能体职责和指令'};
    const root = el('div','caps'), top = el('header','ca-top'), nav = el('nav','ca-nav'), main = el('div','ca-main');
    let tab = row.tab, data, request = 0, docRequest = 0, filter = '全部', selected = '', docPath = '', raw = false;
    const button = (label, action, cls='ca-btn') => {
        const b = el('button',cls,label); b.type='button'; b.onclick=action; return b;
    };
    const q = el('input','ca-query'); q.type='search'; q.setAttribute('aria-label','搜索能力');
    const title = el('strong','','能力管理');
    const search=el('div','ca-search'), hint=el('span','ca-hint');
    hint.setAttribute('aria-hidden','true');search.append(q,hint);
    top.append(title,search,button('刷新',()=>load(tab,true)));
    let narrow=innerWidth<=610, opened=false, share=45;
    window.addEventListener('resize',()=>{
        if(narrow===(innerWidth<=610))return;
        narrow=!narrow;opened=false;root.classList.remove('reading');
        if(data?.groups)draw();
    });
    function splitter(split){
        const grip=el('div','ca-grip');grip.tabIndex=0;
        grip.setAttribute('role','separator');
        grip.setAttribute('aria-label','调整列表与详情高度');
        grip.setAttribute('aria-orientation','horizontal');
        grip.setAttribute('aria-valuemin','25');grip.setAttribute('aria-valuemax','75');
        function adjust(v){
            share=Math.max(25,Math.min(75,Math.round(v)));
            split.style.setProperty('--share',share+'%');grip.setAttribute('aria-valuenow',share);
        }
        adjust(share);
        grip.onkeydown=e=>{
            const v={ArrowUp:share-5,ArrowDown:share+5,Home:25,End:75};
            if(e.key in v){e.preventDefault();adjust(v[e.key])}
        };
        const kind=window.PointerEvent?'pointer':'mouse';
        grip.addEventListener(kind+'down',e=>{
            if(e.button!==0)return;
            e.preventDefault();grip.focus();
            const start=e.clientY,initial=share,height=split.clientHeight;
            const move=ev=>adjust(initial+100*(ev.clientY-start)/height);
            const end=()=>{
                window.removeEventListener(kind+'move',move);
                for(const evt of [kind+'up','pointercancel','blur'])window.removeEventListener(evt,end);
                split.classList.remove('dragging');
            };
            split.classList.add('dragging');window.addEventListener(kind+'move',move);
            for(const evt of [kind+'up','pointercancel','blur'])window.addEventListener(evt,end);
        });
        return grip;
    }
    root.append(top,nav,main);
    function read(result){try{return JSON.parse(result)}catch(e){return {error:'读取失败，请刷新'}}}
    function load(name, keep=false, keyword='') {
        const id=++request; ++docRequest;
        if (!keep) {q.value=keyword; filter='全部'; selected=''; docPath=''; raw=false; main.scrollTop=0; root.classList.remove('reading');}
        if(!keep)opened=false;
        tab=name;hint.textContent=tab==='overview'?'搜索全部能力  /':'搜索'+tabs[tab]+'  /';
        hint.hidden=!!q.value;
        nav.textContent='';
        for(const [key,label] of Object.entries(tabs)){
            const b=button(label,()=>load(key),'ca-tab'); b.setAttribute('aria-pressed',String(key===name)); nav.append(b);
        }
        if(!keep){data=null; main.textContent='正在读取…';}
        bridge.detail('page',name,result=>{
            if(id!==request)return;
            data=read(result); state.values=data.values||{}; draw();
        });
    }
    window.refreshCapabilities=()=>load(tab,true);
    window.openCapability=name=>{if(Object.hasOwn(tabs,name))load(name)};
    function toggle(item, disabled, after){
        const box=makeSwitch(item,!!item.checked,''); box.removeAttribute('aria-labelledby');
        box.setAttribute('aria-label',item.label);box.disabled=!!disabled;
        box.addEventListener('click',()=>{item.checked=state.values[item.key]; if(after)after()});
        return box;
    }
    const originalSet=window.__setValue;
    window.__setValue=(key,value)=>{
        originalSet(key,value);
        for(const group of data?.groups||[]){
            for(const it of [group,...group.items])if(it.key===key)it.checked=value;
        }
    };
    function match(item,keyword){return [item.label,item.id,item.detail,item.source,item.search].join(' ').toLowerCase().includes(keyword)}
    function overview(keyword){
        const wall=el('div','ca-wall'); main.append(wall);
        for(const [name,hint] of Object.entries(hints)){
            const page=data[name]||{}, items=page.items||[], count=items.filter(i=>i.active).length;
            const found=items.filter(it=>match(it,keyword));
            if(keyword&&!found.length&&!tabs[name].toLowerCase().includes(keyword))continue;
            const tile=button('',()=>load(name,false,keyword&&found.length?keyword:''),'ca-tile');
            const line=el('div','ca-line');line.append(el('strong','',tabs[name]),el('span','ca-number',page.error||`${count} / ${items.length} ${name==='lsp'?'运行中':'启用'}`));
            const track=el('div','ca-track'),bar=el('div');bar.style.width=(items.length?count/items.length*100:0)+'%';track.append(bar);
            tile.append(line,track,el('div','ca-note',keyword&&found.length?found.slice(0,4).map(i=>i.label).join(' · '):hint));
            if(page.unknown)tile.append(el('small','ca-note',`${page.unknown} 组暂无明细，未计入数量`));
            wall.append(tile);
        }
        if(!wall.childElementCount)wall.append(el('p','ca-note','没有匹配的能力'));
        if(!keyword){
            const actions=el('div','ca-line ca-short');
            actions.append(button('查看已停用的工具 →',()=>{load('tools'); filter='已停用'}),button('阅读技能文档 →',()=>load('skills')));
            main.append(actions);
        }
    }
    function docs(host,item){
        const id=++docRequest;
        const name=item.label;
        host.textContent='读取文档…';
        bridge.detail('skills',name,result=>{
            if(id!==docRequest)return;
            const info=read(result);host.textContent='';
            if(info.error){host.textContent=info.error;return}
            const files=el('div','ca-files'), body=el('article','ca-doc'), tools=el('div','ca-line ca-doctools');
            const label=el('strong','ca-grow'),source=button(raw?'预览':'源码',()=>{raw=!raw;paint()}),focus=button('专注阅读',()=>{
                const full=root.classList.toggle('reading');focus.textContent=full?'退出专注':'专注阅读';
            });
            if(root.classList.contains('reading'))focus.textContent='退出专注';
            tools.append(label,source,focus);host.append(tools,files,body);
            let content=info,seq=0;
            function paint(){
                source.textContent=raw?'预览':'源码';source.disabled=!content.html;
                body.textContent='';
                if(content.error||content.truncated||content.binary)body.textContent=content.error||(content.truncated?'文件超过 256 KB，无法预览':'二进制文件不支持预览');
                else if(content.image){const img=el('img');img.src=content.image;img.alt=docPath;body.append(img)}
                else if(content.html&&!raw)body.innerHTML=content.html;
                else body.append(el('pre','',content.text||''));
                body.scrollTop=0;
            }
            function open(path){
                const n=++seq;docPath=path;label.textContent=path;
                for(const b of files.children)b.classList.toggle('selected',b.title===path);
                if(path===info.skill_md){content=info;paint();return}
                body.textContent='正在读取…';
                bridge.detailFile('skills',name,path,r=>{if(id===docRequest&&seq===n){content=read(r);paint()}});
            }
            const paths=[info.skill_md,...(info.files||[]).map(f=>f.path).filter(p=>p!==info.skill_md)];
            for(const path of paths){const b=button(path,()=>open(path));b.title=path;files.append(b)}
            body.addEventListener('click',e=>{
                const a=e.target.closest('a');if(!a)return;e.preventDefault();const link=a.getAttribute('href')||'';
                if(/^(https?:\/\/|mailto:)/i.test(link)){bridge.invoke('skill:open:'+link);return}
                if(link.startsWith('#')){const target=Array.from(body.querySelectorAll('[id]')).find(t=>t.id===link.slice(1));if(target)target.scrollIntoView();return}
                try{const path=decodeURIComponent(new URL(link,'https://local/'+docPath).pathname.slice(1));if(paths.includes(path))open(path)}catch(err){return}
            });
            open(paths.includes(docPath)?docPath:info.skill_md);
        });
    }
    function listing(keyword){
        const controls=el('div','ca-line ca-filter');
        for(const label of ['全部','已启用','已停用']){
            const b=button(label,()=>{filter=label;draw()});if(label===filter)b.classList.add('selected');controls.append(b);
        }
        if(tab==='skills'){const badge=el('span','ca-note',data.summary);badge.dataset.badge='skills_summary';controls.append(badge)}
        const split=el('div','ca-split'),list=el('div','ca-list'),detail=el('div','ca-detail');
        if(narrow)controls.append(el('span','ca-note','双击收放详情'));
        split.append(list,splitter(split),detail);main.append(controls,split);
        let first,chosen;
        for(const g of data.groups||[]){
            const off=g.available===false||g.checked===false;
            const items=g.items.filter(it=>(match(it,keyword)||match(g,keyword))&&(filter==='全部'||(filter==='已启用')===(!off&&it.checked)));
            if(!items.length&&(g.items.length||!match(g,keyword)||filter!=='全部'))continue;
            const head=el('div','ca-line ca-group'),caption=el('div','ca-grow');
            caption.append(el('strong','',g.label),el('div','ca-note',g.available===false?'插件不可用':off?'组已停用 · 保留单项设置':`${items.length} 项`));head.append(caption);
            if(g.checked!==undefined)head.append(toggle(g,g.available===false,draw));
            list.append(head);
            if(!items.length)list.append(el('p','ca-note','暂无可展示的明细'));
            for(const it of items){
                const line=el('div','ca-line ca-entry');
                function activate(){
                    const close=narrow&&opened&&selected===it.key;
                    const prev=list.querySelector('.selected');
                    if(prev){prev.classList.remove('selected');prev.setAttribute('aria-expanded','false')}
                    opened=!close;split.classList.toggle('opened',opened);
                    if(close){++docRequest;detail.textContent='';root.classList.remove('reading');return}
                    if(selected!==it.key){docPath='';raw=false}
                    selected=it.key;b.classList.add('selected');b.setAttribute('aria-expanded','true');
                    show(it,g);
                    if(narrow)b.scrollIntoView({block:'nearest'});
                }
                const b=button('',e=>{if(!narrow||e.detail===0)activate()},'ca-name ca-grow');
                b.setAttribute('aria-expanded','false');
                b.ondblclick=()=>{if(narrow)activate()};
                b.append(el('strong','',it.label));
                if(it.id&&it.id!==it.label)b.append(el('div','ca-note',it.id));
                b.title=it.detail||it.label;
                line.append(b,toggle(it,off,()=>{if(filter!=='全部')draw()}));list.append(line);
                if(!first)first=b;if(selected===it.key)chosen=b;
            }
        }
        function show(it,g){
            ++docRequest;detail.textContent='';detail.scrollTop=0;
            if(tab==='skills'){docs(detail,it);return}
            detail.append(el('div','ca-note',g.label),el('h2','',it.label));
            if(it.id!==it.label)detail.append(el('code','',it.id));
            if(!g.available||!g.checked)detail.append(el('p','ca-warning',g.available?'整组已停用，当前不可调用。':'插件未启用或不可用。'));
            if(it.detail)detail.append(el('p','',it.detail));
            if(it.help&&it.help!==it.detail)detail.append(el('div','ca-help',it.help));
            if(it.params?.length){detail.append(el('h3','','参数说明'));
                for(const p of it.params){const field=el('div','ca-param');field.append(el('code','',p.name),el('small','ca-note',`  ${p.type} · ${p.required?'必填':'可选'}`),el('div','',p.detail));detail.append(field)}
            }
            if(!it.help&&!it.detail)detail.append(el('p','ca-note','暂无说明'));
        }
        if(!first){
            opened=false;root.classList.remove('reading');
            if(!list.childElementCount)list.append(el('p','ca-note','没有匹配的条目'));
            detail.textContent='没有匹配的条目';
        }else if(!narrow)(chosen||first).click();
        else if(opened&&chosen){opened=false;chosen.click()}
        else{opened=false;root.classList.remove('reading')}
    }
    function draw(){
        const pos=main.scrollTop, old=main.querySelector('.ca-list')?.scrollTop||0;
        ++docRequest;main.textContent='';main.classList.toggle('panes',!!data?.groups);if(!data)return;
        if(data.error){main.textContent=data.error;return}
        const keyword=q.value.trim().toLowerCase();
        if(tab==='overview')overview(keyword);
        else if(data.rows){
            for(const row of data.rows){
                if(row.type==='list'&&keyword){const items=row.items.filter(i=>match(i,keyword));main.append(makeRow({...row,items}));continue}
                main.append(makeRow(row));
            }
            const input=main.querySelector('.plugins-search input');
            if(input){input.value=q.value;input.dispatchEvent(new Event('input'));}
        }else listing(keyword);
        main.scrollTop=pos;const list=main.querySelector('.ca-list');if(list)list.scrollTop=old;
    }
    q.oninput=()=>{hint.hidden=!!q.value;opened=false;root.classList.remove('reading');draw()};
    document.addEventListener('keydown',e=>{
        if(e.key==='/'&&!e.target.matches('input,textarea')){e.preventDefault();q.focus()}
        if(e.key==='Escape'){if(root.classList.contains('reading')){root.querySelector('.ca-doctools button:last-child').click()}else if(narrow&&opened){main.querySelector('.ca-name.selected')?.click()}else if(q.value){q.value='';q.oninput()}}
    });
    load(tab);return root;
});
