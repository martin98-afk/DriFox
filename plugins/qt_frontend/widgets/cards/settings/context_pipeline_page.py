from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from PyQt5.QtCore import QTimer
from loguru import logger

from ....dependencies import context_editor
from .web_settings_page import SettingsWebPage, _document


_STYLE = r"""
#root { padding: 2px 14px 10px; color:var(--text); }
.cp-fallback { min-height:55vh; display:grid; place-items:center; text-align:center; color:var(--text-secondary); }
.cp-fallback-card { max-width:420px; padding:22px 26px; border:1px solid var(--border); border-radius:var(--r-lg); background:var(--sunken); }
.cp-fallback-title { color:var(--text); font-size:1.05em; font-weight:650; }
.cp-fallback-copy { margin-top:8px; font-size:.84em; line-height:1.55; }
* { box-sizing:border-box; }
.cpw { display:flex; flex-direction:column; gap:10px; color:var(--text); line-height:1.45; }
.cpw-head { display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; }
.cpw-sub { font-size:.86em; color:var(--text-muted); }
.cpw-head-actions { display:flex; align-items:center; gap:6px; flex-wrap:wrap; }
.cpw-state { font-size:.85em; color:var(--text-muted); padding:3px 8px; border-radius:var(--r-pill); border:1px solid var(--border); background:var(--sunken); }
.cpw-state.dirty { color:var(--accent); border-color:var(--accent); }
.cpw-btn { border:1px solid var(--border); border-radius:var(--r-control); background:transparent; color:var(--text); padding:6px 12px; font-size:.95em; font-weight:600; font-family:inherit; cursor:pointer; transition:background .15s, border-color .15s, opacity .15s; }
.cpw-btn:hover:not(:disabled) { background:var(--hover); border-color:var(--border-strong); }
.cpw-btn:disabled { opacity:.4; cursor:default; }
.cpw-btn.primary { background:var(--accent); border-color:var(--accent); color:var(--switch-knob); }
.cpw-btn.primary:hover:not(:disabled) { filter:brightness(1.08); }
.cpw-ptabs { display:flex; gap:2px; border-bottom:1px solid var(--border); }
.cpw-ptab { border:0; background:transparent; color:var(--text-muted); padding:8px 14px; font-size:1em; font-weight:600; font-family:inherit; cursor:pointer; border-bottom:2px solid transparent; margin-bottom:-1px; }
.cpw-ptab.active { color:var(--text); border-bottom-color:var(--accent); }
.cpw-btn:focus-visible,.cpw-ptab:focus-visible,.cpw-ibtn:focus-visible,.cpw-add:focus-visible { outline:2px solid var(--accent); outline-offset:2px; }
.cpw-stage-note { font-size:.85em; color:var(--text-muted); }
.cpw-card { border:1px solid var(--border); border-radius:var(--r-md); padding:12px 14px; }
.cpw-row-between { display:flex; align-items:center; justify-content:space-between; gap:10px; flex-wrap:wrap; }
.cpw-card-title { font-size:1em; font-weight:600; }
.cpw-count { display:inline-grid; place-items:center; min-width:18px; height:18px; padding:0 5px; border-radius:var(--r-pill); background:var(--sunken); color:var(--text-secondary); font-size:.8em; font-weight:600; margin-left:4px; }
.cpw-muted { font-size:.85em; color:var(--text-muted); }
.cpw-muted b { color:var(--text-secondary); font-weight:600; }
.cpw-main { display:grid; grid-template-columns:minmax(0,1.55fr) minmax(210px,1fr); gap:10px; align-items:start; }
.cpw-list { display:flex; flex-direction:column; margin-top:8px; }
.cpw-list.dragging-list .cpw-connector { visibility:hidden; }
.cpw-step { position:relative; display:grid; grid-template-columns:20px 24px minmax(0,1fr) auto; align-items:center; gap:8px; padding:8px 10px; border:1px solid var(--border); border-radius:var(--r-md); background:var(--sunken); cursor:pointer; transition:border-color .15s, background .15s, transform .16s ease, box-shadow .16s ease; }
.cpw-step.no-grip { grid-template-columns:24px minmax(0,1fr) auto; }
.cpw-step:hover { border-color:var(--border-strong); }
.cpw-step.selected { border-color:var(--accent); background:color-mix(in srgb, var(--accent) 12%, transparent); }
.cpw-grip { width:20px; height:24px; padding:0; border:0; border-radius:var(--r-xs); background:transparent; color:var(--text-secondary); cursor:grab; display:inline-flex; align-items:center; justify-content:center; flex:0 0 auto; touch-action:none; opacity:1; }
.cpw-grip:hover { background:var(--hover); color:var(--text); }
.cpw-grip:active { cursor:grabbing; }
.cpw-grip:focus-visible { outline:2px solid var(--accent); outline-offset:1px; }
.cpw-num { width:24px; height:24px; display:grid; place-items:center; border-radius:var(--r-sm); background:var(--sunken); color:var(--text-secondary); font-size:.8em; font-weight:600; font-variant-numeric:tabular-nums; }
.cpw-step.selected .cpw-num { background:var(--accent); color:var(--switch-knob); }
.cpw-step-copy { min-width:0; }
.cpw-step-select { display:block; width:100%; border:0; padding:0; background:transparent; color:inherit; font:inherit; text-align:left; cursor:pointer; }
.cpw-step-select:focus-visible { outline:2px solid var(--accent); outline-offset:2px; border-radius:var(--r-xs); }
.cpw-step-name { display:block; font-size:.96em; font-weight:650; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.cpw-step-desc { display:block; margin-top:1px; font-size:.8em; color:var(--text-muted); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.cpw-delta { font-size:.88em; font-weight:600; font-variant-numeric:tabular-nums; color:var(--text-muted); white-space:nowrap; }
.cpw-delta.good { color:var(--ok); }
.cpw-delta.warm { color:var(--warn); }
.cpw-step-actions { display:flex; align-items:center; gap:2px; }
.cpw-ibtn { width:22px; height:22px; padding:0; border:0; border-radius:var(--r-xs); background:transparent; color:var(--text-secondary); font-size:.85em; cursor:pointer; }
.cpw-ibtn:hover:not(:disabled) { background:var(--hover); color:var(--text); }
.cpw-ibtn:disabled { opacity:.3; cursor:default; }
.cpw-connector { display:flex; align-items:center; gap:6px; padding:2px 0 2px 26px; }
.cpw-connector::before { content:""; width:1px; height:12px; background:var(--border-strong); }
.cpw-connector span { font-size:.76em; color:var(--text-muted); font-variant-numeric:tabular-nums; }
.cpw-group-title { display:flex; justify-content:space-between; margin:8px 2px 5px; font-size:.8em; font-weight:600; color:var(--text-secondary); }
.cpw-group-title.blocked { margin-top:12px; padding-top:8px; border-top:1px solid var(--border); color:var(--text-muted); }
.cpw-cand { display:flex; align-items:center; justify-content:space-between; gap:8px; padding:7px 9px; border:1px solid var(--border); border-radius:var(--r-md); background:var(--sunken); margin-bottom:5px; }
.cpw-cand.blocked { opacity:.72; }
.cpw-cand-copy { min-width:0; }
.cpw-cand-name { font-size:.92em; font-weight:600; }
.cpw-cand-desc { margin-top:1px; font-size:.8em; color:var(--text-muted); line-height:1.35; }
.cpw-add { flex:none; border:1px solid var(--border); border-radius:var(--r-sm); padding:3px 8px; background:var(--sunken); color:var(--text); font-size:.85em; font-weight:600; font-family:inherit; cursor:pointer; }
.cpw-add:hover { border-color:var(--accent); color:var(--accent); }
.cpw-unavail { flex:none; font-size:.8em; color:var(--text-muted); }
.cpw-empty { padding:12px 8px; border:1px dashed var(--border); border-radius:var(--r-md); color:var(--text-muted); font-size:.88em; text-align:center; }
.cpw-delta-badge { margin-left:auto; min-width:auto; padding:2px 8px; font-size:.88em; }
.cpw-stack { display:flex; height:16px; border-radius:var(--r-xs); overflow:hidden; background:var(--sunken); box-shadow:inset 0 0 0 1px var(--border); }
.cpw-stack.saved { background:repeating-linear-gradient(135deg, transparent 0 5px, color-mix(in srgb, var(--border) 55%, transparent) 5px 6px); }
.cpw-stack span { height:100%; }
.cpw-delta-badge { flex:none; min-width:54px; text-align:center; padding:4px 8px; border-radius:var(--r-sm); font-size:.92em; font-weight:700; font-variant-numeric:tabular-nums; background:var(--sunken); color:var(--text-secondary); }
.cpw-delta-badge.good { color:var(--ok); background:color-mix(in srgb, var(--ok) 12%, transparent); }
.cpw-delta-badge.warm { color:var(--warn); background:color-mix(in srgb, var(--warn) 12%, transparent); }
.cpw-bdot { display:inline-block; width:8px; height:8px; border-radius:50%; margin-right:5px; vertical-align:middle; }
.cpw-axis { position:relative; height:20px; margin:16px 0 0; border-radius:var(--r-sm); background:var(--sunken); box-shadow:inset 0 0 0 1px var(--border); }
.cpw-axis-fill { height:100%; border-radius:inherit; background:linear-gradient(90deg, color-mix(in srgb, var(--accent) 45%, transparent), var(--accent)); }
.cpw-axis-mark { position:absolute; top:-5px; bottom:-5px; width:3px; border-radius:2px; cursor:ew-resize; transform:translateX(-50%); }
.cpw-axis-mark::after { content:""; position:absolute; left:-4px; top:-6px; width:11px; height:11px; border-radius:50%; background:currentColor; box-shadow:0 0 0 3px color-mix(in srgb,currentColor 18%,transparent); }
.cpw-axis-mark.selected { width:4px; box-shadow:0 0 0 4px color-mix(in srgb,currentColor 22%,transparent); }
.cpw-axis-tick { position:absolute; top:50%; width:9px; height:9px; border:2px solid var(--panel); border-radius:50%; background:var(--accent); transform:translate(-50%,-50%); cursor:pointer; padding:0; }
.cpw-axis-tick.selected { width:13px; height:13px; box-shadow:0 0 0 3px color-mix(in srgb, var(--accent) 22%, transparent); }
.cpw-axis-labels { display:flex; justify-content:space-between; margin-top:10px; font-size:.8em; color:var(--text-muted); }
.cpw-axis-legend { display:flex; gap:8px; flex-wrap:wrap; margin-top:10px; }
.cpw-axis-legend button { border:1px solid var(--border); border-radius:var(--r-pill); background:var(--sunken); color:var(--text-secondary); padding:3px 9px; font-size:.85em; font-family:inherit; cursor:pointer; display:inline-flex; align-items:center; gap:5px; }
.cpw-axis-legend button.selected { border-color:var(--accent); color:var(--text); background:color-mix(in srgb, var(--accent) 12%, transparent); }
.cpw-axis-legend i { width:8px; height:8px; border-radius:50%; display:inline-block; }
.cpw-axis-legend b { font-weight:600; font-variant-numeric:tabular-nums; }
.cpw-field { display:flex; align-items:center; gap:6px; min-width:0; padding:5px 8px; border:1px solid var(--border); border-radius:var(--r-sm); background:var(--sunken); }
.cpw-field:focus-within { border-color:var(--accent); }
.cpw-field > span { font-size:.85em; color:var(--text-secondary); white-space:nowrap; }
.cpw-field input { width:100%; min-width:0; border:0; background:transparent; color:var(--text); font-size:.96em; font-weight:600; font-family:inherit; font-variant-numeric:tabular-nums; text-align:right; outline:none; padding:0; }
.cpw-field .cpw-unit { font-size:.85em; color:var(--text-muted); }
.cpw-picker { position:relative; min-width:0; flex:1; }
.cpw-picker-trigger { display:flex; align-items:center; justify-content:space-between; gap:8px; width:100%; min-width:0; height:26px; padding:0 8px; border:1px solid var(--border); border-radius:var(--r-sm); background:var(--sunken); color:var(--text); font-family:inherit; font-size:.9em; font-weight:500; line-height:1.2; text-align:left; cursor:pointer; }
.cpw-picker-trigger:hover,.cpw-picker-trigger[aria-expanded=true] { border-color:var(--accent); }
.cpw-picker-trigger:focus-visible,.cpw-picker-option:focus-visible { outline:2px solid var(--accent); outline-offset:1px; }
.cpw-picker-trigger span { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.cpw-picker-trigger::after, .cpw-expand::after, .cpw-add[data-jump]::after, .cpw-add[data-toggle]::before,
.cpw-ibtn::before, .cpw-picker-option[aria-selected=true]::after {
    content:""; display:inline-block; flex:none; width:14px; height:14px; vertical-align:middle; opacity:.75;
    background:var(--df-icon-down) center/contain no-repeat;
}
.cpw-picker-trigger::after { transition:transform .16s; }
.cpw-picker-trigger[aria-expanded=true]::after, .cpw-expand[aria-expanded=true]::after { transform:rotate(180deg); }
.cpw-add[data-jump]::after { background-image:var(--df-icon-open); margin-left:4px; }
.cpw-add[data-toggle]::before { background-image:var(--df-icon-add); margin-right:3px; }
.cpw-ibtn::before { background-image:var(--df-icon-arrow-down); }
.cpw-ibtn[data-move$=":-1"]::before { background-image:var(--df-icon-arrow-up); }
.cpw-picker-menu { position:absolute; top:calc(100% + 5px); left:0; z-index:50; display:flex; flex-direction:column; gap:2px; min-width:100%; max-width:min(320px,80vw); max-height:240px; overflow:auto; padding:5px; border:1px solid var(--border); border-radius:var(--r-md); background:var(--panel); box-shadow:0 10px 28px rgba(0,0,0,.3); }
.cpw-picker-menu.edge-right { box-shadow:-10px 12px 24px -12px rgba(0,0,0,.28); }
.cpw-picker-menu[hidden] { display:none; }
.cpw-picker-option { display:flex; align-items:center; gap:8px; min-height:30px; padding:6px 9px; border:0; border-radius:var(--r-sm); background:transparent; color:var(--text-secondary); font-family:inherit; font-size:.9em; font-weight:500; line-height:1.35; text-align:left; white-space:normal; cursor:pointer; }
.cpw-picker-option:hover,.cpw-picker-option[aria-selected=true] { background:var(--selected); color:var(--text); }
.cpw-picker-option[aria-selected=true]::after { margin-left:auto; background-image:var(--df-icon-check); }
.cpw-fields { display:flex; flex-direction:column; gap:8px; margin-top:8px; }
.cpw-note { margin-top:8px; font-size:.85em; color:var(--text-muted); line-height:1.5; }
.cpw-note.warn { color:var(--danger); }
.cpw-msg { padding:6px 10px; border-radius:var(--r-sm); background:color-mix(in srgb, var(--accent) 12%, transparent); color:var(--text); font-size:.9em; }
.cpw-work { display:grid; grid-template-columns:minmax(286px, 38%) minmax(0,1fr); gap:12px; align-items:start; }
.cpw-work > * { min-width:0; }
.cpw-work .cpw-step:not(:hover):not(.selected):not(.dragging) { border-color:transparent; }
.cpw-work .cpw-step { grid-template-columns:14px 22px minmax(0,1fr) auto; gap:6px; padding:9px 7px; }
.cpw-work .cpw-step-actions { gap:0; }
.cpw-work .cpw-step-name { white-space:normal; }
.cpw-work .cpw-step-desc { font-size:.9em; }
.cpw-compare { font-variant-numeric:tabular-nums; display:flex; align-items:center; justify-content:space-between; gap:6px; width:100%; color:var(--text); font:inherit; border:1px solid var(--border); border-radius:var(--r-sm); padding:9px; background:transparent; cursor:pointer; }
.cpw-compare[aria-pressed=true] { border-color:var(--accent); background:var(--selected); }
.cpw-flow { display:flex; gap:10px; flex-wrap:wrap; align-items:center; margin:10px 0; padding:10px 12px; background:var(--sunken); border-radius:var(--r-md); }
.cpw-flow strong { font-size:1.26em; display:block; font-variant-numeric:tabular-nums; color:var(--text); }
.cpw-flow .cpw-delta-badge { margin-left:auto; font-size:1em; border-radius:var(--r-control); }
.cpw-effect-summary { font-size:.9em; color:var(--text-secondary); margin-top:12px; }
.cpw-work .cpw-muted,.cpw-work .cpw-note,.cpw-stage-note { color:var(--text-secondary); font-size:.9em; }
.cpw-work .cpw-card-title,.cpw-work .cpw-note { overflow-wrap:anywhere; }
.cpw-work details summary { cursor:pointer; font-size:.92em; font-weight:600; padding:8px 0; }
.cpw-work mark { color:inherit; border-radius:2px; background:color-mix(in srgb, var(--danger) 19%, transparent); }
.cpw-work .after mark { background:color-mix(in srgb, var(--ok) 22%, transparent); }
.cpw-work .cpw-unavail { flex:0 1 auto; }
.cpw-work .cpw-cand { flex-wrap:wrap; }
.cpw-work .cpw-cand-copy { flex:1 1 115px; }
.cpw-changes { display:flex; flex-direction:column; gap:7px; margin-top:9px; }
.cpw-change { min-width:0; padding:8px; border:1px solid var(--border); border-radius:var(--r-md); background:var(--sunken); }
.cpw-change-head { display:flex; flex-wrap:wrap; align-items:center; gap:7px; margin-bottom:7px; }
.cpw-change-head .cpw-add { max-width:100%; white-space:normal; }
.cpw-change.expanded pre { max-height:none; }
.cpw-expand { display:block; margin:6px auto 0; border:0; background:none; font:inherit; font-size:.86em; color:var(--text-secondary); cursor:pointer; }
.cpw-expand:hover { color:var(--text); }
.cpw-change-tag { flex:none; padding:2px 6px; border-radius:var(--r-xs); font-size:.76em; font-weight:700; }
.cpw-change-tag.modified { color:#e7a23c; background:color-mix(in srgb,#e7a23c 13%,transparent); }
.cpw-change-tag.removed { color:#e35b68; background:color-mix(in srgb,#e35b68 13%,transparent); }
.cpw-change-tag.added { color:#55bd88; background:color-mix(in srgb,#55bd88 13%,transparent); }
.cpw-change-label { min-width:0; font-size:.88em; font-weight:600; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.cpw-change-pair { display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1fr); gap:7px; }
.cpw-change-side { min-width:0; padding:7px; border-radius:var(--r-sm); background:color-mix(in srgb,var(--panel) 70%,transparent); }
.cpw-change-side.before { border-left:2px solid var(--danger); }
.cpw-change-side.after { border-left:2px solid var(--ok); }
.cpw-retained { margin-top:8px; border-top:1px solid var(--border); }
.cpw-retained ol { margin:0 0 8px; padding-left:22px; white-space:pre-wrap; overflow-wrap:anywhere; }
.cpw-retained li + li { margin-top:5px; }
.cpw-change-side-title { margin-bottom:5px; color:var(--text-secondary); font-size:.86em; font-weight:600; }
.cpw-change-side pre { max-height:150px; margin:0; overflow:auto; color:var(--text); font: .9em/1.5 ui-monospace,SFMono-Regular,Consolas,monospace; white-space:pre-wrap; overflow-wrap:anywhere; }
.cpw-no-change { margin-top:8px; padding:9px; border:1px dashed var(--border); border-radius:var(--r-md); color:var(--text-secondary); font-size:.88em; }
@media (max-width:760px) {
  #root { padding:9px 8px 14px; }
  .cpw-main { grid-template-columns:1fr; }
  .cpw-fields { grid-template-columns:1fr 1fr; }
}
@media (max-width:690px) {
  .cpw-work { grid-template-columns:minmax(0,1fr); }
}
@media (min-width:691px) and (max-width:844px), (max-width:540px) {
  .cpw-change-pair { grid-template-columns:1fr; }
}
@media (prefers-reduced-motion:reduce) { *,*::before,*::after { animation-duration:.01ms!important; transition-duration:.01ms!important; scroll-behavior:auto!important; } }
"""

