/* 复用设置页的 el、makeSwitch、makeRow 以及同一条本地消息通道。 */
registerPage('capabilities', function (row) {
    const tabs = {overview:'总览',tools:'工具',skills:'技能',mcp:'MCP',hooks:'钩子',lsp:'LSP',agents:'智能体'};
    const hints = {tools:'按插件查看工具、参数和使用说明',skills:'浏览技能主文档与参考文件',mcp:'管理服务器、连接与授权',hooks:'查看触发事件与执行内容',lsp:'查看语言服务、安装与诊断',agents:'查看智能体职责和指令'};
    const root = el('div','caps'), top = el('header','ca-top'), nav = el('nav','ca-nav'), main = el('div','ca-main');
    let tab = row.tab, data, request = 0, docRequest = 0, filter = '全部', selected = '', docPath = '', raw = false;
    let detailPos = 0, skillCleanup = null;
    let importState = null, importSeq = 0, closeDetail = null;
    // 同名 key 的开关（列表内 + 详情固定栏内）同步 aria-checked；后端回推 __setValue 也走这里。
    function syncAllSwitches(key, value){
        const on = value===true || value==='true';
        for(const node of root.querySelectorAll('.switch')){
            if(node.dataset.key===key) node.setAttribute('aria-checked', String(on));
        }
    }
    const button = (label, action, cls='ca-btn') => {
        const b = el('button',cls,label); b.type='button'; b.onclick=action; return b;
    };
    const q = el('input','ca-query'); q.type='search'; q.setAttribute('aria-label','搜索能力');
    const title = el('strong','','能力管理');
    const search=el('div','ca-search'), hint=el('span','ca-hint');
    hint.setAttribute('aria-hidden','true');search.append(q,hint);
    const close=button('',()=>bridge.invoke('capability:close'),'ca-close');
    close.title='关闭能力管理';close.setAttribute('aria-label',close.title);
    top.setAttribute('data-drifox-titlebar', '');
    top.append(title,search,close);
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
    const importHost = el('div','ca-import'); importHost.hidden = true;
    root.append(top,nav,main,importHost);
    function read(result){try{return JSON.parse(result)}catch(e){return {error:'读取失败，请刷新'}}}
    function load(name, keep=false, keyword='', initialFilter='全部') {
        const id=++request; ++docRequest;
        if (!keep) {
            if(skillCleanup){skillCleanup();skillCleanup=null}
            q.value=keyword; filter=initialFilter; selected=''; docPath=''; raw=false; detailPos=0;
            main.scrollTop=0; root.classList.remove('reading');
        }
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
        box.setAttribute('aria-label',item.label||'');box.disabled=!!disabled;
        box.addEventListener('click',()=>{item.checked=!!state.values[item.key]; syncAllSwitches(item.key,item.checked); if(after)after();updateMeter()});
        return box;
    }
    const originalSet=window.__setValue;
    window.__setValue=(key,value)=>{
        const next=value==='true'||value===true;
        originalSet(key,next);state.values[key]=next;syncAllSwitches(key,next);
        for(const group of data?.groups||[]){
            for(const it of [group,...group.items]){
                if(it.key===key){it.checked=next; if(it._card)it._card.classList.toggle('is-off',!active(it,group))}
            }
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
    function compactTokens(text){
        return String(text||'').replace(/(~?[\d,]+(?:\.\d+)?)\s*tokens/i,(m,num)=>{
            const v=Number(String(num).replace(/[~,]/g,''));
            if(!Number.isFinite(v))return m;
            return (v>=1000?('~'+(v/1000).toFixed(1).replace(/\.0$/,'')+'k'):num)+' tok';
        });
    }
    function updateMeter(){
        const meter=main.querySelector('.ca-meter');
        if(!meter||!data)return;
        let total=0,on=0;
        for(const g of data.groups||[])for(const it of g.items){total++;if(active(it,g))on++}
        const tokens=tokenText(data);
        const detail=(tokens?' · '+(narrow?compactTokens(tokens):tokens):'');
        meter.textContent=narrow?(on+'/'+total+detail):(`${{lsp:'运行中'}[tab]||'已启用'} ${on}/${total}`+detail);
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
        if(tab==='mcp'||tab==='skills'){
            const imp=button('',()=>openImport(tab),'ca-btn ca-importbtn');
            imp.append(el('span','ca-wide-only','从其他 agent 导入…'),el('span','ca-narrow-only','导入'));
            imp.title='从其他 agent 导入';
            bar.append(imp);
        }
        if(narrow&&tab!=='mcp'&&tab!=='lsp')bar.append(el('span','ca-note ca-tip','点击条目查看详情'));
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
    function actionButton(a, cls='ca-btn'){
        const btn=button(a.label,()=>{if(a.action)bridge.invoke(a.action)},cls);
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
    function hookMeta(it, forDetail=false){
        const tags=el('div', forDetail?'ca-dtags':'ca-hook-tags');
        for(const tag of it.tags||[]){
            const label = forDetail ? (tag.text||tag.title||'') : (tag.title||tag.text||'');
            const chip=el('span', forDetail?'ca-chip':'ca-note', label);
            chip.title=(tag.title&&tag.title!==label)?tag.title:label;
            chip.dataset.tone=tag.tone||'off';
            tags.append(chip);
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
        const loading=el('p','ca-note ca-pad','读取文档…');host.append(loading);
        bridge.detail('skills',name,result=>{
            if(id!==docRequest)return;
            const info=read(result);loading.remove();
            if(info.error){host.append(el('p','ca-note ca-pad',info.error));return}
            const files=el('div','ca-files'), body=el('article','ca-doc'), tools=el('div','ca-line ca-doctools');
            const picker=button('',()=>toggleFiles(files.hidden),'ca-btn ca-picker');
            picker.setAttribute('aria-expanded','false');
            const label=el('span','ca-current');picker.append(label,el('span','','▾'));
            host.classList.add('ca-doc-wrap');
            function toggleFiles(show){
                files.hidden=!show;
                picker.setAttribute('aria-expanded',String(show));
                if(show){
                    // 字号缩放后按钮高度会变，按工具栏实测高度贴边弹出文件下拉
                    files.style.top=(tools.offsetTop+tools.offsetHeight)+'px';
                    files.querySelector('.selected')?.focus();
                }
            }
            const source=button(raw?'预览':'源码',()=>{raw=!raw;paint();source.textContent=raw?'预览':'源码'});
            source.textContent=raw?'预览':'源码';
            const focus=button('专注阅读',()=>{
                toggleFiles(false);const full=root.classList.toggle('reading');focus.textContent=full?'退出专注':'专注阅读';
            });
            if(root.classList.contains('reading'))focus.textContent='退出专注';
            tools.append(picker,source,focus);host.append(tools,files,body);
            toggleFiles(false);
            const outer=host.closest('.ca-detail');
            skillCleanup=()=>{if(outer)outer.onfocusout=null};
            if(outer)outer.onfocusout=e=>{
                if(e.relatedTarget&&!host.contains(e.relatedTarget))toggleFiles(false);
            };
            body.addEventListener('mousedown',()=>toggleFiles(false));
            source.addEventListener('click',()=>toggleFiles(false));
            let content=info,seq=0;
            function paint(){
                source.textContent=raw?'预览':'源码';
                source.disabled=!content.html;
                body.textContent='';
                if(content.error||content.truncated||content.binary){
                    body.append(el('p','ca-note',content.error||(content.truncated?'文件超过 256 KB，无法预览':'二进制文件不支持预览')));
                }else if(content.image){
                    const img=el('img');img.src=content.image;img.alt=docPath;body.append(img);
                }else if(content.html&&!raw){
                    body.innerHTML=content.html;
                }else{
                    body.append(el('pre','',content.text||''));
                }
                body.scrollTop=0;
            }
            function open(path){
                const n=++seq;docPath=path;label.textContent=path.split('/').pop();
                picker.title=path;picker.setAttribute('aria-label','切换文件：'+path);
                if(!files.hidden){toggleFiles(false)}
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
                if(link.startsWith('#')){
                    const target=Array.from(body.querySelectorAll('[id]')).find(t=>t.id===link.slice(1));
                    if(target)target.scrollIntoView();return;
                }
                try{
                    const path=decodeURIComponent(new URL(link,'https://local/'+docPath).pathname.slice(1));
                    if(paths.includes(path))open(path);
                }catch(err){}
            });
            open(paths.includes(docPath)?docPath:info.skill_md);
        });
    }

    function copyBody(text,btn){
        const ok=()=>{
            if(btn&&!btn.dataset.done){
                btn.dataset.done='1';btn.textContent='已复制';
                setTimeout(()=>{btn.textContent='复制';delete btn.dataset.done},1300);
            }
        };
        const fallback=()=>{
            const ta=el('textarea');ta.value=text;
            ta.style.cssText='position:fixed;top:0;left:-9999px;opacity:.001';
            document.body.appendChild(ta);ta.select();
            let succeeded=false;
            try{succeeded=document.execCommand('copy')}catch(e){}
            ta.remove();if(succeeded)ok();
        };
        if(navigator.clipboard&&navigator.clipboard.writeText)navigator.clipboard.writeText(text).then(ok,fallback);
        else fallback();
    }

    function listing(keyword){
        const split=el('div',tab==='skills'?'ca-split ca-skills':'ca-split'),
              list=el('div','ca-list'),
              detail=el('div','ca-detail');
        const servers=tab==='mcp',hooks=tab==='hooks';
        split.classList.toggle('ca-servers',servers);
        split.classList.toggle('ca-hooks',hooks);

        const dhead=el('div','ca-dhead'),
              backBtn=button('‹ 返回',()=>closeDetail&&closeDetail(),'ca-btn ca-back'),
              dtitle=el('strong','ca-dtitle'),
              dright=el('div','ca-dright');
        dtitle.title='';

        dhead.append(backBtn,dtitle,dright);

        const dbody=el('div','ca-dbody');
        detail.append(dhead,dbody);

        split.append(list);
        if(!servers)split.append(splitter(split),detail);
        main.append(split);

        let first,chosen;

        function clearDetail(text, asEmpty=true){
            ++docRequest;
            if(skillCleanup){skillCleanup();skillCleanup=null}
            dtitle.textContent='';dtitle.title='';dright.textContent='';
            dbody.textContent=text||'';
            dbody.scrollTop=0;
            dbody.className='ca-dbody'+(asEmpty&&text?' is-placeholder':'');
        }

        closeDetail=()=>{
            opened=false;detailPos=0;
            split.classList.remove('opened','detail-view');
            root.classList.remove('reading');
            const keep=list.scrollTop;
            clearDetail('');
            list.scrollTop=keep;
            list.querySelectorAll('.ca-name').forEach(n=>n.setAttribute('aria-expanded','false'));
        };

        for(const g of data.groups||[]){
            const off=g.available===false||g.checked===false;
            const items=g.items.filter(it=>(match(it,keyword)||match(g,keyword))&&accepts(it,g));
            if(!items.length&&(data.rows||g.items.length||!match(g,keyword)||filter!=='全部'))continue;

            const head=el('div','ca-line ca-group'),caption=el('div','ca-grow');
            const gTitle = hooks && g.badge ? g.badge : g.label;
            const gSub  = hooks && g.badge ? (g.key+' · '+items.length+' 项')
                        : (g.available===false?'插件不可用':off?'组已停用 · 保留单项设置':`${items.length} 项`);
            caption.append(el('strong','',gTitle),el('div','ca-note',gSub));
            head.append(caption);
            list.append(head);

            if(!hooks){
                // 工具/智能体组总开关保持原样；hooks 各事件分组原本无总开关，后续逻辑也对齐不写 g.key
                if(g.badge)caption.append(el('span','ca-note',g.badge));
                if(g.checked!==undefined)head.append(toggle(g,g.available===false,draw));
            }
            if(!items.length)list.append(el('p','ca-note ca-group-empty','暂无可展示的明细'));

            for(const it of items){
                if(servers){list.append(serverRow(it));continue}
                const line=el('div','ca-line ca-entry');
                const card=hooks?el('div','ca-hook'):null;

                function activate(fromRefresh=false){
                    const sameItem = selected===it.key;
                    const targetPos = (fromRefresh && sameItem) ? dbody.scrollTop : 0;
                    if(!sameItem){docPath='';raw=false}
                    selected=it.key;
                    opened=true;
                    split.classList.add('opened');
                    split.classList.toggle('detail-view',narrow);
                    for(const n of list.querySelectorAll('.ca-name')){
                        const on = n===rowBtn;
                        n.classList.toggle('selected',on);
                        n.classList.toggle('infocus',!narrow || (on&&opened));
                        n.setAttribute('aria-expanded',String(on&&narrow));
                    }
                    for(const c of list.querySelectorAll('.ca-hook.is-sel'))c.classList.remove('is-sel');
                    if(card)card.classList.add('is-sel');
                    show(it,g,targetPos);
                    if(!fromRefresh && narrow)rowBtn.scrollIntoView({block:'nearest'});
                }
                const rowBtn=button('',()=>activate(false),'ca-name ca-grow');
                rowBtn._activate=activate;
                rowBtn.setAttribute('aria-expanded','false');
                rowBtn.append(el('span','ca-chev'),el('strong','',it.label));
                if(it.id&&it.id!==it.label){
                    rowBtn.append(el('div','ca-note ca-idnote',it.id));
                }
                rowBtn.title=it.label||'';

                if(tab==='lsp'){
                    it.statusNode=el('span','ca-status',it.badge||'');
                    it.statusNode.dataset.tone=it.tone;
                    const meta=el('div','ca-line ca-meta');meta.append(it.statusNode);
                    rowBtn.append(meta);
                }
                rowBtn.classList.toggle('is-open',opened&&selected===it.key);
                line.append(rowBtn);

                let sw=null;
                if(it.switch!==false){
                    sw=toggle(it,off,()=>{
                        it.checked=state.values[it.key];
                        if(card)card.classList.toggle('is-off',!active(it,g));
                        if(filter!=='全部')draw();
                    });
                    line.append(sw);
                }

                if(hooks){
                    it._card=card;
                    card.classList.toggle('is-off',!active(it,g));
                    const foot=el('div','ca-hook-foot'),footLeft=el('div','ca-hook-foot-left');
                    footLeft.append(hookMeta(it,false));
                    const editBtn=(it.actions||[]).find(a=>!a.danger);
                    if(editBtn){
                        const b=actionButton(editBtn,'ca-hook-edit');b.title='编辑此条目';
                        footLeft.append(b);
                    }
                    foot.append(footLeft);
                    card.append(line,foot);
                    list.append(card);
                }else{
                    list.append(line);
                }

                // 窄屏点「返回」后 selected 仍是最后看过的项，列表用小圆点或高亮背景表示 current（不触发展开详情）
                if(selected===it.key && !opened) rowBtn.classList.add('selected');
                if(!first)first=rowBtn;
                if(selected===it.key)chosen=rowBtn;
            }
        }

        function actionButtonsInto(target, it){
            for(const a of (it.actions||[])){
                const btn=actionButton(a,'ca-btn ca-dbtn');
                target.append(btn);
            }
        }

        function renderStandardHead(it,g){
            dtitle.textContent=it.label;
            dtitle.title=it.label;
            dright.textContent='';
            if(it.switch!==false){
                const groupOff=g.available===false;
                const box=toggle(it,groupOff,()=>{
                    it.checked=state.values[it.key];
                    if(filter!=='全部' && narrow){draw();return}
                    if(filter==='已启用' && !active(it,g))draw();
                    else if(filter==='已关闭' && active(it,g))draw();
                });
                box.classList.add('ca-dswitch');
                box.setAttribute('aria-label',it.label);
                box.title=g.checked===false?'分组已停用，此开关仅调整单项偏好':'启用 / 关闭';
                dright.prepend(box);
            }
            // 只有明确的非危险主操作放右侧工具区，比如「编辑」「安装」；
            // 「删除」与禁用态再放到底部危险区，窄屏标题不被挤没、不误点。
            if(g.available===false&&it.switch!==false){
                dright.append(el('span','ca-note ca-groupoff-tag','插件未启用'));
            }
        }

        function show(it,g,targetPos=0){
            ++docRequest;
            if(skillCleanup){skillCleanup();skillCleanup=null}
            dbody.className='ca-dbody';
            dbody.textContent='';
            detail.classList.remove('ca-detail-skill');
            renderStandardHead(it,g);

            if(tab!=='skills'){
                for(const a of (it.actions||[])){
                    if(a.danger||!a.action)continue;
                    const btn=actionButton(a,'ca-btn ca-dbtn');
                    dright.append(btn);
                }
            }

            if(tab==='skills'){
                detail.classList.add('ca-detail-skill');
                dbody.classList.add('ca-dskill');
                docs(dbody,it);
                dbody.scrollTop=restoreScrollSafe(targetPos);
                return;
            }

            if(hooks){
                buildHookDetail(it,g,restoreScrollSafe(targetPos));
                dbody.scrollTop=restoreScrollSafe(targetPos);
                return;
            }

            // 工具 / 智能体 / LSP：标题由固定栏承担，正文只放来源、描述、参数与说明
            const crumbs=el('div','ca-crumbs');
            let crumbText=groupTitleText(g);
            crumbs.append(el('span','ca-crumb-tag',crumbText));
            if(tab==='lsp'){
                const st=el('span','ca-status-inline',it.badge||'');st.dataset.tone=it.tone||'';crumbs.append(st);
            }
            dbody.append(crumbs);
            if(it.id&&it.id!==it.label)dbody.append(el('code','ca-idcode',it.id));

            if(g.available===false||g.checked===false){
                dbody.append(el('div','ca-warning',g.available?'整组已停用，当前不可调用。':'插件未启用或不可用。'));
            }
            if(it.detail)dbody.append(el('p','ca-p',it.detail));
            if(it.help&&it.help!==it.detail){
                dbody.append(el('h3','ca-sec-title','详细说明'));
                const helpBox=el('div','ca-help-text');helpBox.textContent=it.help;dbody.append(helpBox);
            }
            if(it.params&&it.params.length){
                dbody.append(el('h3','ca-sec-title','参数说明 · '+it.params.length));
                const wrapParams=el('div','ca-params');
                for(const p of it.params){
                    const itemBox=el('div','ca-param-item');
                    const phead=el('div','ca-pitem-head');
                    phead.append(el('code','ca-pname',p.name));
                    const badges=el('span','ca-pmeta');
                    badges.append(el('span','ca-ptype',p.type||'any'),el('span',p.required?'ca-preq':'ca-popt',p.required?'必填':'可选'));
                    phead.append(badges);itemBox.append(phead);
                    if(p.detail)itemBox.append(el('div','ca-pdesc',p.detail));
                    wrapParams.append(itemBox);
                }
                dbody.append(wrapParams);
            }
            appendDangerZone(dbody,it,'管理操作');
            if(!it.detail&&!(it.help&&it.help!==it.detail))dbody.append(el('p','ca-note','暂无更多说明'));
            dbody.scrollTop=restoreScrollSafe(targetPos);
        }
        function restoreScrollSafe(v){return (Number.isFinite(v)&&v>0)?v:0}

        function pushDangerButtons(target, actionsList){
            for(const a of actionsList){
                target.append(actionButton(a,'ca-btn ca-endbtn'));
                if(a.disabled && a.hint)target.append(el('span','ca-end-note',a.hint));
            }
        }

        function renderDangerSection(host, it){
            const danger=(it.actions||[]).filter(a=>a.danger);
            if(!danger.length)return;
            const bar=el('div','ca-endbar');
            const btns=el('div','ca-end-btns');
            pushDangerButtons(btns, danger);
            bar.append(btns);
            host.append(bar);
        }

        function groupTitleText(g, tabName){
            if(!g)return tabName;
            const rawLabel=String(g.label||'').replace(/^Event:\s*/,'');
            return rawLabel||g.badge||tabName;
        }

        function buildHookDetail(it,g,restorePos=0){
            dbody.classList.add('ca-hook-page');
            const ctx=el('section','ca-ctx');
            const evLine=el('div','ca-ctx-ev');
            evLine.append(el('strong','ca-ctx-subtitle',g.badge||g.label||'触发事件'));
            const evKey=String(g.key||'');
            if(evKey)evLine.append(el('code','ca-ctx-key',evKey));
            ctx.append(evLine);

            const nonMatcherTags=(it.tags||[]).filter(t=>t.tone!=='matcher');
            ctx.append(hookMeta(Object.assign({},it,{tags:nonMatcherTags}),true));

            const facts=el('div','ca-ctx-facts');
            const typeLabel={
                prompt:'提示词（Prompt）',
                command:'Shell 命令',
                python:'Python 脚本',
                http:'HTTP 请求',
            }[it.kind]||stringType(it.kind)||'命令';
            const fType=el('div','ca-ctx-fact');
            fType.append(el('span','ca-ctx-k','类型'),el('span','ca-ctx-v',typeLabel));
            facts.append(fType);
            const fMatch=el('div','ca-ctx-fact ca-ctx-wide');
            fMatch.append(el('span','ca-ctx-kcan-use','匹配条件'));
            fMatch.append(el(it.matcher?'code':'span','ca-ctx-v'+(it.matcher?' ca-mono':'')),it.matcher||'不限范围（每次触发）');
            facts.append(fMatch);
            ctx.append(facts);
            dbody.append(ctx);

            const execCard=el('section','ca-exec');
            const bar=el('div','ca-exec-bar');
            bar.append(el('h3','ca-exec-heading','执行内容'));
            const actionsBar=el('div','ca-exec-actions');
            const bodyHost=el('div','ca-exec-body');
            const hasPreview=!!it.detailHtml;
            let showPreview=hasPreview && !raw;

            const paintBody=()=>{
                bodyHost.textContent='';
                if(showPreview){
                    const art=el('article','ca-md');
                    art.innerHTML=it.detailHtml;
                    bodyWrapAddLinks(art);
                    bodyHost.append(art);
                }else{
                    bodyHost.append(el('pre','ca-raw',it.detail||'（未提供执行内容）'));
                }
            };
            const paintActions=()=>{
                actionsBar.textContent='';
                if(hasPreview){
                    const switchGroup=el('div','ca-toggle-group');
                    switchGroup.setAttribute('role','group');
                    switchGroup.setAttribute('aria-label','内容视图');
                    for(const [name,isPreview] of [['预览',true],['原文',false]]){
                        const on=showPreview===isPreview;
                        const b=button(name,()=>{
                            showPreview=isPreview;
                            raw=!isPreview;
                            paintActions();paintBody();
                        },'ca-toggle-btn'+(on?' selected':''));
                        b.setAttribute('aria-pressed',String(on));
                        switchGroup.append(b);
                    }
                    actionsBar.append(switchGroup);
                }
                const cp=button('复制',()=>copyBody(it.detail||'',cp),'ca-btn ca-copy-btn');
                cp.setAttribute('aria-label','复制完整原文');
                cp.title='复制完整原文';
                actionsBar.append(cp);
            };
            bar.append(actionsBar);
            execCard.append(bar,bodyHost);
            dbody.append(execCard);
            paintBody();paintActions();

            renderDangerSection(dbody,it);
            dbody.scrollTop=restorePos||0;
        }
        function stringType(k){return k}
        function bodyWrapAddLinks(rootEl){
            for(const a of rootEl.querySelectorAll('a[href]')){
                const href=a.getAttribute('href')||'';
                a.onclick=e=>{
                    e.preventDefault();
                    if(/^https?:\/\//i.test(href))bridge.invoke('skill:open:'+href);
                };
                a.style.cursor='pointer';
            }
        }

        // ── 首次进入与刷新后的定位 ──
        if(servers&&list.childElementCount)return;
        if(!first){
            opened=false;root.classList.remove('reading');
            if(!list.childElementCount)list.append(el('p','ca-note ca-empty-text','没有匹配的条目'));
            selected='';
            clearDetail('没有匹配的条目');
            return;
        }

        if(!narrow){
            (chosen||first)._activate(true);
        }else if(opened&&(chosen||first)){
            // 用户在详情里点了开关或因筛选导致当前项离开列表：停留在详情，接着看下一个匹配项；没有则回列表
            (chosen||first)._activate(true);
        }else{
            opened=false;detailPos=0;
            for(const b of list.querySelectorAll('.ca-name'))b.setAttribute('aria-expanded','false');
            clearDetail('');
        }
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

    // ── 从其他 agent 导入 ────────────────────────────────
    function openImport(which){
        if(importState)return;
        importState={tab:which,loading:true,error:'',token:'',sources:[],candidates:[],checked:new Set(),mode:'copy',result:null,busy:false};
        renderImport();
        const seq=++importSeq;
        bridge.detail('import',which,result=>{
            if(seq!==importSeq||!importState)return;
            importState.loading=false;
            const payload=read(result);
            if(payload.error){importState.error=payload.error;renderImport();return}
            importState.token=payload.token||'';
            importState.sources=payload.sources||[];
            importState.candidates=payload.candidates||[];
            renderImport();
        });
    }
    function closeImport(){
        if(!importState)return;
        importState=null;importSeq++;
        importHost.hidden=true;importHost.textContent='';
        const btn=main.querySelector('.ca-importbtn');
        if(btn)btn.focus();
    }
    function refreshImportFoot(){
        if(!importState)return;
        const foot=importHost.querySelector('.ca-ipfoot');
        if(!foot)return;
        const count=foot.querySelector('.ca-ipcount');
        if(count)count.textContent='已选 '+importState.checked.size+' 项';
        const applyBtn=foot.querySelector('[data-ip-apply]');
        if(applyBtn)applyBtn.disabled=importState.busy||importState.checked.size===0;
    }
    function applyImport(){
        if(!importState||importState.busy||!importState.token||!importState.checked.size)return;
        const tabNow=importState.tab;
        const mode=tabNow==='skills'?importState.mode:'copy';
        const ids=Array.from(importState.checked);
        importState.busy=true;refreshImportFoot();
        bridge.invoke('import:apply:'+importState.token+':'+mode+':'+ids.join(','));
        bridge.detail('import','last',res=>{
            if(!importState)return;
            const result=read(res);
            importState.busy=false;
            importState.checked=new Set();
            bridge.detail('import',tabNow,rescanRaw=>{
                if(!importState)return;
                const fresh=read(rescanRaw);
                if(!fresh.error){
                    importState.token=fresh.token||importState.token;
                    importState.sources=fresh.sources||[];
                    importState.candidates=fresh.candidates||[];
                }
                importState.result=result;
                renderImport();
                load(tabNow,true);
            });
        });
    }
    function renderImport(){
        if(!importState){importHost.hidden=true;importHost.textContent='';return}
        importHost.hidden=false;importHost.textContent='';
        const which=importState.tab;
        const head=el('div','ca-iphead');
        head.append(el('h3','',which==='mcp'?'导入 MCP 服务器':'导入技能'),el('span','ca-note','只读本地配置文件；密钥只显示键名，导入只在你勾选后执行'));
        const x=button('',()=>closeImport(),'ca-close');
        x.setAttribute('aria-label','关闭导入面板');x.title='关闭导入面板';
        head.append(x);importHost.append(head);
        const body=el('div','ca-ipbody');importHost.append(body);
        if(importState.loading){body.append(el('p','ca-note','正在扫描本机配置…'));return}
        if(importState.error)body.append(el('p','ca-warning',importState.error));
        const srcSec=el('section','ca-ipsec');srcSec.append(el('h4','','扫描到的来源'));
        for(const s of importState.sources||[]){
            const row=el('div','ca-ipsrc');
            row.append(el('span','ca-ipdot'+(s.exists&&!s.error?' ok':' miss')),el('strong','',s.label||s.kind),el('code','',s.path||''));
            const info=s.error?('解析失败：'+s.error):(s.exists?(s.count||0)+' 项':'未找到');
            row.append(el('span','ca-note',info));
            srcSec.append(row);
        }
        body.append(srcSec);
        const candSec=el('section','ca-ipsec');candSec.append(el('h4','','可导入的条目'));
        if(which==='skills'){
            const modeRow=el('div','ca-ipmode');
            modeRow.append(el('span','ca-note','导入方式'));
            for(const [val,label] of [['copy','复制到技能目录'],['link','链接原目录']]){
                const mb=button(label,()=>{importState.mode=val;renderImport()},'ca-btn'+(importState.mode===val?' selected':''));
                mb.setAttribute('aria-pressed',String(importState.mode===val));
                modeRow.append(mb);
            }
            candSec.append(modeRow);
        }
        for(const c of importState.candidates||[]){
            const lab=el('label','ca-ipcand'+(c.exists?' is-disabled':''));
            const box=el('input');box.type='checkbox';box.disabled=!!c.exists;box.checked=importState.checked.has(c.id);
            box.onchange=()=>{
                if(box.checked)importState.checked.add(c.id);else importState.checked.delete(c.id);
                refreshImportFoot();
            };
            const grow=el('span','ca-grow');
            grow.append(el('strong','',c.name),' ',el('span','ca-tag',c.transport||c.shape||''));
            if(c.exists)grow.append(' ',el('span','ca-tag muted','已存在'));
            if(c.detail)grow.append(el('div','ca-note',c.detail));
            if(c.meta)grow.append(el('div','ca-note',c.meta));
            if(c.warnings&&c.warnings.length)grow.append(el('div','ca-note','⚠ '+c.warnings.join('；')));
            grow.append(el('div','ca-note','来自 '+(c.source_label||c.source||'')));
            lab.append(box,grow);
            candSec.append(lab);
        }
        if(!(importState.candidates||[]).length)candSec.append(el('p','ca-note','没有找到可导入的条目'));
        body.append(candSec);
        const foot=el('div','ca-ipfoot');
        foot.append(el('span','ca-ipcount','已选 '+importState.checked.size+' 项'));
        foot.append(button('取消',()=>closeImport()));
        const applyBtn=button('导入所选',()=>applyImport(),'ca-btn primary');
        applyBtn.setAttribute('data-ip-apply','');
        applyBtn.disabled=importState.busy||importState.checked.size===0;
        foot.append(applyBtn);
        importHost.append(foot);
        if(importState.result){
            const r=importState.result;
            const failures=(r.items||[]).filter(it=>it.status==='failed'&&it.error).map(it=>'；'+(it.name||'')+' '+it.error).join('');
            const text=r.error
                ?('导入失败：'+r.error)
                :('已导入 '+(r.imported||0)+' 项 · 跳过 '+(r.skipped||0)+' 项 · 失败 '+(r.failed||0)+' 项'+failures);
            const res=el('div','ca-ipresult',text);res.setAttribute('role','status');importHost.append(res);
        }
    }
    q.oninput=()=>{hint.hidden=!!q.value;opened=false;root.classList.remove('reading');draw()};
    document.addEventListener('keydown',e=>{
        if(e.key==='/'&&!e.target.matches('input,textarea')){e.preventDefault();q.focus()}
        if(e.key==='F5'){e.preventDefault();load(tab,true);return}
        if(e.key==='Escape'){
            if(importState){e.preventDefault();closeImport();return}
            const picker=root.querySelector('.ca-picker[aria-expanded=true]');
            if(picker){e.preventDefault();picker.click();picker.focus();return}
            if(root.classList.contains('reading')){root.querySelector('.ca-doctools button:last-child')?.click()}else if(narrow&&opened){e.preventDefault();if(closeDetail)closeDetail()}else if(q.value){q.value='';q.oninput()}}
    });
    load(tab);return root;
});
