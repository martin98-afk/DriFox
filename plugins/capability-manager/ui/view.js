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
    const close=button('',()=>bridge.invoke('capability:close'),'ca-close');
    // Servo 的 SVG 内 stroke 不跟随 CSS color（会落成近黑，深色主题看不见），
    // 必须给具体色值，并由 JS 负责在 hover / 换肤时重绘。
    close.innerHTML='<svg width="18" height="18" viewBox="0 0 20 20" aria-hidden="true"><path d="M4.5 4.5L15.5 15.5M15.5 4.5L4.5 15.5" fill="none" stroke-width="1.6" stroke-linecap="round"/></svg>';
    const cssVar=n=>(getComputedStyle(document.documentElement).getPropertyValue(n)||'').trim();
    const paintClose=()=>{const path=close.querySelector('path');if(path)path.setAttribute('stroke',cssVar('--text-secondary')||'#b9b3c2');};
    close.addEventListener('mouseenter',()=>{const path=close.querySelector('path');if(path)path.setAttribute('stroke',cssVar('--text')||'#e8e2f0');});
    close.addEventListener('mouseleave',paintClose);
    close.addEventListener('focus',()=>{const path=close.querySelector('path');if(path)path.setAttribute('stroke',cssVar('--text')||'#e8e2f0');});
    close.addEventListener('blur',paintClose);
    // 主题切换只换 CSS 变量、不重跑脚本：把重绘挂到 __applyTheme 上，
    // 否则换肤后图标仍是上一次主题的色。
    const prevApply=window.__applyTheme;
    window.__applyTheme=function(css){if(prevApply)prevApply(css);paintClose();};
    close.title='关闭能力管理';close.setAttribute('aria-label',close.title);
    top.append(title,search,close);
    // 入 DOM 后才能取到解析后的主题色，首帧着色必须放在 append 之后
    paintClose();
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
    function load(name, keep=false, keyword='', initialFilter='全部') {
        const id=++request; ++docRequest;
        if (!keep) {q.value=keyword; filter=initialFilter; selected=''; docPath=''; raw=false; main.scrollTop=0; root.classList.remove('reading');}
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
            data=read(result); state.values=data.values||{};
            if(data.rows)prepareGroups();
            draw();
        });
    }
    window.refreshCapabilities=()=>load(tab,true);
    window.openCapability=name=>{if(Object.hasOwn(tabs,name))load(name)};
    function toggle(item, disabled, after){
        const box=makeSwitch(item,!!item.checked,''); box.removeAttribute('aria-labelledby');
        box.setAttribute('aria-label',item.label);box.disabled=!!disabled;
        box.addEventListener('click',()=>{item.checked=state.values[item.key]; if(after)after();updateMeter()});
        return box;
    }
    const originalSet=window.__setValue;
    window.__setValue=(key,value)=>{
        originalSet(key,value);
        for(const group of data?.groups||[]){
            for(const it of [group,...group.items])if(it.key===key)it.checked=value;
        }
        if(data&&tab!=='overview')updateMeter();
    };
    function match(item,keyword){return [item.label,item.id,item.detail,item.source,item.search,item.name,item.badge,item.desc].join(' ').toLowerCase().includes(keyword)}
    function tokenText(info){
        if(Number.isFinite(info.tokens))return '~'+info.tokens.toLocaleString('en-US')+' tokens';
        return (info.summary||'').match(/~[\d,]+\s+tokens/i)?.[0]||'';
    }
    function active(it,g){
        if(tab==='lsp')return it.tone==='ok';
        return g.available!==false && g.checked!==false && (state.values[it.key]??it.checked)===true;
    }
    function accepts(it,g){
        return filter==='全部'||(filter==='已启用')===active(it,g);
    }
    // 只在收到新快照时归一化，筛选、启停和详情共享同一个条目对象。
    function prepareGroups(){
        const row=data.rows.find(r=>r.groups||r.type==='list');
        data.groups=row?.groups||[{label:row?.title||tabs[tab],items:row?.items||[]}];
        for(const g of data.groups)for(const it of g.items){
            it.label=it.label||it.name;
            it.detail=it.detail||it.desc||'';
            it.checked=state.values[it.key]??it.checked;
            if(tab==='lsp')it.switch=false;
        }
    }
    function updateMeter(){
        const meter=main.querySelector('.ca-meter');
        if(!meter||!data)return;
        let total=0,on=0;
        for(const g of data.groups||[])for(const it of g.items){total++;if(active(it,g))on++}
        const tokens=tokenText(data);
        meter.textContent=`${tab==='lsp'?'运行中':'已启用'} ${on}/${total}`+(tokens?' · '+tokens:'');
        meter.title=({tools:'默认主对话工具定义估算',skills:'已启用技能简介的提示词估算',mcp:'按服务开关筛选，连接状态见各行；用量按已发现的工具定义估算',lsp:'按语言服务器运行状态筛选，未安装的服务归入未运行'})[tab]||'当前分类总数';
    }
    function filters(){
        const bar=el('div','ca-filter'),choices=el('div','ca-choices');
        for(const label of ['全部','已启用','已关闭']){
            const text=tab==='lsp'?({'已启用':'运行中','已关闭':'未运行'}[label]||label):label;
            const b=button(text,()=>{filter=label;draw()});
            b.classList.toggle('selected',label===filter);b.setAttribute('aria-pressed',String(label===filter));
            choices.append(b);
        }
        bar.append(choices);
        for(const row of data.rows||[]){
            const key=row.global_key||(row.type==='switch'?row.key:null);
            if(key){
                const label=row.global_label||row.title;
                const option=el('div','ca-option');option.title=row.desc||label;
                option.append(el('span','ca-note',label),toggle({key,label,checked:state.values[key]}));
                bar.append(option);
            }
            if(row.add_action)bar.append(button(row.add_label||'添加',()=>bridge.invoke(row.add_action)));
        }
        if(narrow&&tab!=='mcp'&&tab!=='lsp')bar.append(el('span','ca-note ca-tip','双击收放详情'));
        bar.append(el('span','ca-meter'));main.append(bar);updateMeter();
    }
    const oldBadge=window.__setBadge,oldMcp=window.__setMcpSummary;
    window.__setBadge=(key,text,tone)=>{
        if(key!=='skills_summary')return oldBadge(key,text,tone);
        if(tab==='skills'&&data){data.summary=text;updateMeter()}
    };
    window.__setMcpSummary=text=>{
        oldMcp(text);
        if(tab==='mcp'&&data){data.summary=text;updateMeter()}
    };
    // 实时推送也写回快照，切换选中项或筛选后不回退到加载时的状态。
    function server(name){
        if(tab!=='mcp'||!data?.groups)return;
        for(const group of data.groups){
            const item=group.items.find(it=>it.name===name);
            if(item)return item;
        }
    }
    window.__setMcpState=(name,text,tone)=>{
        const it=server(name);if(!it)return;
        it.badge=text;it.tone=tone;
        if(it.statusNode){it.statusNode.textContent=text;it.statusNode.dataset.tone=tone}
    };
    window.__setMcpTokens=(name,text)=>{
        const it=server(name);if(!it)return;
        it.tokens=text;if(it.tokenNode)it.tokenNode.textContent=text;
    };
    window.__setMcpAuth=(name,label,action,danger)=>{
        const it=server(name);if(!it?.auth)return;
        Object.assign(it.auth,{label,action,danger});
        if(it.authNode){it.authNode.title=label;it.authNode.textContent=label;it.authNode.disabled=!action;it.authNode.classList.toggle('danger',!!danger)}
    };
    function actionButton(a){
        const btn=button(a.label,()=>{if(a.action)bridge.invoke(a.action)});
        btn.title=a.hint||a.label;btn.disabled=!!a.disabled||!a.action;
        btn.classList.toggle('danger',!!a.danger);return btn;
    }
    function showActions(detail,it){
        const actions=el('div','ca-line ca-actions');
        for(const action of it.actions||[])actions.append(actionButton(action));
        if(actions.childElementCount)detail.append(actions);
    }
    function appendSwitch(parent,it,off=false){
        if(it.switch!==false)parent.append(toggle(it,off,()=>{if(filter!=='全部')draw()}));
    }
    // 服务器的配置、鉴权和连接状态必须同时可见，不依赖选中或展开。
    function serverRow(it){
        const row=el('div','ca-server'),head=el('div','ca-server-head');
        if(it.icon){const img=el('img','mcp-icon');img.src=it.icon;img.alt='';head.append(img)}
        const title=el('div','ca-grow');title.append(el('strong','',it.name));
        it.statusNode=el('span','ca-status',it.badge);it.statusNode.dataset.tone=it.tone;
        it.tokenNode=el('span','ca-note',it.tokens);
        title.append(it.statusNode);head.append(title);appendSwitch(head,it);row.append(head);
        if(it.desc){const desc=el('div','ca-note ca-endpoint',it.desc);desc.title=it.desc;row.append(desc)}
        const actions=el('div','ca-line ca-actions');actions.append(it.tokenNode);
        if(it.auth){it.authNode=actionButton(it.auth);actions.append(it.authNode)}
        if(it.editable){
            actions.append(actionButton({label:'编辑',action:'mcp:edit:'+it.name}),
                actionButton({label:'删除',action:'mcp:delete:'+it.name,danger:true}));
        }
        if(it.cred){
            const line=el('div','ca-key'),field=el('input','input ca-secret');
            field.type='password';field.autocomplete='off';field.value=it.cred.value||'';
            field.dataset.key='mcp_cred:'+it.name;
            const caption=it.cred.label||'Key';field.setAttribute('aria-label',caption);
            field.placeholder=it.cred.placeholder||'粘贴后自动保存';
            const commit=()=>{
                if(field.value===(it.cred.value||''))return;
                it.cred.value=field.value;bridge.setValue(field.dataset.key,field.value);
            };
            field.onchange=commit;field.onblur=commit;
            line.append(el('span','ca-note',caption),field);
            if(it.cred.get_url)line.append(actionButton({label:'获取 Key',action:'mcp:getkey:'+it.name,hint:it.cred.get_url}));
            row.append(line);
        }
        row.append(actions);return row;
    }
    function hookMeta(it){
        const tags=el('div','ca-hook-tags');
        for(const tag of it.tags||[]){
            const chip=el('span','ca-note',tag.title||tag.text);chip.title=chip.textContent;chip.dataset.tone=tag.tone;tags.append(chip);
        }
        return tags;
    }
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
            if(tokenText(page))tile.append(el('span','ca-meter',tokenText(page)));
            if(page.unknown)tile.append(el('small','ca-note',`${page.unknown} 组暂无明细，未计入数量`));
            wall.append(tile);
        }
        if(!wall.childElementCount)wall.append(el('p','ca-note','没有匹配的能力'));
        if(!keyword){
            const actions=el('div','ca-line ca-short');
            actions.append(button('查看已关闭的工具 →',()=>load('tools',false,'','已关闭')),button('阅读技能文档 →',()=>load('skills')));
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
            host.classList.add('ca-reader');
            const picker=button('',()=>toggleFiles(files.hidden),'ca-btn ca-picker');
            const label=el('span','ca-current');picker.append(label,el('span','','▾'));
            function toggleFiles(show){
                files.hidden=!show;
                picker.setAttribute('aria-expanded',String(show));
                if(show)files.querySelector('.selected')?.focus();
            }
            const source=button(raw?'预览':'源码',()=>{raw=!raw;paint()}),focus=button('专注阅读',()=>{
                toggleFiles(false);const full=root.classList.toggle('reading');focus.textContent=full?'退出专注':'专注阅读';
            });
            if(root.classList.contains('reading'))focus.textContent='退出专注';
            tools.append(picker,source,focus);host.append(tools,files,body);
            toggleFiles(false);
            host.onfocusout=e=>{if(e.relatedTarget&&!host.contains(e.relatedTarget))toggleFiles(false)};
            body.addEventListener('mousedown',()=>toggleFiles(false));
            source.addEventListener('click',()=>toggleFiles(false));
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
                const n=++seq;docPath=path;label.textContent=path.split('/').pop();
                picker.title=path;picker.setAttribute('aria-label','切换文件：'+path);
                if(!files.hidden){toggleFiles(false);picker.focus()}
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
        const split=el('div',tab==='skills'?'ca-split ca-skills':'ca-split'),list=el('div','ca-list'),detail=el('div','ca-detail');
        const servers=tab==='mcp',hooks=tab==='hooks';
        split.classList.toggle('ca-servers',servers);split.classList.toggle('ca-hooks',hooks);
        split.append(list);if(!servers)split.append(splitter(split),detail);main.append(split);
        let first,chosen;
        for(const g of data.groups||[]){
            const off=g.available===false||g.checked===false;
            const items=g.items.filter(it=>(match(it,keyword)||match(g,keyword))&&accepts(it,g));
            if(!items.length&&(data.rows||g.items.length||!match(g,keyword)||filter!=='全部'))continue;
            const head=el('div','ca-line ca-group'),caption=el('div','ca-grow');
            caption.append(el('strong','',g.label),el('div','ca-note',g.available===false?'插件不可用':off?'组已停用 · 保留单项设置':`${items.length} 项`));head.append(caption);
            if(g.checked!==undefined)head.append(toggle(g,g.available===false,draw));
            list.append(head);
            if(hooks&&g.badge){
                caption.firstChild.textContent=g.badge;
                caption.lastChild.textContent=g.key+' · '+items.length+' 项';
            }else if(g.badge)caption.append(el('span','ca-note',g.badge));
            if(!items.length)list.append(el('p','ca-note','暂无可展示的明细'));
            for(const it of items){
                if(servers){list.append(serverRow(it));continue}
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
                if(tab==='lsp'){
                    it.statusNode=el('span','ca-status',it.badge);it.statusNode.dataset.tone=it.tone;
                    const meta=el('div','ca-line ca-meta');meta.append(it.statusNode);
                    b.append(meta);
                }
                line.append(b);
                appendSwitch(line,it,off);
                if(hooks){
                    const card=el('div','ca-hook'),foot=el('div','ca-hook-foot');
                    foot.append(hookMeta(it));showActions(foot,it);card.append(line,foot);list.append(card);
                }else list.append(line);
                if(!first)first=b;if(selected===it.key)chosen=b;
            }
        }
        function show(it,g){
            ++docRequest;detail.textContent='';detail.scrollTop=0;
            if(tab==='skills'){docs(detail,it);return}
            detail.append(el('div','ca-note',g.label),el('h2','',it.label));
            if(hooks){
                detail.append(hookMeta(it),el('h3','','执行内容'),el('pre','ca-hook-body',it.detail||'未提供执行内容'));
                return;
            }
            if(it.id&&it.id!==it.label)detail.append(el('code','',it.id));
            if(g.available===false||g.checked===false)detail.append(el('p','ca-warning',g.available?'整组已停用，当前不可调用。':'插件未启用或不可用。'));
            if(it.detail)detail.append(el('p','',it.detail));
            if(data.rows)showActions(detail,it);
            if(it.help&&it.help!==it.detail)detail.append(el('div','ca-help',it.help));
            if(it.params?.length){detail.append(el('h3','','参数说明'));
                for(const p of it.params){const field=el('div','ca-param');field.append(el('code','',p.name),el('small','ca-note',`  ${p.type} · ${p.required?'必填':'可选'}`),el('div','',p.detail));detail.append(field)}
            }
            if(!data.rows&&!it.help&&!it.detail)detail.append(el('p','ca-note','暂无说明'));
        }
        if(servers&&list.childElementCount)return;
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
        if(tab!=='overview')filters();
        if(tab==='overview')overview(keyword);
        else listing(keyword);
        main.scrollTop=pos;const list=main.querySelector('.ca-list');if(list)list.scrollTop=old;
    }
    q.oninput=()=>{hint.hidden=!!q.value;opened=false;root.classList.remove('reading');draw()};
    document.addEventListener('keydown',e=>{
        if(e.key==='/'&&!e.target.matches('input,textarea')){e.preventDefault();q.focus()}
        if(e.key==='F5'){e.preventDefault();load(tab,true);return}
        if(e.key==='Escape'){
            const picker=root.querySelector('.ca-picker[aria-expanded=true]');
            if(picker){e.preventDefault();picker.click();picker.focus();return}
            if(root.classList.contains('reading')){root.querySelector('.ca-doctools button:last-child')?.click()}else if(narrow&&opened){main.querySelector('.ca-name.selected')?.click()}else if(q.value){q.value='';q.oninput()}}
    });
    load(tab);return root;
});