_SCRIPT = r"""
(function(){
'use strict';
let bridge=null, state=null, page='steps', stage='send', selectedTier='', selectedGroup='';
const root=document.getElementById('root');
const esc=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const n=v=>Number(v||0).toLocaleString('en-US');
const pct=v=>Math.max(0,Math.min(100,Number(v||0)));
const LINE_PALETTE=['#e35b68','#e7a23c','#4d8ff0','#42ae9a','#9975db'];
function lineColor(key){const i=(state.lines||[]).findIndex(l=>l.key===key);return LINE_PALETTE[(i<0?0:i)%LINE_PALETTE.length];}
function sendValue(key,value){if(!bridge)return;bridge.setValue(key,JSON.stringify(value));}
function action(name){if(bridge)bridge.invoke(name)}
let heightPending=false, lastHeight=0;
function reportHeight(){
  if(!bridge||heightPending) return;
  heightPending=true;
  requestAnimationFrame(()=>{
    heightPending=false;
    const h=Math.ceil(root.getBoundingClientRect().height);
    if(h>0&&h!==lastHeight){
      lastHeight=h;
      bridge.reportHeight(h);
    }
  });
}
window.__reportHeightNow=()=>{lastHeight=0;reportHeight()};
new ResizeObserver(reportHeight).observe(root);
function deltaText(value){
  return value===0?'±0':(value>0?'+':'')+n(value);
}
function markDraftDirty(){
  const badge=root.querySelector('.cpw-state');
  if(badge){badge.classList.add('dirty');badge.textContent='草稿待应用';}
  root.querySelectorAll('[data-action="reset"],[data-action="apply"]').forEach(button=>button.disabled=false);
}
function changeSide(item,which,title){
  const visible=text=>esc(text).replace(/\x1b/g,'␛').replace(/\t/g,'⇥').replace(/ +(?=\n)/g,s=>'·'.repeat(s.length));
  const diff=item.text?visible(item.text).replace(/ +$/g,s=>item.suffix?s:'·'.repeat(s.length)):(item.length?'∅':'（空消息）');
  return '<div class="cpw-change-side '+which+'"><div class="cpw-change-side-title">'+
    title+' · '+n(item.tokens)+' tokens · '+n(item.length)+' 字符</div>'+
    '<pre>'+visible(item.prefix)+'<mark>'+diff+'</mark>'+visible(item.suffix)+'</pre></div>';
}
function changeHtml(c){
  const item=c.after||c.before;
  const tag={modified:'修改',removed:'移除',added:'新增'}[c.status];
  const summary=item.kind==='summary';
  let body;
  if(c.before&&c.after){
    body='<div class="cpw-change-pair">'+changeSide(c.before,'before','处理前')+
      changeSide(c.after,'after','处理后')+'</div>';
  }else if(c.after){
    body=changeSide(item,'after',summary?'由之前的对话生成，供模型参考':'处理时补入的内容');
  }else{
    body=changeSide(item,'before','原文 · 处理后不再单列');
  }
  const links=(c.steps||[]).map(id=>{
    const index=state.preview.metrics.findIndex(m=>m.id===id);
    if(index<0)return "";
    const label=state.preview.metrics[index].label;
    return '<button class="cpw-add" data-jump="'+esc(id)+'">第 '+(index+1)+' 步 · '+esc(label)+'</button>';
  }).join('');
  return '<article class="cpw-change"><div class="cpw-change-head">'+
    '<span class="cpw-change-tag '+esc(c.status)+'">'+tag+'</span>'+
    '<span class="cpw-change-label">'+esc(item.label)+'</span>'+links+'</div>'+
    body+
    '<button class="cpw-expand" aria-expanded="false">展开内容</button></article>';
}
function renderComparison(preview,active){
  if(preview.failed) return '<section class="cpw-card" role="alert">样例试跑失败 · '+esc(preview.summary)+'</section>';
  const index=active.findIndex(m=>m.id===selectedTier);
  const step=active[index];
  const metric=preview.metrics.find(m=>m.id===selectedTier);
  const counts=preview.change_counts;
  const users=preview.retained_users||[];
  const retained=users.length?'<details class="cpw-retained"><summary>原样保留了 '+users.length+
    ' 条用户消息 · 查看原文</summary><ol>'+users.map(text=>'<li>'+esc(text)+'</li>').join('')+'</ol></details>':'';
  const changes=preview.selected_changes;
  const before=preview.selected_before_tokens, after=preview.selected_after_tokens;
  const delta=after-before;
  const title=step?'第 '+(index+1)+' 步 · '+esc(step.label):'整个阶段 · 消息差异';
  const desc=step?esc(step.description+' · '+step.source_label):'对比本阶段的原始输入与最后一步的输出。';
  const summary=[['modified','修改'],['removed','移除'],['added','新增'],['unchanged','未变']]
    .filter(([k])=>counts[k]).map(([k,label])=>label+' '+n(counts[k])+' 条').join('　');
  const empty=!active.length?'本阶段没有启用步骤，样例原样通过。':
    (step?'本步没有改变消息内容。':'本阶段的输入和输出一致。');
  const note=metric?metric.note:preview.preview_notice;
  const back=step?'<button class="cpw-add" data-select="">查看整个阶段</button>':'';
  const header='<div class="cpw-row-between"><div class="cpw-card-title">'+title+'</div>'+back+'</div>'+
    '<div class="cpw-note">'+desc+'</div>'+
    (metric&&metric.cache_note?'<div class="cpw-note">前缀缓存 · '+esc(metric.cache_note)+'</div>':'');
  if(metric&&metric.skipped) return '<section class="cpw-card">'+header+'<div class="cpw-no-change">'+esc(note)+'</div></section>';
  return '<section class="cpw-card" aria-live="polite">'+header+
    '<div class="cpw-flow"><div class="cpw-muted">输入 · tokens<strong>'+n(before)+'</strong></div>→'+
    '<div class="cpw-muted">输出 · tokens<strong>'+n(after)+'</strong></div>'+
    '<span class="cpw-delta-badge '+(delta<0?'good':delta>0?'warm':'')+'">'+deltaText(delta)+
    (before&&delta?' · '+(100*delta/before).toFixed(1)+'%':'')+'</span></div>'+
    (note?'<div class="cpw-note">'+esc(note)+'</div>':'')+
    '<div class="cpw-effect-summary">'+summary+'</div>'+retained+
    (changes.length?'<div class="cpw-changes">'+changes.map(changeHtml).join('')+'</div>'+
      '<div class="cpw-note">高亮显示变化范围。… 表示省略，␛ 表示转义符，· 表示行尾空格，∅ 表示空片段。</div>':
      '<div class="cpw-no-change">'+empty+'</div>')+'</section>';
}
function fieldForLine(line){
  if(!line) return null;
  for(const g of (state.groups||[])){
    for(const f of (g.fields||[])){
      if(f.key===line.key) return f;
    }
  }
  return null;
}
function picker(key,value,options,label,extra){
  const opts=options||[];
  const current=opts.find(o=>String(o.value)===String(value))||opts[0]||{value:'',label:'无可用选项'};
  return `<div class="cpw-picker ${extra||''}" data-picker="${esc(key)}"><button type="button" class="cpw-picker-trigger" role="combobox" aria-label="${esc(label)}" aria-haspopup="listbox" aria-expanded="false" data-picker-toggle><span>${esc(current.label)}</span></button><div class="cpw-picker-menu" role="listbox" aria-label="${esc(label)}" hidden>${opts.map(o=>`<button type="button" class="cpw-picker-option" role="option" aria-selected="${String(o.value)===String(value)}" data-picker-option="${esc(key)}" data-value="${esc(o.value)}">${esc(o.label)}</button>`).join('')}</div></div>`;
}
let pickerPlacements=[];
function closePickers(){
  if(bridge&&bridge.setMenuOpen) bridge.setMenuOpen(false);
  pickerPlacements.forEach(pl=>pl&&pl.cleanup&&pl.cleanup());
  pickerPlacements=[];
  root.querySelectorAll('[data-picker-toggle]').forEach(b=>b.setAttribute('aria-expanded','false'));
  root.querySelectorAll('.cpw-picker-menu').forEach(m=>m.hidden=true);
}
function placePickerMenu(anchor,menu,clipEl){
  const gap=5, limit=240;
  const apply=(bds)=>{
    if(menu.hidden||!anchor.isConnected) return;
    const rect=anchor.getBoundingClientRect();
    const bTop=bds?bds.top:0, bBot=bds?bds.bottom:(window.innerHeight||600);
    const above=rect.top-bTop-gap, below=bBot-rect.bottom-gap;
    const natural=menu.scrollHeight||menu.offsetHeight||180;
    const need=Math.min(limit, natural);
    const up=below<need && (above>=need || above>below);
    const host=menu.offsetParent||menu.parentElement;
    const hr=host?host.getBoundingClientRect():rect;
    menu.style.maxHeight=Math.max(64,Math.min(limit,up?above:below))+'px';
    if(up){ menu.style.top='auto'; menu.style.bottom=Math.round((host?hr.bottom:rect.top)-rect.top+gap)+'px'; }
    else { menu.style.bottom='auto'; menu.style.top=Math.round((host?rect.bottom-hr.top:rect.height)+gap)+'px'; }
  };
  const spaceCb=(raw)=>{
    let bds=null;
    try{const s=typeof raw==='string'?JSON.parse(raw):raw;if(s&&s.top!==undefined)bds={top:s.top,bottom:s.bottom};}catch(e){}
    apply(bds);
  };
  apply(null);
  if(bridge&&bridge.menuSpace){
    bridge.menuSpace(window.innerHeight,function(raw){ if(!menu.hidden) spaceCb(raw); });
  }
  return {reposition:()=>apply(null), cleanup:()=>{}};
}
function openPicker(button){
  const pickerRoot=button.closest('.cpw-picker');
  const menu=pickerRoot&&pickerRoot.querySelector('.cpw-picker-menu');
  if(!menu) return;
  closePickers();
  button.setAttribute('aria-expanded','true');
  menu.hidden=false;
  menu.style.left='0'; menu.style.right='auto';
  const width=document.documentElement.clientWidth||window.innerWidth;
  if(menu.getBoundingClientRect().right>width-8){ menu.style.left='auto'; menu.style.right='0'; menu.classList.add('edge-right'); }
  if(menu.getBoundingClientRect().left<8){ menu.style.left='0'; menu.style.right='auto'; menu.classList.remove('edge-right'); }
  pickerPlacements.push(placePickerMenu(button,menu));
  if(bridge&&bridge.setMenuOpen) bridge.setMenuOpen(true);
}
function renderSteps(){
  const stages=state.stages||[];
  const cur=stages.find(x=>x.id===stage)||stages[0]||{items:[]};
  const items=cur.items||[];
  const active=items.filter(x=>x.active);
  const addable=items.filter(x=>!x.active&&x.can_add);
  const blocked=items.filter(x=>!x.active&&!x.can_add);
  const preview=state.preview||{};
  const metrics=preview.metrics||[];
  const metricFor=id=>metrics.find(m=>m.id===id);
  const rows=active.length?active.map((m,i)=>{
    const metric=metricFor(m.id);
    const d=metric?Number(metric.delta||0):0;
    const dcls=d<0?'good':d>0?'warm':'';
    const dtxt=!metric?'未试跑':metric.preview_skipped?'未预览':metric.failed?'执行失败':
      metric.not_triggered?'未触发':metric.changed?metric.changed+' 条变化 · '+deltaText(d):'无变化';
    return `<article class="cpw-step${m.id===selectedTier?' selected':''}" data-id="${esc(m.id)}">`+
      `<button type="button" class="cpw-grip" data-grip="1" title="拖动排序" aria-label="拖动排序 ${esc(m.label)}">${(window.WebDragSort && window.WebDragSort.gripHtml) || '<span class="wds-grip" aria-hidden="true"></span>'}</button>`+
      `<span class="cpw-num">${String(i+1).padStart(2,'0')}</span>`+
      '<button type="button" class="cpw-step-copy cpw-step-select" data-step-select="'+esc(m.id)+'" aria-pressed="'+(m.id===selectedTier)+'" title="'+esc(m.description)+'">'+
        '<span class="cpw-step-name">'+esc(m.label)+'</span><span class="cpw-step-desc cpw-delta '+dcls+'">'+dtxt+'</span></button>'+
      `<div class="cpw-step-actions">`+
        `<button class="cpw-ibtn" data-move="${esc(m.id)}:-1" ${m.can_up?'':'disabled'} title="${m.can_up?'上移':(i===0?'已是第一步':'受依赖顺序限制，不能上移')}" aria-label="上移 ${esc(m.label)}"></button>`+
        `<button class="cpw-ibtn" data-move="${esc(m.id)}:1" ${m.can_down?'':'disabled'} title="${m.can_down?'下移':(i===active.length-1?'已是最后一步':'受依赖顺序限制，不能下移')}" aria-label="下移 ${esc(m.label)}"></button>`+
        `<button class="switch" data-toggle="${esc(m.id)}" role="switch" aria-checked="true" aria-label="从流水线移除 ${esc(m.label)}" title="从流水线移除"></button>`+
      `</div></article>`+
      (i<active.length-1?'<div class="cpw-connector"><span>'+(metric?'↓ '+n(metric.after)+' tokens':'')+'</span></div>':'');
  }).join(''):'<div class="cpw-empty">没有启用的步骤。</div>';
  const candRows=list=>list.map(c=>{
    const btn=c.can_add?`<button class="cpw-add" data-toggle="${esc(c.id)}">加入</button>`:`<span class="cpw-unavail">${esc(c.status||'不可用')}</span>`;
    return `<div class="cpw-cand${c.can_add?'':' blocked'}"><div class="cpw-cand-copy"><div class="cpw-cand-name">${esc(c.label)}</div><div class="cpw-cand-desc">${esc(c.description||'')} · ${esc(c.source_label||'')}</div></div>${btn}</div>`;
  }).join('');
  const candidates=addable.length?'<div class="cpw-group-title blocked">可加入的模块</div>'+candRows(addable):'';
  const unavailable=blocked.length?'<details><summary>暂不可用 · '+blocked.length+'</summary>'+candRows(blocked)+'</details>':'';
  const samples=preview.samples||[];
  const samplePicker=samples.length?'<div class="cpw-row-between" data-setting="sample"><b>试跑样例</b>'+
    picker('preview_sample',preview.sample_choice,samples,'试跑样例')+'</div>':'';
  const hint=stage==='ingest'?'用一份 JSON 报告和一段带颜色的测试日志模拟工具入库。':
    '用包含工具报告、测试日志和一次中断调用的完整对话独立试跑。';
  return samplePicker+'<div class="cpw-stage-note">'+esc(preview.sample_note||('系统样例 · '+hint))+' 数值为估算 tokens。</div>'+
    '<div class="cpw-work"><section class="cpw-card">'+
    '<button class="cpw-compare" data-select="" aria-pressed="'+(!selectedTier)+'"><b>整个阶段</b>'+
    '<span class="cpw-delta">'+(preview.failed?'试跑失败':n(preview.input_tokens)+' → '+n(preview.output_tokens))+'</span></button>'+
    '<div class="cpw-note">点步骤看差异，拖动手柄或用 ↑↓ 排序。</div>'+
    '<div class="cpw-list" id="pipelineList">'+rows+'</div>'+candidates+unavailable+
    '</section>'+renderComparison(preview,active)+'</div>';
}
function renderBudget(){
  const groups=state.groups||[];
  const lines=state.lines||[];
  const resolvers=state.resolvers||[];
  const effective=Math.max(1,Number(state.effective_window||1));
  const sample=Number(state.sample_tokens||0);
  const preview=state.preview||{};
  const checkpoints=preview.checkpoints||[];
  const group=groups.find(g=>g.id===selectedGroup)||groups[0]||null;
  const marks=lines.map(l=>`<div class="cpw-axis-mark${l.group===selectedGroup?' selected':''}" data-mark="${esc(l.key)}" data-group="${esc(l.group)}" style="left:${pct(l.percent)}%;background:${lineColor(l.key)};color:${lineColor(l.key)}" title="${esc(l.label)} ${l.percent}%"></div>`).join('');
  const ticks=checkpoints.map(c=>`<button class="cpw-axis-tick${c.id===selectedTier?' selected':''}" data-select="${esc(c.id)}" style="left:${pct(Number(c.tokens||0)*100/effective)}%" title="${esc(c.label)} · ${pct(Number(c.tokens||0)*100/effective).toFixed(1)}%"></button>`).join('');
  const legend=lines.length?`<div class="cpw-axis-legend">${lines.map(l=>`<button class="${l.group===selectedGroup?'selected':''}" data-selectgroup="${esc(l.group)}"><i style="background:${lineColor(l.key)}"></i>${esc(l.label)} <b>${l.percent}%</b></button>`).join('')}</div>`:'';
  const groupRows=groups.length?groups.map((g,i)=>{
    const line=g.line;
    return `<div class="cpw-step no-grip${g.id===selectedGroup?' selected':''}" data-group="${esc(g.id)}">`+
      `<span class="cpw-num">${String(i+1).padStart(2,'0')}</span>`+
      `<div class="cpw-step-copy"><div class="cpw-step-name"><i class="cpw-bdot" style="background:${line?lineColor(line.key):'#94a3b8'}"></i>${esc(g.label)}</div><div class="cpw-step-desc">${line?esc(line.label)+' '+line.percent+'% · ':''}${esc(g.source)}</div></div>`+
      `<span class="cpw-unavail">已启用</span>`+
    `</div>`;
  }).join(''):'<div class="cpw-empty">没有插件声明阈值字段。</div>';
  const fieldsHtml=group?group.fields.map(f=>{
    if(f.type==='select'){
      return `<div class="cpw-field" data-setting="${esc(f.key)}"><span>${esc(f.label)}</span>${picker(f.key,f.value,f.options||[],f.label)}</div>`;
    }
    return `<label class="cpw-field" data-setting="${esc(f.key)}"><span>${esc(f.label)}</span><input type="number" data-field="${esc(f.key)}" value="${esc(f.percent_value)}" min="1" max="100"><span class="cpw-unit">%</span></label>`;
  }).join(''):'<div class="cpw-empty">选择一个阈值模块查看字段。</div>';
  const resolverPicker=picker('resolver',state.resolver||'',resolvers.map(r=>({value:r.id,label:r.label+(r.missing?' · 缺少 '+r.missing:'')})),'预算策略');
  const ordered=lines.slice().sort((a,b)=>a.tokens-b.tokens);
  const orderText=ordered.length>1?('触发顺序：'+ordered.map(l=>esc(l.label)+' '+l.percent+'%').join(' → ')+'。'):'';
  const note='标尺按可用容量计算。拖动刻度线或输入数值调整阈值。'+orderText;
  return `<section class="cpw-card" style="margin-top:8px">`+
      `<div class="cpw-row-between"><div class="cpw-card-title">发送前样例 · 预算占用</div><div class="cpw-muted">样例占用 <b>${(sample/effective*100).toFixed(1)}%</b> · 可用容量 <b>${n(effective)} tokens</b></div></div>`+
      `<div class="cpw-axis" id="budgetAxis"><div class="cpw-axis-fill" style="width:${pct(sample/effective*100)}%"></div>${marks}${ticks}</div>`+
      `<div class="cpw-axis-labels"><span>0</span><span>样例占用 ${(sample/effective*100).toFixed(1)}%</span><span>可用容量 100%</span></div>`+
      legend+
      (preview.failed?'<div role="alert" class="cpw-note warn">样例试跑失败 · '+esc(preview.summary)+'</div>':'')+
    `</section>`+
    `<div class="cpw-main" style="margin-top:10px">`+
      `<section class="cpw-card"><div class="cpw-row-between"><div class="cpw-card-title">阈值模块 <span class="cpw-count">${groups.length}</span></div><div class="cpw-muted">选中高亮 · 轴上拖拽刻度线改阈值</div></div><div class="cpw-list" id="budgetList">${groupRows}</div>`+
        `<div class="cpw-muted" style="margin-top:10px">预算策略</div><div class="cpw-field" data-setting="resolver" style="margin-top:6px"><span>策略</span>${resolverPicker}</div>`+
        `<div class="cpw-note">${esc(state.reason||'')}</div>`+
      `</section>`+
      `<section class="cpw-card"><div class="cpw-row-between"><div class="cpw-card-title">${group?esc(group.label):'阈值字段'}</div><div class="cpw-muted">${group?esc(group.source):''}</div></div><div class="cpw-fields">${fieldsHtml}</div>`+
        `<div class="cpw-note">${esc(note)}</div>`+
      `</section>`+
    `</div>`;
}
function render(s){
  state=s||{};
  page=state.page||'steps';
  stage=state.stage||'send';
  selectedTier=state.selected_tier||'';
  selectedGroup=state.selected_group||'';
  const dirty=!!state.dirty;
  const pages=[{id:'ingest',label:'工具结果入库'},{id:'send',label:'发送前'},{id:'budget',label:'预算触发'}];
  const tabs=pages.map(p=>{
    const active=p.id==='budget'?page==='budget':(page!=='budget'&&stage===p.id);
    const attr=p.id==='budget'?'data-page="budget"':`data-stage="${p.id}"`;
    return `<button data-setting="${p.id==='budget'?'page:budget':'stage:'+p.id}" class="cpw-ptab${active?' active':''}" ${attr}>${p.label}</button>`;
  }).join('');
  root.innerHTML=`<main class="cpw">`+
    `<header class="cpw-head"><div class="cpw-sub">调整顺序和开关后自动试跑，应用更改后影响后续请求。</div>`+
    `<div class="cpw-head-actions"><span class="cpw-state${dirty?' dirty':''}">${dirty?'草稿待应用':'已同步'}</span>`+
    `<button class="cpw-btn" data-action="reset" data-setting="reset" title="撤销本页尚未应用的流水线和阈值改动" ${dirty?'':'disabled'}>撤销更改</button>`+
    `<button class="cpw-btn primary" data-action="apply" data-setting="apply" ${dirty?'':'disabled'}>应用更改</button></div></header>`+
    `<div class="cpw-ptabs">${tabs}</div>`+
    (state.message?`<div class="cpw-msg" role="status">${esc(state.message)}</div>`:'')+
    (page==='budget'?renderBudget():renderSteps())+
  `</main>`;
  bind();
  root.querySelectorAll('details').forEach(el=>el.addEventListener('toggle',reportHeight));
  reportHeight();
}
function bind(){
  root.querySelectorAll('.cpw-expand').forEach(button=>{
    const card=button.closest('.cpw-change');
    if(!Array.from(card.querySelectorAll('pre')).some(pre=>pre.scrollHeight>pre.clientHeight)){
      button.remove();
      return;
    }
    button.addEventListener('click',()=>{
      const expanded=card.classList.toggle('expanded');
      button.setAttribute('aria-expanded',String(expanded));
      button.textContent=expanded?'收起内容':'展开内容';
      reportHeight();
    });
  });
  root.querySelectorAll('[data-page]').forEach(b=>b.addEventListener('click',()=>action('page:'+b.dataset.page)));
  root.querySelectorAll('[data-stage]').forEach(b=>b.addEventListener('click',()=>action('stage:'+b.dataset.stage)));
  root.querySelectorAll('[data-select]').forEach(b=>b.addEventListener('click',e=>{e.stopPropagation();action('select:'+b.dataset.select)}));
  root.querySelectorAll('[data-jump]').forEach(b=>b.addEventListener('click',()=>action('jump:'+b.dataset.jump)));
  root.querySelectorAll('[data-selectgroup]').forEach(b=>b.addEventListener('click',()=>action('selectgroup:'+b.dataset.selectgroup)));
  root.querySelectorAll('[data-move]').forEach(b=>b.addEventListener('click',e=>{e.stopPropagation();action('move:'+b.dataset.move)}));
  root.querySelectorAll('[data-toggle]').forEach(b=>b.addEventListener('click',e=>{e.stopPropagation();action('toggle:'+b.dataset.toggle)}));
  root.querySelectorAll('[data-action]').forEach(b=>b.addEventListener('click',()=>action(b.dataset.action)));
  root.querySelectorAll('[data-field]').forEach(el=>el.addEventListener('change',()=>sendValue(el.dataset.field,el.value)));
  root.querySelectorAll('[data-step-select]').forEach(button=>button.addEventListener('click',()=>action('select:'+button.dataset.stepSelect)));
  root.querySelectorAll('.cpw-step[data-id]').forEach(row=>row.addEventListener('click',e=>{if(e.target.closest('button,[data-grip]'))return;action('select:'+row.dataset.id)}));
  root.querySelectorAll('.cpw-step[data-group]').forEach(row=>row.addEventListener('click',e=>{if(e.target.closest('button'))return;action('selectgroup:'+row.dataset.group)}));
  if(pipelineSort && pipelineSort.isDragging()) pipelineSort.finish();
  const sortableList=root.querySelector('#pipelineList');
  pipelineSort=null;
  if(sortableList && window.WebDragSort && window.WebDragSort.attach){
    pipelineSort=window.WebDragSort.attach(sortableList,{
      itemSelector:'.cpw-step[data-id]',
      handleSelector:'[data-grip]',
      onDragStart:function(){ sortableList.classList.add('dragging-list'); },
      onDragEnd:function(){ sortableList.classList.remove('dragging-list'); },
      onReorder:function(info){
        const rows=info.order||[];
        const ids=rows.map(function(r){return r.dataset.id;});
        const connectors=Array.from(sortableList.querySelectorAll('.cpw-connector'));
        const rowsById=new Map(rows.map(function(r){return [r.dataset.id,r];}));
        ids.forEach(function(id,index){
          const row=rowsById.get(id);
          if(!row) return;
          sortableList.appendChild(row);
          const num=row.querySelector('.cpw-num');
          if(num) num.textContent=String(index+1).padStart(2,'0');
          const connector=connectors[index];
          if(connector){
            const span=connector.querySelector('span');
            if(span) span.textContent='';
            sortableList.appendChild(connector);
          }
        });
        markDraftDirty();
        action('reorder:'+ids.join('|'));
      },
    });
  }
}
let dragMark=null, pipelineSort=null;
root.addEventListener('mousedown',e=>{
  const mark=e.target.closest('[data-mark]');
  if(mark){
    dragMark={key:mark.dataset.mark,group:mark.dataset.group,ratio:null};
    e.preventDefault();
  }
});

document.addEventListener('mousemove',e=>{
  if(dragMark){
    const axis=root.querySelector('#budgetAxis');
    if(!axis) return;
    const rect=axis.getBoundingClientRect();
    if(!rect.width) return;
    const ratio=Math.max(0,Math.min(1,(e.clientX-rect.left)/rect.width));
    dragMark.ratio=ratio;
    root.querySelectorAll('[data-mark]').forEach(m=>{if(m.dataset.mark===dragMark.key)m.style.left=(ratio*100).toFixed(2)+'%'});
  }
});
document.addEventListener('mouseup',()=>{
  if(dragMark){
    const ratio=dragMark.ratio;
    const group=dragMark.group;
    if(ratio!=null){
      const line=(state.lines||[]).find(l=>l.key===dragMark.key);
      const field=fieldForLine(line);
      if(field){
        const effective=Number(state.effective_window||1);
        const window=Number(state.window||1);
        const tokens=ratio*effective;
        let value;
        if(field.scale==='percent') value=Math.round(tokens/(field.of==='effective'?effective:window)*100);
        else value=Math.round(tokens/window*100);
        value=Math.max(1,Math.min(100,value));
        if(field.min!=null) value=Math.max(field.min,value);
        if(field.max!=null) value=Math.min(field.max,value);
        sendValue(field.key,value);
      }
    }
    if(group) action('selectgroup:'+group);
    dragMark=null;
  }
});
root.addEventListener('click',e=>{
  const toggle=e.target.closest('[data-picker-toggle]');
  if(toggle){
    if(toggle.getAttribute('aria-expanded')==='true') closePickers(); else openPicker(toggle);
    e.preventDefault(); e.stopPropagation();
    return;
  }
  const option=e.target.closest('[data-picker-option]');
  if(option){
    sendValue(option.dataset.pickerOption, option.dataset.value);
    closePickers();
    e.preventDefault(); e.stopPropagation();
    return;
  }
  if(!e.target.closest('.cpw-picker')) closePickers();
});
root.addEventListener('keydown',e=>{
  const pickerRoot=e.target.closest('.cpw-picker');
  if(!pickerRoot) return;
  const toggle=pickerRoot.querySelector('[data-picker-toggle]');
  const options=Array.from(pickerRoot.querySelectorAll('[data-picker-option]'));
  const current=options.indexOf(e.target.closest('[data-picker-option]'));
  if(e.key==='Escape'){
    closePickers();
    if(toggle) toggle.focus();
    e.preventDefault();
  }else if((e.key==='ArrowDown'||e.key==='ArrowUp')&&e.target===toggle){
    openPicker(toggle);
    e.preventDefault();
  }else if(current>=0&&(e.key==='ArrowDown'||e.key==='ArrowUp'||e.key==='Home'||e.key==='End')){
    const next=e.key==='Home'?0:e.key==='End'?options.length-1:(current+(e.key==='ArrowDown'?1:options.length-1))%options.length;
    if(options[next]) options[next].focus();
    e.preventDefault();
  }
});
window.connectSettings=function(transport){
  if(bridge)return;
  new QWebChannel(transport,function(channel){
    bridge=channel.objects.settings;
    bridge.state(function(raw){try{const parsed=JSON.parse(raw);render(parsed.values||{});}catch(e){root.textContent='上下文设置加载失败';}});
  });
};
window.contextUpdate=function(next){render(next);};
window.contextTheme=function(css){const theme=document.getElementById('theme');if(theme)theme.textContent=css;};
window.addEventListener('resize',reportHeight);
if(window.qt&&qt.webChannelTransport)window.connectSettings(qt.webChannelTransport);
})();
"""


