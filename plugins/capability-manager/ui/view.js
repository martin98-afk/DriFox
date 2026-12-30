/* 复用设置页的 el、makeSwitch、makeRow 以及同一条本地消息通道。 */
registerPage('capabilities', function (row) {
    const tabs = {overview:'总览',tools:'工具',skills:'技能',mcp:'MCP',hooks:'钩子',lsp:'LSP',agents:'智能体'};
    const hints = {tools:'选择助手能用的工具',skills:'管理常用技能和导入',mcp:'连接外部服务',hooks:'设置自动执行的操作',lsp:'管理代码诊断',agents:'查看分工与指令'};
    let expandedServer='';
    const root = el('div','caps'), top = el('header','ca-top'), nav = el('nav','ca-nav'), main = el('div','ca-main');
    let tab = row.tab, data, request = 0, docRequest = 0, filter = '全部', selected = '', docPath = '', raw = false;
    let detailPos = 0, skillCleanup = null, filterList = null;
    // 返回列表 / 切换详情时的位置记忆（列表缓存仅在 DOM 渲染可见时更新，避免隐藏元素被浏览器清零）
    const listPosBag = {}, detailPosBag = {}, lastSelByTab = {};
    const isShownEl = n => !!(n && n.offsetWidth > 0 && n.offsetHeight > 0);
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
    const clearSearch=button('清空',()=>{q.value='';q.oninput();q.focus()},'ca-clear');
    clearSearch.setAttribute('aria-label','清空搜索');
    clearSearch.title='清空搜索 (Esc)';
    function syncSearch(){
        hint.hidden=!!q.value;
        clearSearch.hidden=!q.value;
    }
    hint.setAttribute('aria-hidden','true');search.append(q,hint,clearSearch);
    const close=button('',()=>bridge.invoke('capability:close'),'ca-close');
    close.title='关闭能力管理';close.setAttribute('aria-label',close.title);
    top.setAttribute('data-drifox-titlebar', '');
    const back=button('返回总览',()=>load('overview'),'ca-btn ca-history-back');
    back.hidden=true;
    top.append(title,search,back,close);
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
        if (isShownEl(main.querySelector('.ca-list')) && tab !== 'overview') listPosBag[tab] = main.querySelector('.ca-list').scrollTop;
        if(name==='learning'){
            if(!keep)openLearning();
            else main.querySelector('.ca-history .ca-refresh')?.click();
            return;
        }
        search.hidden=false;
        back.hidden=true;
        title.textContent='能力管理';
        const id=++request; ++docRequest;
        filterList=null;
        committed=null;
        if (!keep) {
            if(skillCleanup){skillCleanup();skillCleanup=null}
            q.value=keyword; filter=initialFilter; selected=''; docPath=''; raw=false; detailPos=0;
            // 切回曾浏览过的 tab 时列表滚回该 tab 自己的位置（恢复在 draw 里执行，此处留记忆不动）
            main.scrollTop=(name==='overview')?0:(listPosBag[name]||0); root.classList.remove('reading');
        }
        if(!keep)opened=false;
        tab=name;hint.textContent=tab==='overview'?'搜索全部能力  /':'搜索'+tabs[tab]+'  /';
        syncSearch();
        nav.textContent='';nav.hidden=name==='overview';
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
    window.openCapabilityMcp=name=>{
        expandedServer=name;
        load('mcp',false,name);
    };
    function toggle(item, disabled, after){
        const box=makeSwitch(item,!!item.checked,''); box.removeAttribute('aria-labelledby');
        box.setAttribute('aria-label',item.label||'');box.disabled=!!disabled;
        box.addEventListener('click',()=>{item.checked=!!state.values[item.key]; syncAllSwitches(item.key,item.checked); if(after)after();updateMeter()});
        return box;
    }
    const originalSet=window.__setValue;
    window.__setValue=(key,value)=>{
        if(key==='tool_selection_model'||key==='tool_selection')return originalSet(key,value);
        const next=value==='true'||value===true;
        originalSet(key,next);state.values[key]=next;syncAllSwitches(key,next);
        for(const group of data?.groups||[]){
            for(const it of [group,...group.items]){
                if(it.key===key){it.checked=next; if(it._card)it._card.classList.toggle('is-off',!active(it,group))}
            }
        }
        if(data&&tab!=='overview')updateMeter();
    };
    function searchText(item){
        return [item.label,item.id,item.detail,item.source,item.search,item.name,item.badge,item.desc].join(' ').toLowerCase();
    }
    function match(item,keyword){
        if(!keyword)return true;
        const haystack=searchText(item);
        return keyword.split(/\s+/).every(word=>haystack.includes(word));
    }
    function segments(label,options,current,change){
        const bar=el('div','ca-segments');
        bar.setAttribute('role','group');bar.setAttribute('aria-label',label);
        for(const [key,text,title] of options){
            const b=button(text,()=>{
                if(current===key)return;
                current=key;
                for(const node of bar.children)node.setAttribute('aria-pressed',String(node===b));
                change(key);
            },'ca-segment');
            b.setAttribute('aria-pressed',String(current===key));b.title=title;bar.append(b);
        }
        return bar;
    }
    function loadingBar(info){
        if(!info)return;
        const line=el('div','ca-loading');
        function control(label,key,enabled,tip){
            const field=el('div','ca-quick');
            const box=makeSwitch({key},enabled,'');
            box.removeAttribute('aria-labelledby');
            box.setAttribute('aria-label',label);
            box.title=tip;
            field.append(el('strong','',label),box);
            line.append(field);
            return box;
        }
        const ai=control('AI 接管','ai_capability_management',info.managed,'允许 AI 管理能力并根据本地经验改进选择');
        if(!info.managerAvailable&&!info.managed){
            ai.disabled=true;
            ai.title='请先在工具中启用能力管理工具';
        }
        control('按需调用','tool_loading',info.mode==='auto',
            info.ready?'新对话中只常驻基础和固定工具，其余按需查找':'需先启用工具搜索和中转，当前仍加载全部工具');
        main.append(line);
        const box=el('section','ca-selection'), header=el('div','ca-selection-row');
        const choices=[
            ['fast','极速','仅用本地索引和已有经验，不发起额外模型请求。'],
            ['auto','智能','优先本地搜索。候选接近、未命中或任务复杂时请子代理复核。'],
            ['precise','精准','自然语言搜索由子代理选工具，必要时换词检索。'],
            ['deep','深度','子代理选定后再次核对用途与参数，等待时间更长。']
        ];
        const strategy=info.selection||'auto';
        const note=el('div','ca-selection-hint');
        function describe(mode){
            const option=choices.find(v=>v[0]===mode)||choices[1];
            note.textContent=option[2]+(mode==='fast'?'':' 会发送本轮任务片段和候选摘要，可能额外计费。');
        }
        const models=info.selectorModels||{}, active=info.selectorModel||'';
        const picker=el('div','ca-model-picker');
        const label=el('span','','子代理模型');label.id='ca-select-model';
        const options=[{value:'',label:'跟随主模型'},...Object.entries(models).map(([value,label])=>({value,label}))];
        if(active&&!models[active])options.push({value:active,label:'模型不可用，已回退本地'});
        picker.append(label,makeSelect({key:'tool_selection_model',options},active,label.id));
        picker.hidden=strategy==='fast';
        header.append(el('strong','','工具选择'),segments('工具选择策略',choices,strategy,key=>{
            describe(key);picker.hidden=key==='fast';bridge.setValue('tool_selection',key);
        }));
        describe(strategy);
        box.append(header,note,picker);
        main.append(box);
    }
    function openLearning(){
        ++request;
        ++docRequest;
        data=null;
        filterList=null;
        tab='learning';
        nav.hidden=true;
        search.hidden=true;
        back.hidden=false;
        title.textContent='能力学习';
        main.classList.remove('panes');
        const host=el('div','ca-history');
        main.textContent='';
        main.append(host);
        main.scrollTop=0;
        readHistory(host,{view:'results',page:1});
    }
    // 成果只展示结论和关键操作。详细证据及复用控制按条目展开，不再次请求数据。
    function lessonRow(item,expanded,shared,change,showProcess){
        const row=el('article','ca-result');
        row.dataset.lesson=item.id;
        const line=el('div','ca-line ca-result-head');
        const route=el('div','ca-route');
        for(const [index,name] of item.tools.entries()){
            if(index)route.append(el('span','ca-route-arrow',' → '));
            route.append(el('span','',name));
        }
        const label=item.tools.join(' → ');
        const specific=item.title&&item.title!=='组合工具完成任务'&&item.title!==label;
        const heading=specific||!label?el('strong','ca-grow',item.title):route;
        const badge=el('span','ca-outcome',item.operation?'目标待验证':item.stage);
        badge.dataset.tone=item.stage==='已验证'?'ok':item.stage==='待修正'?'warn':'';
        if(item.operation)badge.title='步骤已核验 · 目标待验证';
        line.append(heading,badge);
        row.append(line);
        if(specific&&label)row.append(route);
        if(!shared)row.append(el('div','ca-lesson-rule',item.advice));

        const modes=[['auto','自动','根据执行和验收结果调整'],['prefer','优先参考','只在相关、可用且没有未解决失败时优先'],['pause','暂停复用','不再用于排序、组合和提醒，仍记录后续执行']];
        const current=modes.find(m=>m[0]===item.mode)||modes[0];
        const foot=el('div','ca-line ca-result-foot');
        const summary=el('span','ca-note',item.date+' · '+current[1]);
        summary.title='更新时间 · 复用方式 · 范围 '+item.scope;
        const detail=el('div','ca-proof');
        const toggle=button('详情',()=>show(detail.hidden),'ca-text-action ca-disclose');
        function show(open){
            detail.hidden=!open;
            toggle.textContent=open?'收起':'详情';
            toggle.setAttribute('aria-expanded',String(open));
        }
        show(expanded);
        foot.append(summary,button('查看过程',showProcess,'ca-text-action ca-trace'),toggle);
        const controls=el('div','ca-line ca-lesson-controls');
        controls.append(el('strong','','复用方式'),segments((label||item.title)+'的复用方式',modes,item.mode,change));
        detail.append(controls,el('div','ca-proof-rule',item.effect));
        if(item.operation)detail.append(el('div','','步骤已核验，目标待验证。'));
        if(item.reason)detail.append(el('div','','曾遇到的问题 · '+item.reason));
        if(item.evolution?.length)detail.append(el('div','','最近任务 · '+item.evolution.join(' → ')));
        const metrics=el('div','ca-proof-metrics');
        metrics.append(el('span','',item.method?'修正成功 '+item.recovered+' 次':'调用成功 '+item.success+'/'+item.calls),
            el('span','',(item.method?'方法验证 ':'验收通过 ')+item.verified+'/'+item.attempts+' 组'),
            el('span','','推荐后使用 '+item.reused+' 组'),el('span','','异常 '+item.failures+' 次'));
        metrics.title='范围 '+item.scope+' · 同一项目、工作目录和角色';
        detail.append(metrics);
        row.append(foot,detail);
        return row;
    }
    function lessonFilter(counts,stage,change){
        const stages=['已验证','待验证','待修正'];
        const total=stages.reduce((n,key)=>n+(counts[key]||0),0);
        const options=[{value:'',label:'全部状态 '+total},...stages.map(value=>({value,label:value+' '+(counts[value]||0)}))];
        const picker=makeSelect({key:'__lesson_stage',local:true,options},stage,'');
        const trigger=picker.querySelector('.select');
        trigger.setAttribute('aria-label','近 30 天，筛选验收状态，'+trigger.textContent);
        trigger.title='近 30 天 · '+trigger.textContent;
        picker.querySelector('.menu').setAttribute('aria-label','近 30 天的验收状态');
        picker.addEventListener('pick',event=>{if(stage!==event.detail)change(event.detail)});
        return picker;
    }
    function readHistory(host,request){
        const view=request.view||'results';
        const stage=request.stage??'';
        const methods=request.methods??(view==='results');
        const label={results:'学习成果',process:'学习过程',records:'执行记录'};
        const lesson=view==='results'?undefined:request.lesson;
        host.querySelector('.ca-history-period .select[aria-expanded=true]')?.click();
        const id=String(Number(host.dataset.request||0)+1);
        host.dataset.request=id;
        host.setAttribute('aria-busy','true');
        if(!host.childElementCount)host.textContent='正在读取…';
        bridge.detail('learning',JSON.stringify({...request,view,stage,methods}),raw=>{
            if(!root.contains(host)||id!==host.dataset.request)return;
            host.setAttribute('aria-busy','false');
            const result=read(raw),page=result.page||1;
            const scroll=(request.mode||request.trace)?main.scrollTop:0;
            if(!scroll)main.scrollTop=0;
            const go=(next=page)=>readHistory(host,{view,stage,methods,lesson,group:request.group,page:next});
            const expanded=new Set();
            if(view==='results'){
                for(const row of host.querySelectorAll('.ca-result')){
                    if(!row.querySelector('.ca-proof').hidden)expanded.add(row.dataset.lesson);
                }
            }
            host.textContent='';
            const heading=el('div','ca-history-tabs');
            for(const [key,text] of Object.entries(label)){
                const link=button(text,()=>{
                    if(key!==view)readHistory(host,{view:key,page:1});
                },'ca-tab');
                link.setAttribute('aria-pressed',String(key===view));
                heading.append(link);
            }
            heading.append(button('刷新',()=>go(),'ca-text-action ca-refresh'));
            host.append(heading);
            if(result.error){host.append(el('div','ca-warning',result.error));return}
            const meta=el('div','ca-line ca-history-filters');
            const units={results:'条经验',process:'组过程',records:'次调用'};
            if(view==='results'){
                const types=segments('成果类型',[['tasks','任务方法','从操作和验证中归纳的解决步骤'],['tools','工具经验','单项工具和检索组合']],
                    methods?'tasks':'tools',type=>readHistory(host,{view,methods:type==='tasks',page:1}));
                const filter=el('div','ca-history-period');
                filter.title='近 30 天';
                filter.append(el('span','ca-note','近 30 天'),lessonFilter(result.counts||{},stage,
                    s=>readHistory(host,{view,stage:s,methods,page:1})));
                meta.append(types,filter);
            }else{
                meta.append(el('span','ca-note ca-grow','本机近 30 天 · '+result.total+' '+units[view]));
            }
            if(lesson||request.group)meta.append(button('返回学习成果',()=>readHistory(host,{view:'results',stage,methods,page:1}),'ca-text-action ca-trace'));
            host.append(meta);
            if(!result.rows.length){
                const empty={records:'暂无执行记录。',process:'暂无参与学习的操作。辅助调用可在执行记录中查看。'};
                const message=stage==='已验证'?'暂无通过整体验收的经验。工具调用成功后，还需要核对任务结果和最终交付。':'暂无'+stage+'的经验。';
                const taskEmpty=methods&&!stage?'还没有可归纳的步骤。搜索后读取命中文件、修改后回读或修复后复测都能积累方法。':message;
                host.append(el('div','ca-note ca-history-empty',empty[view]||taskEmpty));
                return;
            }
            if(view==='results'){
                // 仅本页全部待修正且建议逐字相同时合并，保留各条独立的过程和复用设置。
                const advice=result.rows[0].advice;
                const shared=advice&&result.rows.length>1&&result.rows.every(it=>it.stage==='待修正'&&it.advice===advice);
                if(shared)host.append(el('div','ca-common-advice',advice));
                for(const item of result.rows){
                    host.append(lessonRow(item,expanded.has(item.id),shared,
                        mode=>readHistory(host,{view,stage,methods,page,lesson:item.id,mode}),
                        ()=>readHistory(host,{view:'process',stage,methods,lesson:item.id,page:1})));
                }
            }else if(view==='process'){
                for(const item of result.rows){
                    const card=el('div','ca-lesson'),line=el('div','ca-line');
                    line.append(el('strong','ca-grow',item.title),el('span','ca-note',item.time));
                    card.append(line);
                    item.steps.forEach((step,i)=>{
                        const part=el('div','ca-step');
                        const text=el('div','ca-grow');
                        text.append(el('div','',step.action+' '+step.name),
                            el('div','ca-note',(step.criterion?step.criterion+' · ':'')+step.result));
                        part.dataset.failed=String(step.failed);
                        part.append(el('span','ca-step-number',String(i+1)),text);
                        card.append(part);
                    });
                    card.append(button('查看执行记录',()=>readHistory(host,{view:'records',stage,methods,lesson,page:1,group:item.trace})));
                    host.append(card);
                }
            }else{
                host.append(el('div','ca-note','排除后，同组调用和组合不再参与学习。可随时恢复。'));
                for(const item of result.rows){
                    const row=el('div','ca-line ca-record'),copy=el('div','ca-grow');
                    row.dataset.excluded=String(item.excluded);
                    const info=[item.time,item.origin,item.auxiliary?'辅助操作':'',item.criterion].filter(Boolean).join(' · ');
                    copy.append(el('div','ca-note',info),el('strong','',item.name));
                    if(item.chain.length)copy.append(el('div','ca-note','组合  '+item.chain.join(' → ')));
                    copy.append(el('div','ca-note',(item.excluded?'已排除 · ':'')+item.status));
                    row.append(copy);
                    if(item.trace){
                        const toggle=button(item.excluded?'恢复':'排除此组',()=>readHistory(host,{
                            view,stage,methods,page,lesson,group:request.group,trace:item.trace,exclude:!item.excluded
                        }));
                        toggle.title='范围 '+item.scope+' · 组 '+item.trace.slice(0,8);
                        row.append(toggle);
                    }
                    host.append(row);
                }
            }
            if(page>1||result.more){
                const pager=el('div','ca-line');
                const prev=button('上一页',()=>go(page-1));
                const next=button('下一页',()=>go(page+1));
                prev.disabled=page<=1;next.disabled=!result.more;
                pager.append(prev,el('span','ca-note','第 '+page+' 页'),next);host.append(pager);
            }
            if(scroll)main.scrollTop=scroll;
        });
    }
    function tokenText(info){
        if(Number.isFinite(info.tokens))return '~'+info.tokens.toLocaleString('en-US')+' tokens';
        return (info.summary||'').match(/~[\d,]+\s+tokens/i)?.[0]||'';
    }
    function active(it,g){
        if(tab==='lsp')return it.tone==='ok';
        if(tab==='mcp')return it.mode!=='off';
        return g.available!==false && g.checked!==false && (state.values[it.key]??it.checked)===true;
    }
    const loadingLabels={direct:'常驻',deferred:'按需',team:'团队'};
    function accepts(it,g){
        if(filter==='全部')return true;
        if(filter==='已关闭')return !active(it,g);
        return active(it,g)&&(filter==='已启用'||loadingLabels[it.loading]===filter);
    }
    function toolStatus(it,g){
        if(!it.loadingNode)return;
        it.loadingNode.hidden=!active(it,g);
        it.loadingNode.textContent=loadingLabels[it.loading];
        it.loadingNode.dataset.kind=it.loading;
        it.loadingNode.title=it.loading==='team'?'仅在团队中可用':it.loading==='direct'?
            (it.pinned?'已固定，新对话直接加载':'默认主对话直接加载'):'助手需要时会搜索并调用';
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
        meter.textContent=narrow?(on+'/'+total+detail):(`${{lsp:'运行中',skills:'常用'}[tab]||'已启用'} ${on}/${total}`+detail);
        meter.title=({skills:'已启用技能简介的提示词估算',lsp:'按语言服务器运行状态筛选，未安装的服务归入未运行'})[tab]||'当前分类总数';
    }
    function filters(){
        const bar=el('div','ca-filter'),choices=el('div','ca-choices');
        const byLoading=tab==='tools'&&data.loading?.mode==='auto'&&data.loading.ready;
        const labels=tab==='mcp'?[]:byLoading?['全部','常驻','按需','已关闭']:['全部','已启用','已关闭'];
        if(labels.length&&!labels.includes(filter))filter='全部';
        for(const label of labels){
            const text=tab==='lsp'?({'已启用':'运行中','已关闭':'未运行'}[label]||label):
                tab==='skills'?({'已启用':'常用','已关闭':'其他'}[label]||label):label;
            const b=button(text,()=>{filter=label;opened=false;selected='';lastSelByTab[tab]='';draw(true)});
            b.classList.toggle('selected',label===filter);b.setAttribute('aria-pressed',String(label===filter));
            choices.append(b);
        }
        if(labels.length)bar.append(choices);
        if(tab==='mcp')bar.classList.add('ca-connections');
        for(const row of data.rows||[]){
            const key=row.global_key||(row.type==='switch'?row.key:null);
            if(key){
                const label=row.global_label||row.title;
                const option=el('div','ca-option');option.title=row.desc||label;
                option.append(el('span','ca-note',label),toggle({key,label,checked:state.values[key]}));
                bar.append(option);
            }
            if(row.add_action)bar.append(actionButton({label:row.add_label||'添加',action:row.add_action,hint:row.add_label||'添加'}));
        }
        if(tab==='mcp'||tab==='skills'){
            const imp=button('',()=>openImport(tab),'ca-btn ca-importbtn');
            imp.textContent='导入';
            imp.title='从其他 agent 导入';
            bar.append(imp);
        }
        if(tab!=='mcp'&&tab!=='tools')bar.append(el('span','ca-meter'));
        main.append(bar);updateMeter();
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
        if(it.failureNode)it.failureNode.hidden=tone!=='danger'||it.mode==='off';
        if(it.statusNode){it.statusNode.textContent=text;it.statusNode.dataset.tone=tone;it.statusNode.hidden=text==='已关闭'||text==='待调用'}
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
        const btn=button(a.label,()=>{
            const act=a.action||'';
            if(act==='hook:add'){openHookEditorOverlay('');return}
            if(/^hook:edit:/.test(act)){openHookEditorOverlay(act.slice('hook:edit:'.length));return}
            if(act)bridge.invoke(act);
        },cls);
        btn.title=a.hint||a.label;btn.disabled=!!a.disabled||!a.action;
        btn.classList.toggle('danger',!!a.danger);return btn;
    }
    function showActions(detail,it){
        const actions=el('div','ca-line ca-actions');
        for(const action of it.actions||[])actions.append(actionButton(action));
        if(actions.childElementCount)detail.append(actions);
    }
    function serverTools(it){
        const host=it.toolNode;
        if(!host)return;
        host.textContent='';
        if(!it.tools?.length)return;
        const body=el('div','ca-tool-names');
        body.hidden=true;
        const more=button(it.tools.length+' 个工具',()=>{
            body.hidden=!body.hidden;
            more.setAttribute('aria-expanded',String(!body.hidden));
        },'ca-show-tools');
        more.setAttribute('aria-expanded','false');
        for(const name of it.tools)body.append(el('code','',name.split('__').slice(2).join('__')||name));
        host.append(more,body);
    }
    window.__setCapabilityTools=entries=>{
        for(const [name,tools] of entries){
            const it=server(name);
            if(!it||JSON.stringify(it.tools)===JSON.stringify(tools))continue;
            it.tools=tools;it.search=[name,it.desc,...tools].join(' ');
            if(!tools.length)window.__setMcpTokens(name,'');
            serverTools(it);
        }
    };
    // 每次只展开一个服务，凭据、命令和管理操作收在行内。
    function serverRow(it){
        const row=el('div','ca-server'),body=el('div','ca-server-body');
        const head=button('',()=>{
            const open=body.hidden;
            for(const other of main.querySelectorAll('.ca-server-head[aria-expanded=true]')){
                other.setAttribute('aria-expanded','false');other.nextElementSibling.hidden=true;
            }
            expandedServer=open?it.name:'';
            body.hidden=!open;head.setAttribute('aria-expanded',String(open));
        },'ca-server-head');
        body.hidden=expandedServer!==it.name;
        head.setAttribute('aria-expanded',String(!body.hidden));
        if(it.icon){const img=el('img','mcp-icon');img.src=it.icon;img.alt='';head.append(img)}
        const title=el('span','ca-grow');title.append(el('strong','',it.name));
        it.statusNode=el('span','ca-status',it.badge);it.statusNode.dataset.tone=it.tone;
        it.tokenNode=el('span','ca-note',it.tokens);
        const modes=[
            ['auto','按需连接','助手用到时才连接，用完可断开。'],
            ['always','始终连接','打开应用时自动连接。'],
            ['off','关闭','助手无法连接此服务。']
        ];
        const current=el('span','ca-mode'),description=el('div','ca-note ca-mode-note');
        it.failureNode=el('div','ca-warning','请检查授权和服务配置，修复后告诉助手重试。');
        function explain(value){
            const [,label,hint]=modes.find(([key])=>key===value);
            current.textContent=label;description.textContent=hint;
            it.failureNode.hidden=it.tone!=='danger'||value==='off';
        }
        explain(it.mode);
        const mode=segments(it.name+' 连接方式',modes,it.mode,value=>{
            it.mode=value;it.checked=value==='always';state.values[it.key]=it.checked;
            explain(value);bridge.setValue('mcp_mode:'+it.name,value);
        });
        it.statusNode.hidden=it.badge==='已关闭'||it.badge==='待调用';
        title.append(it.statusNode);head.append(title,current,el('span','ca-arrow'));
        row.append(head,body);body.append(mode,description,it.failureNode);
        if(it.desc){const desc=el('div','ca-note ca-endpoint',it.desc);desc.title=it.desc;body.append(desc)}
        it.toolNode=el('div','ca-tool-list');body.append(it.toolNode);serverTools(it);
        const actions=el('div','ca-line ca-actions');actions.append(it.tokenNode);
        it.tokenNode.title='已发现的全部工具定义大小，不代表每轮实际用量';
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
            body.append(line);
        }
        body.append(actions);return row;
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
        if(!keyword)loadingBar(data.tools?.loading);
        const wall=el('div','ca-wall'); main.append(wall);
        for(const [name,hint] of Object.entries(hints)){
            const page=data[name]||{}, items=page.items||[], count=items.filter(i=>i.active).length;
            const found=items.filter(it=>match(it,keyword));
            if(keyword&&!found.length&&!tabs[name].toLowerCase().includes(keyword))continue;
            const tile=button('',()=>load(name,false,keyword&&found.length?keyword:''),'ca-tile');
            const title=el('div','ca-grow');
            const preview=keyword&&found.length?found.slice(0,3).map(i=>i.label).join(' · '):hint;
            title.append(el('strong','',tabs[name]),el('div','ca-note',preview));
            const summary=keyword&&found.length?found.length+' 项匹配':!items.length?'暂无':(name==='lsp'?'运行中 ':'已启用 ')+count;
            const countText=name==='skills'?summary.replace('已启用','常用'):summary;
            tile.append(title,el('span','ca-number',page.error?'加载失败，点击重试':countText),el('span','ca-arrow'));
            if(page.unknown)tile.title=page.unknown+' 组暂无明细，未计入数量';
            wall.append(tile);
        }
        if(!keyword||'能力学习 学习成果 学习过程 执行记录'.includes(keyword)){
            const tile=button('',openLearning,'ca-tile');
            const label=el('div','ca-grow');
            label.append(el('strong','','能力学习'),el('div','ca-note','查看学习成果、调整经验和追溯执行记录'));
            tile.append(label,el('span','ca-arrow'));
            wall.append(tile);
        }
        if(!wall.childElementCount)wall.append(el('p','ca-note','没有匹配的能力'));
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

        let activeReadKey='', detailBagFreeze=false;

        // 每次只变更前后两行。条目 key 可能含引号等字符，不拼 CSS 选择器。
        const buttons=new Map();
        let marked=null;
        function mark(button, expanded){
            if(marked && marked!==button){
                marked.classList.remove('selected','infocus');
                marked.setAttribute('aria-expanded','false');
                if(hooks)marked.closest('.ca-hook')?.classList.remove('is-sel');
            }
            marked=button;
            if(!button)return;
            button.classList.add('selected','infocus');
            button.setAttribute('aria-expanded',String(expanded));
            if(hooks)button.closest('.ca-hook')?.classList.add('is-sel');
        }
        function writeDetailPos(keepPos){
            // 记录真正的 dbody 滚动位置（即便它还没完全伸展，记录我们也要的只是最后读到的那个值）
            if(activeReadKey) detailPosBag[activeReadKey]=keepPos;
        }
        // 连续滚动每帧只记录一次，惯性结束再补一次。旧详情不能覆盖新条目的阅读位置。
        const listTab=tab;
        function trackScroll(node, isDetail){
            let frame=0, tail=0;
            function capture(){
                const key=activeReadKey;
                if(frame)return;
                frame=requestAnimationFrame(()=>{
                    frame=0;
                    if(!node.isConnected||tab!==listTab||!isShownEl(node))return;
                    if(!isDetail)listPosBag[listTab]=node.scrollTop;
                    else if(key && key===activeReadKey && !detailBagFreeze){
                        detailPos=node.scrollTop;
                        writeDetailPos(detailPos);
                    }
                });
            }
            node.addEventListener('wheel',()=>{
                const key=activeReadKey;
                capture();
                clearTimeout(tail);
                tail=setTimeout(()=>{if(!isDetail||key===activeReadKey)capture()},120);
            },{passive:true});
            node.addEventListener('keydown',e=>{
                if(['ArrowUp','ArrowDown','PageUp','PageDown','Home','End',' '].includes(e.key))capture();
            });
        }
        trackScroll(list,false);
        trackScroll(dbody,true);
        closeDetail=()=>{
            ++docRequest;
            if(activeReadKey && !detailBagFreeze) writeDetailPos(dbody.scrollTop);
            detailBagFreeze=true;
            // 1. 记录当前详情阅读位置；若从列表按钮触发时该列正可见也先同步列表位置
            if(list.isConnected && isShownEl(list)) listPosBag[tab]=list.scrollTop;
            const lastK=activeReadKey||lastSelByTab[tab]||'';
            if(lastK) lastSelByTab[tab]=lastK;
            const memoListTop=listPosBag[tab]||0;

            opened=false;
            detailPos=0;
            split.classList.remove('opened','detail-view');
            root.classList.remove('reading');
            if(skillCleanup){skillCleanup();skillCleanup=null}
            detail.onfocusout=null;
            dtitle.textContent='';dtitle.title='';dright.textContent='';
            dbody.textContent='';dbody.className='ca-dbody is-placeholder';dbody.scrollTop=0;
            activeReadKey='';
            mark(buttons.get(lastK),false);

            // 列表重新成为渲染态后立刻写回记忆中的位置（也就是滚轮在原页面停下的位置）
            list.scrollTop=memoListTop;
            listPosBag[tab]=memoListTop;
            requestAnimationFrame(() => {
                if(!list.isConnected||opened||listPosBag[tab]!==memoListTop)return;
                list.scrollTop=memoListTop;
                listPosBag[tab]=list.scrollTop;
            });
            detailBagFreeze=false;
        };

        // 完整列表已挂载时按行筛选，直接搜索进入的局部列表仍按需创建。
        const searchable=!servers && !keyword && filter==='全部' && data.groups.every(g=>g.items.length);
        const sections=[];
        let excludedMatches=0;
        for(const g of data.groups||[]){
            const off=g.available===false||g.checked===false;
            const terms=keyword?keyword.split(/\s+/).filter(w=>!match(g,w)):[];
            const items=g.items.filter(it=>{
                if(!terms.every(w=>match(it,w)))return false;
                if(accepts(it,g))return true;
                if(keyword)excludedMatches++;
                return false;
            });
            if(!items.length&&(data.rows||g.items.length||!match(g,keyword)||filter!=='全部'))continue;

            const head=el('div','ca-line ca-group'),caption=el('div','ca-grow');
            const gTitle = hooks && g.badge ? g.badge : g.label;
            const gSub  = hooks && g.badge ? (g.key+' · '+items.length+' 项')
                        : (g.available===false?'插件不可用':off?'组已停用 · 保留单项设置':`${items.length} 项`);
            caption.append(el('strong','',gTitle));
            if(off||tab!=='tools')caption.append(el('div','ca-note',gSub));
            head.append(caption);
            if(!servers)list.append(head);
            const rows=[];
            if(searchable)sections.push({g,head,rows,subtitle:caption.querySelector('.ca-note'),off});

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

                function activate(fromRefresh=false, explicitPos){
                    // 防抖：仅在渲染态更新旧详情 reading position；切换条目前保存旧详情当前位置
                    if(activeReadKey && isShownEl(dbody)){
                        detailPosBag[activeReadKey]=dbody.scrollTop;
                    }
                    // 列表位置不要在点击详情瞬间被偷改：保存内存快照，绝不调 rowBtn.scrollIntoView
                    if(isShownEl(list)) listPosBag[tab]=list.scrollTop;

                    const posExplicit=(explicitPos!==undefined && explicitPos!==null);
                    const targetPos = posExplicit ? explicitPos : (detailPosBag[it.key]||0);
                    const prevKey=selected;
                    if(prevKey!==it.key){docPath='';raw=false}

                    selected=it.key;
                    activeReadKey=it.key;
                    lastSelByTab[tab]=it.key;
                    opened=true;
                    split.classList.add('opened');
                    split.classList.toggle('detail-view',narrow);
                    mark(rowBtn,true);

                    detailBagFreeze=true;
                    show(it,g,targetPos);
                    writeVisualBodyPos(it.key, targetPos);
                    // 详情渲染完毕后列表仍维持原来位置（窄屏列表隐藏则将位置持久保存在 listPosBag，宽屏同时可见直接写入）
                    if(isShownEl(list) && !narrow) list.scrollTop=listPosSet(listPosBag[tab]);
                }
                function listPosSet(v){return Number(v)||0}
                function writeVisualBodyPos(keyTop, topVal){
                    activeReadKey=keyTop;
                    const apply = () => {
                        if(activeReadKey===keyTop && dbody.isConnected && isShownEl(dbody)){
                            dbody.scrollTop=topVal||0;
                            detailPosBag[keyTop]=topVal||0;
                        }
                    };
                    apply();
                    detailBagFreeze=false;
                    requestAnimationFrame(apply);
                }
                const rowBtn=button('',()=>activate(false),'ca-name ca-grow');
                buttons.set(it.key,rowBtn);
                rowBtn._activate=activate;
                rowBtn.setAttribute('data-item-k',it.key);
                rowBtn.setAttribute('aria-expanded','false');
                rowBtn.append(el('span','ca-chev'),el('strong','',it.label));
                if(tab!=='tools'&&it.id&&it.id!==it.label){
                    rowBtn.append(el('div','ca-note ca-idnote',it.id));
                }
                rowBtn.title=it.label||'';

                if(tab==='lsp'){
                    it.statusNode=el('span','ca-status',it.badge||'');
                    it.statusNode.dataset.tone=it.tone;
                    const meta=el('div','ca-line ca-meta');meta.append(it.statusNode);
                    rowBtn.append(meta);
                }
                line.append(rowBtn);
                if(tab==='tools'&&it.loading){
                    it.loadingNode=el('span','ca-tool-status');
                    toolStatus(it,g);line.append(it.loadingNode);
                }
                let sw=null;
                if(it.switch!==false){
                    sw=toggle(it,off,()=>{
                        it.checked=state.values[it.key];
                        toolStatus(it,g);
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
                if(searchable)rows.push({it,host:card||line,rowBtn});
                if(!first)first=rowBtn;
                if(selected===it.key)chosen=rowBtn;
            }
        }

        if(searchable && first){
            let empty;
            filterList=keyword=>{
                const words=keyword.split(/\s+/).filter(Boolean);
                let pick;
                for(const {g,head,rows,subtitle,off} of sections){
                    const terms=words.filter(w=>!match(g,w));
                    let count=0;
                    for(const row of rows){
                        const {it,host,rowBtn}=row;
                        if(terms.length)row.index??=searchText(it);
                        const show=terms.every(w=>row.index.includes(w));
                        if(host.hidden===show)host.hidden=!show;
                        if(show){count++;pick??=rowBtn}
                    }
                    const hidden=count===0;
                    if(head.hidden!==hidden)head.hidden=hidden;
                    if(count&&subtitle&&(hooks||!off)){
                        const text=(hooks&&g.badge?g.key+' · ':'')+count+' 项';
                        if(subtitle.textContent!==text)subtitle.textContent=text;
                    }
                }
                split.classList.remove('opened','detail-view');
                activeReadKey='';
                if(!pick&&!empty){
                    empty=el('div','ca-empty-text');
                    empty.append(el('p','ca-note','没有匹配的条目'),button('显示全部',()=>{q.value='';q.oninput()}));
                    list.append(empty);
                }
                if(empty)empty.hidden=!!pick;
                list.scrollTop=0;
                if(pick&&!narrow&&tab!=='skills'){
                    pick._activate(true,detailPosBag[pick.getAttribute('data-item-k')]||0);
                }else{
                    mark(null,false);
                    clearDetail(pick?'':'没有匹配的条目');
                }
            };
        }

        function renderStandardHead(it,g){
            dtitle.textContent=it.label;
            dtitle.title=it.label;
            dright.textContent='';
            if(it.switch!==false){
                const groupOff=g.available===false||g.checked===false;
                const box=toggle(it,groupOff,()=>{
                    it.checked=state.values[it.key];
                    toolStatus(it,g);
                    if(!accepts(it,g))draw();
                });
                box.classList.add('ca-dswitch');
                box.setAttribute('aria-label',it.label);
                box.title=g.checked===false?'请先启用分组':'启用 / 关闭';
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
            if(tab==='tools'&&it.loading&&(it.pinned||it.loading==='deferred')){
                const pin=button(it.pinned?'取消固定':'设为常驻',()=>{
                    pin.disabled=true;
                    bridge.setValue('pin_tool:'+it.id,String(!it.pinned));
                },'ca-btn ca-dbtn');
                pin.title='更改在新对话生效，具体可用范围取决于助手和角色';crumbs.append(pin);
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
            renderDangerSection(dbody,it);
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

            // 执行内容置顶：点开详情先看到脚本，元信息（事件/类型/匹配条件）放下面
            const execCard=el('section','ca-exec ca-exec-top');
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
            if(!list.childElementCount){
                const empty=el('div','ca-empty-text');
                if(excludedMatches){
                    empty.append(el('p','ca-note',`当前筛选隐藏了 ${excludedMatches} 个匹配项`),
                        button('显示匹配项',()=>{filter='全部';q.oninput();q.focus()}));
                }else{
                    const initialHints={
                        mcp:'还没有服务，可添加或导入。',
                        hooks:'还没有钩子。点击上方「添加」，设置何时自动执行操作。',
                        skills:'还没有技能。点击上方「导入」，从本机选择技能。',
                        lsp:'暂无语言服务。可在插件市场查找对应语言的 LSP 插件。'
                    };
                    const initial=!keyword&&filter==='全部';
                    empty.append(el('p','ca-note',initial?(initialHints[tab]||'暂无'+tabs[tab]):'没有匹配的条目'));
                    if(keyword||filter!=='全部')empty.append(button('显示全部',()=>{filter='全部';q.value='';q.oninput();q.focus()}));
                }
                list.append(empty);
            }
            selected='';lastSelByTab[tab]='';
            clearDetail('');
            return;
        }

        // 分流了两种重绘去向：
        // opened=true（详情内部开关、保存后跳转等）→ 显示当前选中详情并恢复位置；
        // opened=false（点返回后回到列表、首次进列表等）→ 只画列表不高亮滚动跳详情。
        if(opened||(!narrow&&tab!=='skills')){
            const targetChosen=chosen||buttons.get(lastSelByTab[tab]);
            const pick=targetChosen||first;
            const tKey=pick.getAttribute('data-item-k');
            pick._activate(true, detailPosBag[tKey]||0);
        }else{
            selected=lastSelByTab[tab]||selected||'';
            lastSelByTab[tab]=selected;
            if(skillCleanup){skillCleanup();skillCleanup=null}
            detail.onfocusout=null;
            dtitle.textContent='';dtitle.title='';dright.textContent='';
            dbody.textContent='';dbody.className='ca-dbody is-placeholder';dbody.scrollTop=0;
            mark(buttons.get(selected),false);
        }
    }

    // ── Hook 编辑/新增覆盖层（替代已在 9c5545ce8 删除的 Qt HookEditCard） ─────────
    let hookEditorOverlay = null;
    const pendingDrafts=[];

    window.openHookForm = id => openHookEditorOverlay(String(id || ''));
    window.openCapabilityAndEditHooks = function(id,draft){
        if(draft&&hookEditorOverlay){pendingDrafts.push([id,draft]);return}
        openHookEditorOverlay(String(id || ''),draft);
    };

    function openHookEditorOverlay(hookId,draft=null){
        closeHookEditorOverlay(true);
        hookId = String(hookId || '');

        // 如果当前不在 hooks 页，先切进 hooks 页，表单覆盖层直接在当前 root 顶层显示（不依赖列表异步回调）
        if(tab !== 'hooks' && data)
            switchHookTabSilence();

        const overlay = el('div', 'ca-he-overlay');
        overlay.setAttribute('role', 'dialog');
        overlay.setAttribute('aria-modal', 'true');
        overlay.setAttribute('aria-label', hookId ? '编辑 Hook' : '添加 Hook');

        const head = el('div', 'ca-he-head');
        const cancelBtn = button('‹ 取消', () => closeHookEditorOverlay(), 'ca-btn ca-he-back');
        cancelBtn.title = '放弃修改并返回（Esc）';
        const title = el('strong', 'ca-he-title', hookId ? '编辑 Hook' : '添加 Hook');
        if(draft)title.textContent='检查 AI 钩子草稿';
        title.title = title.textContent;
        const actions = el('div', 'ca-he-actions');
        const saveTop = button('保存', () => saveHookFormData(), 'ca-btn ca-save-primary ca-he-save');
        saveTop.setAttribute('data-save-top', '1');
        saveTop.disabled = true;
        saveTop.title = '保存并立即生效（Ctrl/⌘ + Enter）';
        actions.appendChild(saveTop);
        head.append(cancelBtn, title, actions);

        const body = el('div', 'ca-he-body');
        overlay.append(head, body);
        root.appendChild(overlay);

        // 键盘拦截放在捕获阶段：Esc 先尝试关下拉、否则关覆盖层；⌘/Ctrl+Enter 保存
        const keyGuard = e => {
            if(!hookEditorOverlay) return;
            const openMenu = overlay.querySelector('.menu:not([hidden])');
            if(e.key === 'Escape'){
                if(openMenu) return;
                e.preventDefault(); e.stopPropagation();
                closeHookEditorOverlay();
            }else if(e.key === 'Enter' && (e.metaKey || e.ctrlKey)){
                e.preventDefault(); e.stopPropagation();
                saveHookFormData();
            }
        };
        document.addEventListener('keydown', keyGuard, true);

        const st = {id: hookId, model: null, saving: false, overlay, body, saveTop, keyGuard};
        hookEditorOverlay = st;
        body.appendChild(el('p', 'ca-note ca-ov-pad', '正在读取配置…'));

        bridge.detail('hook_form', JSON.stringify({mode: 'load', id: hookId}), res => {
            if(hookEditorOverlay !== st) return;
            const form=read(res);
            if(draft&&form.ok)Object.assign(form,draft);
            paintHookEditorForm(form);
        });
    }

    function switchHookTabSilence(){
        // 切到钩子 tab 更新背景视觉但不打断刚准备打开的抽屉：直接复用标准 load 后关闭前不弹重复窗
        load('hooks');
    }

    function closeHookEditorOverlay(force){
        const st = hookEditorOverlay;
        if(!st) return;
        if(st.saving && !force) return;
        hookEditorOverlay = null;
        document.removeEventListener('keydown', st.keyGuard, true);
        if(st.overlay && st.overlay.parentNode) st.overlay.parentNode.removeChild(st.overlay);
        if(pendingDrafts.length)setTimeout(()=>{
            if(!hookEditorOverlay&&pendingDrafts.length)openHookEditorOverlay(...pendingDrafts.shift());
        },0);
    }

    function makeHookFormSelect(options, value, onChange, ariaLabel){
        const w = makeSelect({
            type: 'select',
            key: '__hook_form_' + Math.random().toString(36).slice(2, 8),
            options: options || [], local: true
        }, String(value || ''), '');
        w.setAttribute('aria-label', ariaLabel || '');
        w.addEventListener('pick', e => onChange(e.detail));
        const menu = w.querySelector('.menu');
        if(menu){menu.style.maxHeight = '240px'; menu.style.overflowY = 'auto'}
        return w;
    }

    function moveSwitchAttr(scope, dataKey, listenFn, labelText){
        const sw = makeSwitch({key:'', label:labelText||''}, true, '');
        sw.removeAttribute('data-key');
        if(dataKey) sw.setAttribute('data-hook-ctl', dataKey);
        sw.addEventListener('click', listenFn);
        return sw;
    }

    function setSwitchState(sw, on){
        sw.setAttribute('aria-checked', on ? 'true' : 'false');
    }

    function isSwitchOn(sw){
        return sw.getAttribute('aria-checked') === 'true';
    }

    const HOOK_TYPE_OPTIONS = [
        ['command', 'Shell 命令'],
        ['prompt', '提示词'],
        ['python', 'Python 脚本'],
        ['http', 'HTTP 请求'],
    ];
    const HOOK_MATCH_FALLBACK_TOOLS = ['Bash','Edit','Write','MultiEdit','Read','Glob','Grep','WebSearch','WebFetch'];

    // 匹配条件候选按事件语义区分：工具名 / 会话状态 / 停止原因 / 角色 / 插件变更动作
    function hookMatcherPresets(event, toolNames){
        const ev = String(event || '');
        if(ev === 'PreToolUse' || ev === 'PostToolUse'){
            const names = ((toolNames && toolNames.length) ? toolNames : HOOK_MATCH_FALLBACK_TOOLS).slice();
            const common = HOOK_MATCH_FALLBACK_TOOLS;
            names.sort((a, b) => {
                const ra = common.indexOf(a) < 0 ? 999 : common.indexOf(a);
                const rb = common.indexOf(b) < 0 ? 999 : common.indexOf(b);
                if(ra !== rb) return ra - rb;
                return a < b ? -1 : (a > b ? 1 : 0);
            });
            return {
                hint: '匹配工具名，可多选，选中项自动用 | 连接；留空匹配所有工具',
                options: names.map(v => ({value: v, label: v})),
            };
        }
        const fixed = {
            SessionStart: ['匹配会话启动来源，留空不限制。“团队成员”需单独使用。', [
                ['startup', '新会话'], ['resume', '恢复'], ['clear', '清空'], ['compact', '压缩'], ['#team_member', '团队成员'],
            ]],
            Stop: ['匹配停止原因，留空不限制。“团队成员”需单独使用。', [
                ['completed', '正常完成'], ['cancelled', '用户取消'], ['error', '异常'], ['#team_member', '团队成员'],
            ]],
            BuildSystemPrompt: ['匹配智能体角色，留空不限制', [
                ['primary', '主智能体'], ['subagent', '子智能体'],
            ]],
            PluginChanged: ['匹配插件 / MCP 变更动作，留空不限制', [
                ['installed', '安装'], ['updated', '更新'], ['uninstalled', '卸载'], ['enabled', '启用'], ['disabled', '禁用'],
                ['mcp_added', '新增 MCP'], ['mcp_removed', '移除 MCP'], ['mcp_updated', '更新 MCP'],
                ['mcp_connected', 'MCP 连接'], ['mcp_disconnected', 'MCP 断开'], ['mcp_failed', 'MCP 失败'],
                ['tools_added', '工具新增'], ['tools_removed', '工具移除'], ['tools_updated', '工具变更'],
            ]],
        };
        const spec = fixed[ev];
        if(spec){
            return {hint: spec[0], options: spec[1].map(([value, label]) => ({value: value, label: label}))};
        }
        return {hint: '按用户消息 / 回复内容做正则匹配；留空则每次触发都执行', options: []};
    }

    function makeHookMatcherField(initialMatcher, info, onChange){
        const wrap = el('div', 'ca-he-match');
        const chipsWrap = el('div', 'ca-he-chips');
        const customInput = el('input', 'input ca-he-input ca-he-mono');
        customInput.type = 'text'; customInput.spellcheck = false;
        customInput.setAttribute('aria-label', '自定义匹配条件（正则）');
        const hintEl = el('div', 'ca-he-hint');
        const preset = {options: [], hint: ''};
        const state = {selected: [], rest: '', raw: String(initialMatcher || '')};

        function splitMatcher(raw, options){
            const lower = new Map(options.map(o => [String(o.value).toLowerCase(), o.value]));
            const picked = [], rest = [];
            for(const part of String(raw || '').split('|').map(s => s.trim()).filter(Boolean)){
                const hit = lower.get(part.toLowerCase());
                if(hit === undefined){ rest.push(part); }
                else if(picked.indexOf(hit) < 0){ picked.push(hit); }
            }
            return {picked: picked, rest: rest.join('|')};
        }
        function combined(){
            const extra = state.rest.trim().replace(/^\|+|\|+$/g, '');
            return state.selected.concat(extra ? [extra] : []).join('|');
        }
        function sync(){ onChange(combined()); }
        function paintChips(){
            chipsWrap.textContent = '';
            chipsWrap.hidden = !preset.options.length;
            for(const opt of preset.options){
                const on = state.selected.indexOf(opt.value) >= 0;
                const chip = button(opt.label, () => {
                    // #team_member 只有单独使用才匹配团队成员，不能与 state / reason 拼接。
                    if (on) {
                        state.selected = state.selected.filter(v => v !== opt.value);
                    } else if (opt.value === '#team_member') {
                        state.selected = [opt.value];
                        state.rest = customInput.value = '';
                    } else {
                        state.selected = state.selected.filter(v => v !== '#team_member').concat(opt.value);
                    }
                    paintChips(); sync();
                }, 'ca-he-chip' + (on ? ' selected' : ''));
                chip.title = opt.value;
                chip.setAttribute('aria-pressed', String(on));
                chipsWrap.appendChild(chip);
            }
        }
        function setCustomPlaceholder(text){
            customInput.placeholder = text;
            // enhanceHint 把原生 placeholder 换成了叠层 .field-hint 并移除了原属性；
            // 之后再写 placeholder 会保留旧叠层文案，两行字叠在一起。
            if(customInput.dataset.hintReady === '1'){
                const hint = customInput.parentNode && customInput.parentNode.querySelector('.field-hint');
                if(hint) hint.textContent = text;
                customInput.removeAttribute('placeholder');
            }
            if(customInput.__syncHint) customInput.__syncHint();
        }
        function apply(event, keepCurrent){
            const next = hookMatcherPresets(event, info.tools || []);
            preset.options = next.options; preset.hint = next.hint;
            const src = keepCurrent ? combined() : state.raw;
            const parts = splitMatcher(src, preset.options);
            state.selected = parts.picked; state.rest = parts.rest;
            customInput.value = state.rest;
            setCustomPlaceholder(preset.options.length
                ? '自定义（正则），如 ^git，与上面多选叠加'
                : '正则表达式，如 ^/deploy 或 error|fail');
            hintEl.textContent = preset.hint;
            paintChips();
            sync();
        }
        customInput.oninput = () => {
            state.rest = customInput.value;
            if(state.rest.trim() && state.selected.includes('#team_member')){
                state.selected = state.selected.filter(v => v !== '#team_member');
                paintChips();
            }
            sync();
        };
        wrap.append(chipsWrap, customInput, hintEl);
        return {
            el: wrap,
            init: event => apply(event, false),
            setEvent: event => apply(event, true),
            value: combined,
        };
    }

    function paintHookEditorForm(info){
        const st = hookEditorOverlay;
        if(!st) return;
        const body = st.body, saveTop = st.saveTop;
        body.textContent = '';
        if(!info || info.error){
            body.appendChild(el('div', 'ca-warning', (info && info.error) || '未能读取 Hook 配置'));
            saveTop.disabled = true;
            return;
        }
        saveTop.disabled = false;
        const m = {
            id: st.id, event: info.event || 'PreToolUse', type: info.type || 'command',
            body: info.body || '', matcher: info.matcher || '', statusMessage: info.statusMessage || '',
            commandWindows: info.commandWindows || '',
            enabled: info.enabled !== false,
            add_output_to_context: info.type === 'prompt' ? true : info.add_output_to_context !== false
        };
        st.model = m;

        // 1. 触发事件（下拉）+ 类型（分段按钮，一次点击切换）
        const baseCard = el('div', 'ca-he-card');
        baseCard.appendChild(el('div', 'ca-he-cardtitle', '触发事件与类型'));

        const evCol = makeLabelCol('触发事件');
        evCol.appendChild(makeHookFormSelect(info.events, m.event, v => {
            m.event = v;
            matcherField.setEvent(v);
        }, '触发事件'));
        baseCard.appendChild(evCol);

        const tyCol = makeLabelCol('类型');
        const seg = el('div', 'ca-he-seg');
        seg.setAttribute('role', 'radiogroup');
        seg.setAttribute('aria-label', 'Hook 类型');
        tyCol.appendChild(seg);
        baseCard.appendChild(tyCol);
        body.appendChild(baseCard);

        const segBtns = {};
        function setType(v){
            m.type = v;
            for(const key of Object.keys(segBtns)){
                const on = key === v;
                segBtns[key].classList.toggle('selected', on);
                segBtns[key].setAttribute('aria-checked', String(on));
            }
            refreshBodyHints();
            if(v === 'prompt'){ m.add_output_to_context = true; setSwitchState(outSwitchBox, true); }
        }
        for(const [value, label] of HOOK_TYPE_OPTIONS){
            const btn = button(label, () => setType(value), 'ca-he-segbtn' + (m.type === value ? ' selected' : ''));
            btn.setAttribute('role', 'radio');
            btn.setAttribute('aria-checked', String(m.type === value));
            segBtns[value] = btn;
            seg.appendChild(btn);
        }

        // 2. 执行内容（必填，紧跟类型下方）
        const bodyCard = el('div', 'ca-he-card');
        bodyCard.appendChild(el('div', 'ca-he-cardtitle', '执行内容'));
        const bodyArea = el('textarea', 'ca-he-textarea');
        bodyArea.value = m.body; bodyArea.spellcheck = false; bodyArea.rows = 1;
        bodyArea.setAttribute('aria-label', '执行内容');
        const bodyHintEl = el('div', 'ca-he-hint');
        function refreshBodyHints(){
            bodyArea.placeholder = ({
                command: '如：python3 scripts/check.py',
                prompt: '提示词正文，支持多行与 Markdown',
                python: '已注册的 Python 函数引用，如 .inject_skills_content:hook',
                http: '接收 HTTP POST 回调的完整 URL，如 https://example.com/hook',
            })[m.type] || '';
            bodyHintEl.textContent = ({
                command: 'Shell 命令；标准输出交给 Hook 执行器处理',
                prompt: '提示词正文（支持换行与 Markdown），触发时拼入对应阶段的提示词上下文',
                python: '已注册的 Python 回调函数或脚本引用入口',
                http: '接收 HTTP POST 回调的完整 URL',
            })[m.type] || '';
        }
        function fitBodyArea(){
            // 先回 auto 再按内容量高：border-box 下 scrollHeight 已含 padding，加回边框高度即可；
            // 拿当前 height 当基数反复 +N 会在每敲一个字符时累加，框越输越高。
            bodyArea.style.height = 'auto';
            const border = bodyArea.offsetHeight - bodyArea.clientHeight;
            bodyArea.style.height = Math.max(110, Math.min(420, bodyArea.scrollHeight + border)) + 'px';
        }
        bodyArea.oninput = () => {
            m.body = bodyArea.value;
            validateButtons();
            try{fitBodyArea();}catch(e){}
        };
        bodyCard.append(bodyArea, bodyHintEl);
        body.appendChild(bodyCard);

        const outSwitchBox = moveSwitchAttr(body, 'out', () => {m.add_output_to_context = isSwitchOn(outSwitchBox);}, '把输出加入上下文');
        setSwitchState(outSwitchBox, m.add_output_to_context);

        // 3. 匹配条件（多选 chips + 自定义正则）与名称
        const matchCard = el('div', 'ca-he-card');
        matchCard.appendChild(el('div', 'ca-he-cardtitle', '匹配与命名'));
        const matcherField = makeHookMatcherField(m.matcher, info, v => { m.matcher = v; });
        matchCard.appendChild(makeFieldBlock('匹配条件（可选）', null, matcherField.el));
        const nameInput = makeTextInput(m.statusMessage, '如：团队组建', 'Hook 名称', false, v => { m.statusMessage = v; });
        matchCard.appendChild(makeFieldBlock('名称（可选）', '显示在列表与对话中的名字；留空自动取执行内容首行', nameInput));
        body.appendChild(matchCard);

        // 4. 更多设置
        const advanced = el('details', 'ca-he-card ca-he-adv');
        advanced.appendChild(el('summary', 'ca-he-summary', '更多设置'));
        const winInput = makeTextInput(m.commandWindows, '例如 powershell -File ...（留空用上面的命令）', 'Windows 专用命令', true, v => {m.commandWindows = v;});
        advanced.appendChild(makeFieldBlock('Windows 专用命令', null, winInput));
        const enSwitch = moveSwitchAttr(body, 'enabled', () => {m.enabled = isSwitchOn(enSwitch);}, '启用 Hook');
        setSwitchState(enSwitch, m.enabled);
        const togglesRow = el('div', 'ca-he-toggles');
        togglesRow.append(
            makeToggleInlineRow(outSwitchBox, '将执行输出拼入 Prompt 上下文'),
            makeToggleInlineRow(enSwitch, '启用此 Hook')
        );
        advanced.appendChild(togglesRow);
        body.appendChild(advanced);

        // 5. 错误提示（保存按钮固定在页头，不再重复底部按钮组）
        const errBox = el('div', 'ca-he-error');
        errBox.setAttribute('role', 'alert'); errBox.hidden = true;
        body.appendChild(errBox);

        st.errBox = errBox;
        fitBodyArea();
        refreshBodyHints();
        matcherField.init(m.event);
        body.scrollTop = 0;
        validateButtons();
        if(!m.body){ setTimeout(() => {if(hookEditorOverlay === st) bodyArea.focus();}, 30); }

        function validateButtons(){
            const ok = !!(m.event && m.body && m.body.trim());
            st.saveTop.disabled = !ok || st.saving;
        }
        st.validateButtons = validateButtons;
    }

    function makeLabelCol(labelText){
        const col = el('div', 'ca-he-lblbox');
        col.appendChild(el('div', 'ca-he-lbl', labelText));
        return col;
    }
    function makeFieldBlock(labelText, subText, inputEl, extraHint){
        const wrap = makeLabelCol(labelText);
        if(subText) wrap.appendChild(el('div', 'ca-he-sub', subText));
        wrap.appendChild(inputEl);
        if(extraHint){
            wrap.classList.add('ca-he-hin-wrap');
            wrap.appendChild(extraHint);
            extraHint.classList.add('ca-he-hint-after');
        }
        return wrap;
    }
    function makeTextInput(val, placeholder, ariaLabel, isMono, onInput){
        const inp = el('input', 'input ca-he-input' + (isMono ? ' ca-he-mono' : ''));
        inp.type = 'text'; inp.value = val || ''; inp.placeholder = placeholder || '';
        inp.setAttribute('aria-label', ariaLabel || '');
        inp.oninput = () => onInput(inp.value);
        return inp;
    }
    function makeToggleInlineRow(sw, txt){
        const r = el('div', 'ca-he-trow');
        r.appendChild(sw);
        r.appendChild(el('span', 'ca-he-hint', txt));
        return r;
    }

    function saveHookFormData(){
        const st = hookEditorOverlay;
        if(!st || st.saving || !st.model) return;
        const m = st.model;
        const showErr = msg => {
            if(!st.errBox) return;
            st.errBox.hidden = false; st.errBox.textContent = msg;
            try{
                const r1 = st.errBox.getBoundingClientRect(), r2 = st.body.getBoundingClientRect();
                st.body.scrollTop = Math.max(0, st.body.scrollTop + (r1.top - r2.top) - 40);
            }catch(e){st.body.scrollTop = st.body.scrollHeight;}
        };

        if(!m.body || !m.body.trim()){showErr('执行内容不能为空。'); return;}
        st.saving = true; st.validateButtons && st.validateButtons();
        st.saveTop.textContent = '保存中…';
        if(st.errBox) st.errBox.hidden = true;

        const payload = {
            mode: 'save', id: st.id, event: m.event, type: m.type, body: m.body.trim(),
            matcher: (m.matcher || '').trim(), statusMessage: (m.statusMessage || '').trim(),
            commandWindows: (m.commandWindows || '').trim(),
            add_output_to_context: m.type === 'prompt' ? true : !!m.add_output_to_context,
            enabled: !!m.enabled
        };
        bridge.detail('hook_form', JSON.stringify(payload), rawRes => {
            if(hookEditorOverlay !== st) return;
            st.saving = false;
            st.saveTop.textContent = '保存';
            st.validateButtons && st.validateButtons();

            const result = read(rawRes);
            if(result.error || !result.ok){
                showErr('保存失败：' + (result.error || '未知写入错误，请查看应用日志'));
                return;
            }
            const savedKey = 'hook:' + (result.id || st.id || '');
            closeHookEditorOverlay(true);
            showSavedHookInList(savedKey);
        });
    }

    function showSavedHookInList(key){
        // 清空过滤与搜索，丢弃 loading 时的残留，让 selected 指向保存项时 keep=true 不会清空它
        selected = key; opened = true; detailPos = 0; docPath = ''; raw = false;
        filter = '全部'; q.value = ''; syncSearch();
        root.classList.remove('reading');
        if(tab !== 'hooks'){
            // 切到钩子页并保留下一帧选中态
            bridgHookSwitchPreserve(key);
        }else{
            load('hooks', true);
        }
    }

    function bridgHookSwitchPreserve(key){
        selected = key; opened = true;
        load('hooks', true);
    }


    function draw(reset=false){
        filterList=null;
        const prevList=main.querySelector('.ca-list');
        if(isShownEl(prevList) && tab !== 'overview') listPosBag[tab]=prevList.scrollTop;
        if(reset===true)listPosBag[tab]=0;
        const targetTop=listPosBag[tab]||0;
        const mainTopPrev=main.scrollTop;
        ++docRequest;main.textContent='';main.classList.toggle('panes',!!data?.groups);if(!data)return;
        if(data.error){
            const notice=el('div','ca-empty-text');
            notice.setAttribute('role','status');
            notice.append(el('p','ca-note',tabs[tab]+'暂时无法加载'),button('重新加载',()=>load(tab,true)));
            main.append(notice);
            return;
        }
        const keyword=q.value.trim().toLowerCase();
        if(tab!=='overview')filters();
        if(tab==='overview'){
            overview(keyword);
            main.scrollTop=mainTopPrev;
        }else{
            listing(keyword);
            const newList=main.querySelector('.ca-list');
            if(newList){
                // 立刻写位置；若在可见态一帧后再补写一次确保布局高度稳定
                newList.scrollTop=targetTop;
                if(newList.scrollTop !== targetTop) newList.scrollTop=targetTop;
                const keepT=targetTop;
                requestAnimationFrame(() => {
                    const l=main.querySelector('.ca-list');
                    if(l===newList && listPosBag[tab]===keepT && isShownEl(l)) l.scrollTop=keepT;
                });
            }
        }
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
        const current=importState;
        const tabNow=importState.tab;
        const mode=tabNow==='skills'?importState.mode:'copy';
        const ids=Array.from(importState.checked);
        importState.busy=true;refreshImportFoot();
        bridge.invoke('import:apply:'+importState.token+':'+mode+':'+ids.join(','));
        bridge.detail('import','last',res=>{
            if(importState!==current)return;
            const result=read(res);
            bridge.detail('import',tabNow,rescanRaw=>{
                if(importState!==current)return;
                importState.busy=false;
                importState.checked=new Set();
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
        const hint=which==='mcp'?'只扫描本机配置，仅显示密钥名称。勾选后才会导入。':'从本机发现技能，已存在的技能会自动跳过。';
        head.append(el('h3','',which==='mcp'?'导入 MCP 服务器':'导入技能'),el('span','ca-note',hint));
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
            const help=importState.mode==='link'?'原文件更新后同步生效。移动或删除原目录会让链接失效。':'保存独立副本。以后修改原文件不会影响这里的技能。';
            candSec.append(modeRow,el('p','ca-note',help));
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
        foot.append(button(importState.result?.imported?'完成':'取消',()=>closeImport()));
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
    // 部分输入法只在 compositionend 暴露最终值，紧接的同值 input 无须重排。
    let committed=null;
    q.addEventListener('compositionend',()=>{
        q.oninput();
        committed=q.value;
    });
    q.oninput=e=>{
        syncSearch();
        if(e?.isComposing||!data)return;
        const duplicate=e && committed===q.value;
        committed=null;
        if(duplicate)return;
        opened=false;listPosBag[tab]=0;selected='';lastSelByTab[tab]='';root.classList.remove('reading');
        if(filterList)filterList(q.value.trim().toLowerCase());
        else draw(true);
    };
    document.addEventListener('keydown',e=>{
        if(tab==='learning'){
            if(e.key==='Escape'&&!e.defaultPrevented){e.preventDefault();back.click()}
            if(e.key==='F5'){e.preventDefault();load(tab,true)}
            return;
        }
        if(!hookEditorOverlay&&!importState&&((e.key==='/'&&!e.target.matches('input,textarea'))||
            ((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==='f'))){e.preventDefault();q.focus();q.select()}
        if(e.target===q&&e.key==='Enter'&&!e.isComposing){
            e.preventDefault();
            main.querySelector('.ca-tile,.ca-list>.ca-entry:not([hidden])>.ca-name,'+
                '.ca-hook:not([hidden]) .ca-name,.ca-server-head')?.click();
            return;
        }
        if(e.key==='F5'){e.preventDefault();load(tab,true);return}
        if(e.key==='Escape'){
            if(hookEditorOverlay){e.preventDefault();closeHookEditorOverlay();return}
            if(importState){e.preventDefault();closeImport();return}
            const picker=root.querySelector('.ca-picker[aria-expanded=true]');
            if(picker){e.preventDefault();picker.click();picker.focus();return}
            if(root.classList.contains('reading')){root.querySelector('.ca-doctools button:last-child')?.click()}else if(narrow&&opened){e.preventDefault();if(closeDetail)closeDetail()}else if(q.value){q.value='';q.oninput()}}
    });
    load(tab);return root;
});