class ContextPipelinePage(SettingsWebPage):
    """Servo 驱动的上下文流水线工作台。配置由插件声明驱动，并应用于真实请求。"""

    def __init__(self, settings_card, parent=None):
        self.settings_card = settings_card
        self.registry = context_editor
        self.page = "steps"
        self.stage = "ingest"
        self.draft = self.registry.get_layout()
        self.selected_tier = ""
        self._sample_choice = "auto"
        self._comparison_sample = ""
        self.selected_group = ""
        self._message = ""
        self._preview_temp_dir: TemporaryDirectory | None = None
        self._saved_values = self._load_settings()
        self._draft_values = dict(self._saved_values)
        super().__init__(
            {"sections": []},
            values_provider=self.snapshot,
            writers={"*": self._write_value},
            actions={"*": self._action},
            parent=parent,
        )
        self._reorder_refresh_timer = QTimer(self)
        self._reorder_refresh_timer.setSingleShot(True)
        self._reorder_refresh_timer.timeout.connect(self._update_js)
        # 显示网页首帧前保留空间，避免 Servo 初始化期间页面区域塌成零高。
        self.setMinimumHeight(320)

    @staticmethod
    def _threshold_groups() -> list[dict[str, Any]]:
        """从已启用插件的 config_schema 收集带 pipeline 声明的字段，按 group 分组。"""
        try:
            from ....dependencies import ui_settings

            return ui_settings.pipeline_groups()
        except Exception as exc:
            logger.warning(f"[ContextPipelinePage] 读取插件配置声明失败: {exc}")
            return []

    def _load_settings(self) -> dict[str, Any]:
        from ....dependencies import ui_settings

        return ui_settings.pipeline_values()

    def _thresholds(self, groups, values):
        return context_editor.thresholds(self._llm_config(), groups, values)

    def document(self):
        html = _document({}, extra_style=_STYLE, extra_script=_SCRIPT, auto_connect=False)
        fallback = (
            '<main id="root"><div class="cp-fallback"><section class="cp-fallback-card">'
            '<div class="cp-fallback-title">正在读取上下文流水线</div>'
            '<div class="cp-fallback-copy">正在连接本地设置视图并检查已启用的处理层。'
            '如果此提示持续不变，请重试打开本页或查看应用日志。</div>'
            '</section></div></main>'
        )
        return html.replace('<main id="root"></main>', fallback, 1)

    def snapshot(self):
        return {"sections": [], "values": self._state()}

    def reveal_setting(self, key: str) -> None:
        # 搜索只切换展示页。应用和撤销等动作只高亮，保留原来的草稿。
        if key in {"stage:ingest", "stage:send", "page:budget"}:
            self._action(key)
        elif key == "sample":
            self._action("stage:ingest")
        elif key == "resolver" or "::" in key:
            if "::" in key:
                plugin, _, field = key.partition("::")
                for group in self._threshold_groups():
                    if group["plugin"] == plugin and any(f.key == field for f in group["fields"]):
                        self.selected_group = group["id"]
                        break
            self._action("page:budget")
        super().reveal_setting(key)

    def refresh_runtime(self):
        if not self._dirty():
            self._draft_values = self._load_settings()
            self._saved_values = dict(self._draft_values)
        self._update_js()

    @staticmethod
    def _plugin_label(plugin_name: str, manifest: dict[str, Any] | None = None) -> str:
        """优先使用插件声明的本地化名称，避免把内部标识放进界面。"""
        from ....dependencies import ui_settings

        if isinstance(manifest, dict):
            label = ui_settings.manifest_label(manifest)
            if label and label != plugin_name:
                return label
        try:
            label = ui_settings.plugin_label(plugin_name)
            if label and label != plugin_name:
                return label
        except Exception:
            pass
        return "扩展插件"

    @staticmethod
    def _friendly_runtime_text(text: str, labels: dict[str, str]) -> str:
        """把策略和组件内部 ID 换成用户能识别的名称。"""
        if not text:
            return text
        import re

        return re.sub(r"[a-zA-Z0-9_.-]+", lambda m: labels.get(m[0], m[0]), text)

    def _display_labels(self, plan) -> dict[str, str]:
        labels = {}
        for tier, _source in plan.tiers.values():
            labels[tier.id] = getattr(tier, "label", "") or "上下文处理步骤"
        for resolver, _source in plan.resolvers.values():
            labels[resolver.id] = getattr(resolver, "label", "") or "上下文预算策略"
        try:
            from ....dependencies import component_switches

            labels.update(component_switches.context_labels())
        except Exception:
            pass
        for resolver, _source in plan.resolvers.values():
            for key in getattr(resolver, "required_tiers", ()):
                labels.setdefault(key, "未加载的处理步骤")
        if self.draft.resolver:
            labels.setdefault(self.draft.resolver, "所选策略")
        return labels

    @staticmethod
    def _source_label(source: str, labels: dict[str, str]) -> str:
        if not source:
            return "内置"
        plugin_name = source.removeprefix("plugin:")
        return labels.get(plugin_name) or ContextPipelinePage._plugin_label(plugin_name)

    def _unregistered_context_modules(
        self, registered_sources: dict[str, str], labels: dict[str, str] | None = None
    ) -> list[dict[str, Any]]:
        """列出未由所属插件提供的已安装层，并说明加载状态或 ID 冲突。"""
        try:
            from ....dependencies import component_switches

            titles = {key: getattr(tier, "label", "") for key, tier in self.registry.tiers().items()}
            modules = component_switches.missing_context_modules(registered_sources, titles, labels or {})
            for row in modules:
                row["status"] = self._friendly_runtime_text(row["status"], labels or {})
            return modules
        except Exception as exc:
            logger.warning(f"[ContextPipelinePage] 枚举已安装上下文层失败: {exc}")
            return []

    def _new_preview_artifact_root(self) -> Path | None:
        if self.stage != "ingest":
            self._clear_preview_artifacts()
            return None
        if self._preview_temp_dir is None:
            self._preview_temp_dir = TemporaryDirectory(prefix="drifox-context-preview-")
        root = Path(self._preview_temp_dir.name)
        projects = root / "projects"
        if projects.exists():
            shutil.rmtree(projects)
        return root

    def _clear_preview_artifacts(self) -> None:
        temp_dir = self._preview_temp_dir
        self._preview_temp_dir = None
        if temp_dir is not None:
            temp_dir.cleanup()

    def closeEvent(self, a0):
        self._clear_preview_artifacts()
        super().closeEvent(a0)

    def _llm_config(self) -> dict[str, Any]:
        widget = self.settings_card
        while widget is not None:
            getter = getattr(widget, "_get_current_model_config", None)
            if callable(getter):
                try:
                    config = getter()
                    return config if isinstance(config, dict) else {}
                except Exception:
                    break
            widget = widget.parentWidget()
        return {"模型名称": "gpt-4", "context_limit": 8192}

    def _state(self):
        groups = self._threshold_groups()
        values = self._draft_values
        window, effective, lines = self._thresholds(groups, values)
        plan = self.registry.describe(self.stage, self.draft)
        if self.selected_tier not in {tier.id for tier in plan.chain}:
            self.selected_tier = ""
        group_ids = [group["id"] for group in groups]
        if self.selected_group not in group_ids:
            self.selected_group = group_ids[0] if group_ids else ""
        registered_sources = {key: source for key, (_tier, source) in plan.tiers.items()}
        display_labels = self._display_labels(plan)
        installed_unregistered = self._unregistered_context_modules(registered_sources, display_labels)
        stages = []
        for key, label in (("ingest", "工具结果入库"), ("send", "发送前")):
            current = self.registry.describe(key, self.draft)
            active = {tier.id: tier for tier in current.chain}
            active_ids = [tier.id for tier in current.chain]
            all_items = list(current.tiers.values())
            source_by_id = {tier.id: source for tier, source in all_items}
            rows = []
            ordered = list(current.chain)
            ordered.extend(sorted(
                (tier for tier, _source in all_items
                 if tier.id not in active and key in tuple(getattr(tier, "stages", ()))),
                key=lambda t: t.order,
            ))
            stage_labels = {"ingest": "工具结果入库", "send": "发送前", "ui": "界面估算"}
            for tier in ordered:
                tier_active = tier.id in active
                tier_stages = tuple(getattr(tier, "stages", ()))
                supported_stages = [stage for stage in stage_labels if stage in tier_stages]
                stage_supported = key in tier_stages
                supported_labels = "、".join(stage_labels[stage] for stage in supported_stages)
                reason = current.inactive.get(tier.id, "")
                can_add = False
                if stage_supported and not tier_active:
                    proposed = self._with_module(tier.id, current)
                    proposed_plan = self.registry.describe(key, proposed)
                    can_add = any(candidate.id == tier.id for candidate in proposed_plan.chain)
                    reason = proposed_plan.inactive.get(tier.id, reason)
                if reason.startswith("由 "):
                    for other in current.chain:
                        if tier.id in getattr(other, "replaces", ()):
                            reason = f"由「{other.label}」替代"
                reason = self._friendly_runtime_text(reason, display_labels)
                if tier_active:
                    status = "已在流水线"
                elif not stage_supported:
                    status = f"仅支持 {supported_labels} 阶段" if supported_labels else "未声明支持阶段"
                elif can_add:
                    status = "已停用，可加入当前阶段"
                else:
                    status = reason or "当前阶段未运行"
                source = source_by_id.get(tier.id, "")
                rows.append({
                    "id": tier.id,
                    "label": getattr(tier, "label", tier.id),
                    "description": getattr(tier, "description", ""),
                    "active": tier_active,
                    "enabled": tier.id not in self.draft.excluded,
                    "can_add": can_add,
                    "can_up": tier_active and self._can_move(key, active_ids, active_ids.index(tier.id), -1),
                    "can_down": tier_active and self._can_move(key, active_ids, active_ids.index(tier.id), 1),
                    "selected": tier.id == self.selected_tier,
                    "status": status,
                    "source_label": self._source_label(source, display_labels),
                    "registered": True,
                })
            rows.extend(installed_unregistered)
            stages.append({
                "id": key,
                "label": label,
                "items": rows,
                "note": f"{len(current.chain)} 个运行步骤 · 按依赖与顺序执行",
            })
        resolvers = []
        for key, (resolver, _source) in sorted(plan.resolvers.items()):
            missing = [name for name in getattr(resolver, "required_tiers", ()) if name not in plan.tiers or name in self.draft.excluded]
            resolvers.append({
                "id": key,
                "label": getattr(resolver, "label", key),
                "missing": ", ".join(display_labels.get(name) or "上下文处理步骤" for name in missing),
            })
        preview = self._preview(plan)
        unit_fields = {
            (group["plugin"], str(field.pipeline.get("unit_field")))
            for group in groups
            for field in group["fields"]
            if field.pipeline.get("unit_field")
        }
        return {
            "page": self.page,
            "stage": self.stage,
            "dirty": self._dirty(),
            "selected_tier": self.selected_tier,
            "selected_group": self.selected_group,
            "stages": stages,
            "groups": [
                {
                    "id": group["id"],
                    "label": group["label"],
                    "plugin": group["plugin"],
                    "source": group["source"],
                    "fields": [
                        {
                            "key": f"{group['plugin']}::{field.key}",
                            "label": field.label,
                            "type": field.type,
                            "value": values.get(f"{group['plugin']}::{field.key}", field.default),
                            "percent_value": context_editor.percent_value(group, field, values, window),
                            "min": field.min,
                            "max": field.max,
                            "options": [{"value": v, "label": l} for v, l in field.options],
                            "role": field.pipeline.get("role"),
                            "scale": field.pipeline.get("scale", ""),
                            "of": field.pipeline.get("of", ""),
                            "description": field.description,
                        }
                        for field in group["fields"]
                        if not (field.pipeline.get("role") == "plain" and (group["plugin"], field.key) in unit_fields)
                    ],
                    "line": next((line for line in lines if line["group"] == group["id"]), None),
                }
                for group in groups
            ],
            "lines": lines,
            "resolvers": [{"id": "", "label": "自动选择", "missing": ""}, *resolvers],
            "resolver": self.draft.resolver,
            "reason": self._friendly_runtime_text(plan.reason, display_labels),
            "window": window,
            "effective_window": effective,
            "preview": preview,
            "sample_tokens": preview.get("sample_tokens", 0),
            "message": self._message,
        }

    def _project_sample(self, plan):
        sample = self.__dict__.get("_sample_context")
        projection = context_editor.project_sample(
            self.stage, plan, self._llm_config() or {"模型名称": "gpt-4", "context_limit": 8192},
            self.selected_tier, self.__dict__.get("_sample_choice", "auto"),
            self.__dict__.get("_comparison_sample", ""), sample() if sample else None,
            self._new_preview_artifact_root() if self.stage == "ingest" else None,
        )
        self._sample_choice = projection["sample_choice"]
        return projection

    def _preview(self, plan):
        try:
            return self._project_sample(plan)
        except Exception as exc:
            return {
                "title": "样例试跑失败",
                "summary": f"{type(exc).__name__}: {exc}",
                "failed": True,
                "metrics": [],
            }

    def _dirty(self):
        return self.draft != self.registry.get_layout() or self._draft_values != self._saved_values

    def _update_js(self):
        timer = self.__dict__.get("_reorder_refresh_timer")
        if timer is not None and timer.isActive():
            timer.stop()
        if self._view is not None:
            self.call_js("contextUpdate", self._state())

    def _field_by_key(self, key: str):
        plugin, _, field_key = key.partition("::")
        for group in self._threshold_groups():
            if group["plugin"] != plugin:
                continue
            for field in group["fields"]:
                if field.key == field_key:
                    return field
        return None

    def _write_value(self, key, raw):
        try:
            value = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            value = raw
        if key == "preview_sample":
            self._comparison_sample = ""
            self._sample_choice = str(value)
            self._update_js()
            return
        if key == "resolver":
            self.draft = replace(self.draft, resolver=str(value or ""))
        elif key in self._draft_values:
            field = self._field_by_key(key)
            updates = context_editor.draft_changes(key, value, field, self._draft_values.get(key))
            if not updates:
                return
            self._draft_values.update(updates)
        else:
            return
        self._message = "已更新草稿。阈值应用后参与试跑和后续请求。" if self._dirty() else ""
        self._update_js()

    def _with_module(self, key, plan):
        active = [t.id for t in plan.chain]
        rest = [k for k in self.draft.order if k not in active and k != key]
        if key not in plan.tiers:
            return self.draft
        tier = plan.tiers[key][0]
        ordered = context_editor.ordered_tiers([*plan.chain, tier], active)
        return replace(
            self.draft,
            excluded=tuple(k for k in self.draft.excluded if k != key),
            order=tuple(rest + [t.id for t in ordered]),
        )

    def _action(self, action):
        self._message = ""
        if action.startswith(("stage:", "page:", "toggle:", "reset", "move:")):
            self._comparison_sample = ""
        if action.startswith("page:"):
            next_page = action.split(":", 1)[1]
            if next_page in ("steps", "budget"):
                self.page = next_page
                if next_page == "budget":
                    self._clear_preview_artifacts()
                    self._sample_choice = "auto"
                    self.stage = "send"
                    self.selected_tier = ""
        elif action.startswith("stage:"):
            next_stage = action.split(":", 1)[1]
            if next_stage in ("ingest", "send"):
                if next_stage != "ingest":
                    self._clear_preview_artifacts()
                self._sample_choice = "auto"
                self.stage = next_stage
                self.page = "steps"
                self.selected_tier = ""
        elif action.startswith("jump:"):
            if not self.__dict__.get("_comparison_sample"):
                self._comparison_sample = "system:"
            self.selected_tier = action.split(":", 1)[1]
        elif action.startswith("select:"):
            self.page = "steps"
            if action == "select:":
                self._comparison_sample = self.__dict__.get("_comparison_sample") or self.selected_tier
            else:
                self._comparison_sample = ""
            self.selected_tier = action.split(":", 1)[1]
        elif action.startswith("selectgroup:"):
            self.selected_group = action.split(":", 1)[1]
        elif action.startswith("toggle:"):
            key = action.split(":", 1)[1]
            plan = self.registry.describe(self.stage, self.draft)
            if any(t.id == key for t in plan.chain):
                self.draft = replace(self.draft, excluded=tuple(sorted((*self.draft.excluded, key))))
                self.selected_tier = ""
            else:
                proposed = self._with_module(key, plan)
                if any(t.id == key for t in self.registry.describe(self.stage, proposed).chain):
                    self.draft = proposed
                    self.selected_tier = key
                    self._sample_choice = "auto"
        elif action.startswith("move:"):
            value = action.split(":", 1)[1]
            key, delta_raw = value.rsplit(":", 1)
            self._move(key, int(delta_raw))
        elif action.startswith("reorder:"):
            requested = [item for item in action.split(":", 1)[1].split("|") if item]
            active = [tier.id for tier in self.registry.describe(self.stage, self.draft).chain]
            if len(requested) == len(active) and set(requested) == set(active):
                previous = self.draft
                self._reorder(requested)
                if self.draft != previous:
                    # 鼠标松开时先让浏览器完成位置动画，再重算样例并同步全部状态。
                    self._reorder_refresh_timer.start(220)
                    return
        elif action == "reset":
            self.draft = self.registry.get_layout()
            self._draft_values = dict(self._saved_values)
            self.selected_tier = ""
            self._message = "已撤销未应用的改动。"
        elif action == "apply":
            self._apply()
        self._update_js()

    def _can_move(self, stage, ids, index, delta):
        target = index + delta
        if not 0 <= target < len(ids):
            return False
        swapped = list(ids)
        swapped[index], swapped[target] = swapped[target], swapped[index]
        rest = [value for value in self.draft.order if value not in swapped]
        proposed = replace(self.draft, order=tuple(rest + swapped))
        chain = self.registry.describe(stage, proposed).chain
        return [tier.id for tier in chain] == swapped

    def _move(self, key, delta):
        ids = [tier.id for tier in self.registry.describe(self.stage, self.draft).chain]
        if key not in ids:
            return
        index = ids.index(key)
        target = index + delta
        if not 0 <= target < len(ids):
            return
        ids[index], ids[target] = ids[target], ids[index]
        self._reorder(ids)
        self.selected_tier = key

    def _reorder(self, ids):
        rest = [value for value in self.draft.order if value not in ids]
        proposed = replace(self.draft, order=tuple(rest + ids))
        chain = self.registry.describe(self.stage, proposed).chain
        if [tier.id for tier in chain] != ids:
            self._message = "模块有先后依赖，保留原顺序。"
            return
        self.draft = proposed

    def _apply(self):
        from ....dependencies import ui_settings

        by_plugin: dict[str, dict[str, str]] = {}
        for key, value in self._draft_values.items():
            if value == self._saved_values.get(key):
                continue
            plugin, _, field_key = key.partition("::")
            if not plugin or not field_key:
                continue
            by_plugin.setdefault(plugin, {})[field_key] = str(value)
        for plugin, payload in by_plugin.items():
            if not ui_settings.save_pipeline_fields(plugin, payload):
                self._message = f"保存「{self._plugin_label(plugin)}」配置失败，请检查日志。"
                return
        if not self.registry.apply_layout(self.draft):
            self._message = "保存流水线布局失败，流水线尚未应用。"
            return
        self._saved_values = dict(self._draft_values)
        self._message = "已应用 · 后续上下文投影将采用新策略。"
