from __future__ import annotations

import copy
import json
import shutil
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from loguru import logger

from app.plugins.registries.context_policy_registry import ContextPolicyRegistry
from app.widgets.cards.settings.web_settings_page import SettingsWebPage, _document


_STYLE = r"""
#root { min-height:100vh; padding: 12px 14px 18px; color:var(--text); background:var(--panel); }
.cp-fallback { min-height:55vh; display:grid; place-items:center; text-align:center; color:var(--text-secondary); }
.cp-fallback-card { max-width:420px; padding:22px 26px; border:1px solid var(--border); border-radius:14px; background:var(--panel); }
.cp-fallback-title { color:var(--text); font-size:1.05em; font-weight:650; }
.cp-fallback-copy { margin-top:8px; font-size:.84em; line-height:1.55; }
* { box-sizing:border-box; }
.cp { --red:#e35b68; --amber:#e7a23c; display:flex; flex-direction:column; gap:14px; max-width:1120px; margin:0 auto; animation:rise .42s cubic-bezier(.2,.75,.2,1) both; }
@keyframes rise { from { opacity:0; transform:translateY(9px) } to { opacity:1; transform:none } }
.cp-top { display:flex; align-items:flex-start; gap:14px; flex-wrap:wrap; }
.cp-heading { flex:1 1 270px; min-width:0; }
.cp-eyebrow { color:var(--accent); font:600 .72em ui-monospace,monospace; letter-spacing:.16em; text-transform:uppercase; }
.cp h1 { margin:3px 0 3px; font-size:1.55em; line-height:1.2; font-weight:700; letter-spacing:-.035em; }
.cp-sub { color:var(--text-secondary); font-size:.88em; line-height:1.45; }
.cp-actions { display:flex; gap:8px; align-items:center; }
.cp-btn { border:1px solid var(--border); border-radius:9px; background:transparent; color:var(--text); min-height:34px; padding:0 13px; font-size:.84em; font-weight:600; font-family:inherit; cursor:pointer; transition:transform .18s, background .18s, border-color .18s, opacity .18s; }
.cp-btn:hover { background:var(--hover); border-color:var(--border-strong); transform:translateY(-1px); }
.cp-btn:active { transform:scale(.98); }
.cp-btn.primary { border-color:var(--accent); background:var(--accent); color:var(--switch-knob); }
.cp-btn.primary:hover { filter:brightness(1.08); }
.cp-btn:disabled { opacity:.42; cursor:default; transform:none; }
.cp-card { border:1px solid var(--border); border-radius:14px; background:color-mix(in srgb, var(--panel) 52%, transparent); overflow:hidden; }
.cp-budget { padding:15px 17px 13px; position:relative; z-index:5; overflow:visible; }
.cp-budget::before { content:""; position:absolute; inset:0 auto 0 0; width:3px; background:var(--accent); opacity:.8; }
.cp-budget-head { display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap; }
.cp-kicker { color:var(--text-muted); font-size:.74em; letter-spacing:.08em; text-transform:uppercase; }
.cp-window { font:600 .88em ui-monospace,monospace; font-variant-numeric:tabular-nums; }
.cp-fields { display:grid; grid-template-columns:repeat(3,minmax(145px,1fr)); gap:9px; margin-top:13px; }
.cp-field { min-width:0; display:flex; align-items:center; justify-content:space-between; gap:7px; padding:8px 10px; border:1px solid var(--border); border-radius:9px; background:var(--sunken); }
.cp-field label { color:var(--text-secondary); font-size:.77em; white-space:nowrap; }
.cp-field input { width:105px; min-width:0; max-width:58%; height:29px; padding:0 7px; border-radius:6px; border:1px solid var(--border); background:var(--panel); color:var(--text); font-size:.84em; font-weight:500; font-family:inherit; outline:none; }
.cp-field input:focus { border-color:var(--accent); box-shadow:0 0 0 2px color-mix(in srgb,var(--accent) 20%,transparent); }
.cp-picker { position:relative; min-width:0; }
.cp-field .cp-picker { width:105px; max-width:58%; flex:0 1 105px; }
.cp-picker-trigger { display:flex; align-items:center; justify-content:space-between; gap:8px; width:100%; min-width:0; height:29px; padding:0 8px; border:1px solid var(--border); border-radius:7px; background:var(--panel); color:var(--text); font-family:inherit; font-size:.82em; font-weight:500; line-height:1.2; text-align:left; cursor:pointer; }
.cp-picker-trigger:hover,.cp-picker-trigger[aria-expanded=true] { border-color:var(--accent); }
.cp-picker-trigger:focus-visible,.cp-picker-option:focus-visible { outline:2px solid color-mix(in srgb,var(--accent) 60%,transparent); outline-offset:1px; }
.cp-picker-trigger span { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.cp-picker-trigger::after { content:""; flex:none; width:7px; height:7px; border-right:1.5px solid currentColor; border-bottom:1.5px solid currentColor; transform:translateY(-2px) rotate(45deg); transition:transform .16s; }
.cp-picker-trigger[aria-expanded=true]::after { transform:translateY(2px) rotate(225deg); }
.cp-picker-menu { position:absolute; top:calc(100% + 5px); left:0; z-index:50; display:flex; flex-direction:column; gap:2px; min-width:100%; max-width:min(320px,80vw); max-height:240px; overflow:auto; padding:5px; border:1px solid var(--border); border-radius:10px; background:var(--panel); box-shadow:0 12px 32px rgba(0,0,0,.22); }
.cp-picker-menu.edge-right { box-shadow:-10px 12px 24px -12px rgba(0,0,0,.28); }
.cp-picker-menu[hidden] { display:none; }
.cp-picker-option { display:flex; align-items:center; gap:8px; min-height:32px; padding:6px 9px; border:0; border-radius:6px; background:transparent; color:var(--text-secondary); font-family:inherit; font-size:.82em; font-weight:500; line-height:1.35; text-align:left; white-space:normal; cursor:pointer; }
.cp-picker-option:hover,.cp-picker-option[aria-selected=true] { background:var(--selected); color:var(--text); }
.cp-picker-option[aria-selected=true]::after { content:"✓"; margin-left:auto; color:var(--accent); }
.cp-scale-wrap { margin:14px 2px 1px; }
.cp-scale { height:13px; border-radius:9px; position:relative; background:var(--hover); box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--border) 70%,transparent); }
.cp-fill { height:100%; width:0; border-radius:inherit; background:linear-gradient(90deg,color-mix(in srgb,var(--accent) 55%,transparent),var(--accent)); transition:width .55s cubic-bezier(.2,.75,.2,1); }
.cp-mark { position:absolute; top:-7px; width:2px; height:27px; transition:left .45s cubic-bezier(.2,.75,.2,1); }
.cp-mark::before { content:""; position:absolute; left:-4px; top:-2px; width:10px; height:10px; border-radius:50%; background:currentColor; box-shadow:0 0 0 3px color-mix(in srgb,currentColor 17%,transparent); }
.cp-mark.compact { color:var(--red); background:var(--red); }
.cp-mark.handoff { color:var(--amber); background:repeating-linear-gradient(to bottom,var(--amber) 0 4px,transparent 4px 7px); }
.cp-scale-labels { display:flex; justify-content:space-between; margin-top:7px; color:var(--text-muted); font:.7em ui-monospace,monospace; }
.cp-caption { margin-top:9px; color:var(--text-secondary); font-size:.79em; line-height:1.5; }
.cp-caption.warning { color:#e35b68; }
.cp-caption b { color:var(--text); font-variant-numeric:tabular-nums; }
.cp-key { display:inline-flex; align-items:center; gap:5px; margin-right:12px; }
.cp-dot { width:7px; height:7px; display:inline-block; border-radius:50%; background:var(--red); }
.cp-dot.amber { background:var(--amber); }
.cp-strategy { display:flex; align-items:center; gap:9px; flex-wrap:wrap; padding:11px 14px; position:relative; z-index:4; overflow:visible; }
.cp-strategy label { color:var(--text-secondary); font-size:.8em; }
.cp-strategy .cp-picker { flex:0 1 260px; min-width:180px; }
.cp-strategy .cp-picker-trigger { height:33px; padding:0 10px; font-size:.84em; }
.cp-reason { flex:1 1 180px; color:var(--text-muted); font-size:.78em; line-height:1.4; }
.cp-live { margin-left:auto; color:var(--text-muted); font:.72em ui-monospace,monospace; white-space:nowrap; }
.cp-live i { display:inline-block; width:7px; height:7px; margin-right:6px; border-radius:50%; background:#55bd88; box-shadow:0 0 0 3px color-mix(in srgb,#55bd88 15%,transparent); }
.cp-stage-head { display:flex; align-items:center; gap:12px; flex-wrap:wrap; }
.cp-tabs { display:flex; padding:3px; gap:3px; border:1px solid var(--border); border-radius:10px; background:var(--sunken); }
.cp-tab { border:0; border-radius:7px; background:transparent; color:var(--text-muted); padding:7px 12px; font-size:.8em; font-weight:600; font-family:inherit; cursor:pointer; transition:color .18s,background .18s,transform .18s; }
.cp-tab:hover { color:var(--text); }
.cp-tab[aria-selected=true] { background:var(--selected); color:var(--text); box-shadow:0 1px 4px rgba(0,0,0,.12); }
.cp-stage-label { color:var(--text-muted); font-size:.78em; }
.cp-chain { display:flex; flex-direction:column; gap:8px; }
.cp-step { position:relative; display:grid; grid-template-columns:36px minmax(0,1fr) minmax(92px,auto) auto; align-items:center; gap:10px; padding:10px 11px; border:1px solid var(--border); border-radius:11px; background:color-mix(in srgb,var(--panel) 42%,transparent); opacity:0; transform:translateY(6px); animation:stepIn .35s cubic-bezier(.2,.75,.2,1) forwards; animation-delay:var(--delay,0ms); transition:border-color .2s,background .2s,transform .2s; }
@keyframes stepIn { to { opacity:1; transform:translateY(0) } }
.cp-step:hover { border-color:color-mix(in srgb,var(--accent) 48%,var(--border)); transform:translateY(-1px); }
.cp-step.selected { border-color:color-mix(in srgb,var(--accent) 65%,var(--border)); background:color-mix(in srgb,var(--accent) 8%,var(--panel)); }
.cp-step.inactive { opacity:.65; }
.cp-number { width:30px; height:30px; display:grid; place-items:center; border-radius:9px; color:var(--text-secondary); background:var(--hover); font:600 .75em ui-monospace,monospace; }
.cp-step.active .cp-number { color:var(--switch-knob); background:var(--accent); }
.cp-step-copy { min-width:0; cursor:pointer; }
.cp-step-name { font-size:.88em; font-weight:650; line-height:1.25; }
.cp-step-desc { margin-top:3px; color:var(--text-muted); font-size:.75em; line-height:1.4; }
.cp-status { max-width:175px; text-align:right; color:var(--text-muted); font:.68em ui-monospace,monospace; overflow-wrap:anywhere; }
.cp-status.on { color:#58b987; }
.cp-status.off { color:var(--text-muted); }
.cp-step-actions { display:flex; gap:4px; align-items:center; }
.cp-icon-btn { width:28px;height:28px;padding:0;border:1px solid transparent;border-radius:7px;background:transparent;color:var(--text-secondary);cursor:pointer;transition:background .16s,color .16s,border .16s; }
.cp-icon-btn:hover { border-color:var(--border);background:var(--hover);color:var(--text); }
.cp-icon-btn:disabled { opacity:.3; cursor:default; }
.cp-icon-btn.toggle { color:var(--text); background:var(--hover); }
.cp-connector { width:1px;height:8px;margin:-8px auto;background:var(--border); }
.cp-empty { padding:23px 16px; border:1px dashed var(--border); border-radius:11px; color:var(--text-muted); text-align:center; font-size:.84em; }
.cp-stage-note { display:flex; align-items:flex-start; gap:9px; padding:9px 11px; border-radius:9px; color:var(--text-secondary); background:var(--sunken); font-size:.76em; line-height:1.45; }
.cp-stage-note b { color:var(--text); }
.cp-lower { display:grid; grid-template-columns:minmax(210px,.75fr) minmax(0,1.65fr); gap:10px; align-items:stretch; }
.cp-summary { padding:13px 14px; }
.cp-summary h3,.cp-diff-head h3 { margin:0; font-size:.88em; font-weight:650; }
.cp-summary p { margin:7px 0 0; color:var(--text-secondary); font-size:.77em; line-height:1.5; }
.cp-metrics { display:flex; gap:7px; flex-wrap:wrap; margin-top:10px; }
.cp-metric { padding:5px 7px; border-radius:6px; background:var(--sunken); color:var(--text-secondary); font:.69em ui-monospace,monospace; }
.cp-diff { min-width:0; overflow:hidden; }
.cp-diff-head { display:flex; justify-content:space-between; align-items:center; gap:10px; padding:11px 13px; border-bottom:1px solid var(--border); }
.cp-diff-head span { color:var(--text-muted); font:.7em ui-monospace,monospace; }
.cp-diff-tabs { display:flex; gap:5px; }
.cp-diff-tab { border:0;border-radius:6px;padding:5px 8px;background:transparent;color:var(--text-muted);font-size:.72em; font-family:inherit;cursor:pointer; }
.cp-diff-tab[aria-selected=true] { background:var(--selected); color:var(--text); }
.cp-code { height:190px; overflow:auto; margin:0; padding:10px 12px; color:var(--text-secondary); background:var(--sunken); font:.71em/1.55 ui-monospace,SFMono-Regular,monospace; white-space:pre-wrap; overflow-wrap:anywhere; tab-size:2; }
.cp-code .add { color:#65bc87; background:color-mix(in srgb,#65bc87 10%,transparent); }
.cp-code .del { color:#ee7780; background:color-mix(in srgb,#ee7780 10%,transparent); }
.cp-toast { min-height:0; color:var(--text-muted); font-size:.75em; transition:opacity .2s; }
.cp-toast:empty { display:none; }
.cp { gap:11px; }
.cp-top { align-items:center; }
.cp h1 { font-size:1.42em; }
.cp-sub { max-width:680px; }
.cp-intro { display:flex; align-items:center; justify-content:space-between; gap:10px; flex-wrap:wrap; color:var(--text-secondary); font-size:.82em; }
.cp-intro b { color:var(--text); font-size:1.08em; margin-right:6px; }
.cp-scope { color:var(--text-muted); font-size:.9em; }
.cp-axis-board { padding:15px; }
.cp-board-head { display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; }
.cp-board-title h2 { margin:0; font-size:1.05em; }
.cp-board-title p { margin:4px 0 0; color:var(--text-muted); font-size:.76em; }
.cp-total { display:flex; align-items:center; gap:9px; flex-wrap:wrap; }
.cp-total-box { padding:7px 10px; border:1px solid var(--border); border-radius:9px; background:var(--sunken); }
.cp-total-box small { display:block; color:var(--text-muted); font-size:.68em; }
.cp-total-box b { color:var(--text); font:650 .9em ui-monospace,monospace; }
.cp-total-arrow { color:var(--text-muted); font-size:1.1em; }
.cp-saving { color:#4ab783; font:650 .82em ui-monospace,monospace; }
.cp-saving.growth { color:#e58a51; }
.cp-meter-pair { display:grid; grid-template-columns:1fr 1fr; gap:12px; margin-top:14px; }
.cp-meter { min-width:0; }
.cp-meter-head { display:flex; align-items:center; justify-content:space-between; gap:8px; margin-bottom:5px; color:var(--text-secondary); font-size:.73em; }
.cp-meter-head b { color:var(--text); font:600 .75em ui-monospace,monospace; }
.cp-track { position:relative; height:17px; overflow:visible; border-radius:6px; background:var(--hover); box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--border) 70%,transparent); }
.cp-track-fill { display:flex; height:100%; overflow:hidden; border-radius:inherit; transition:width .42s cubic-bezier(.2,.75,.2,1); }
.cp-segment { min-width:2px; height:100%; transition:width .42s cubic-bezier(.2,.75,.2,1); }
.cp-segment.system { background:#94a3b8; }
.cp-segment.user { background:#4d8ff0; }
.cp-segment.assistant { background:#9975db; }
.cp-segment.tool-call { background:#e6a23c; }
.cp-segment.tool-result { background:#42ae9a; }
.cp-track-tick { position:absolute; top:-4px; bottom:-4px; width:2px; z-index:2; transition:left .35s ease,transform .2s,opacity .2s; }
.cp-track-tick.compact { background:var(--red); }
.cp-track-tick.handoff { background:var(--amber); }
.cp-track-tick.checkpoint { width:9px; height:9px; top:50%; bottom:auto; border:2px solid var(--panel); border-radius:50%; background:var(--accent); cursor:pointer; transform:translate(-50%,-50%); }
.cp-track-tick.checkpoint:hover,.cp-track-tick.checkpoint.selected { z-index:5; width:13px; height:13px; box-shadow:0 0 0 3px color-mix(in srgb,var(--accent) 22%,transparent); }
.cp-meter-labels { display:flex; justify-content:space-between; gap:8px; margin-top:5px; color:var(--text-muted); font:.66em ui-monospace,monospace; }
.cp-legend { display:flex; align-items:center; gap:12px; flex-wrap:wrap; margin:13px 0 10px; }
.cp-legend-item { display:inline-flex; align-items:center; gap:5px; color:var(--text-secondary); font-size:.7em; }
.cp-legend-dot { width:8px; height:8px; border-radius:3px; background:#94a3b8; }
.cp-legend-dot.user { background:#4d8ff0; }
.cp-legend-dot.assistant { background:#9975db; }
.cp-legend-dot.tool-call { background:#e6a23c; }
.cp-legend-dot.tool-result { background:#42ae9a; }
.cp-legend-line { width:2px; height:12px; background:var(--red); }
.cp-legend-line.handoff { background:var(--amber); }
.cp-compare-tools { display:flex; align-items:center; justify-content:space-between; gap:10px; margin:10px 0 7px; }
.cp-compare-tools strong { font-size:.8em; }
.cp-view-switch { display:flex; gap:3px; padding:3px; border:1px solid var(--border); border-radius:8px; background:var(--sunken); }
.cp-view-btn { border:0; border-radius:6px; padding:5px 8px; background:transparent; color:var(--text-muted); font-family:inherit; font-size:.69em; font-weight:600; cursor:pointer; }
.cp-view-btn.active { background:var(--selected); color:var(--text); }
.cp-message-compare { display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1fr); gap:10px; }
.cp-message-column { min-width:0; border:1px solid var(--border); border-radius:10px; overflow:hidden; background:color-mix(in srgb,var(--panel) 62%,transparent); }
.cp-message-column.after { border-color:color-mix(in srgb,var(--accent) 35%,var(--border)); }
.cp-message-head { display:flex; align-items:center; justify-content:space-between; gap:8px; padding:8px 10px; border-bottom:1px solid var(--border); font-size:.76em; font-weight:650; }
.cp-message-head span { color:var(--text-muted); font:500 .72em ui-monospace,monospace; }
.cp-message-list { display:flex; flex-direction:column; gap:6px; max-height:320px; overflow:auto; padding:8px; }
.cp-message { min-width:0; padding:7px 9px; border:1px solid color-mix(in srgb,var(--border) 75%,transparent); border-left:3px solid #94a3b8; border-radius:7px; background:color-mix(in srgb,var(--panel) 78%,transparent); }
.cp-message { cursor:pointer; transition:border-color .18s,background .18s; }
.cp-message:hover,.cp-message.expanded { border-color:color-mix(in srgb,var(--accent) 46%,var(--border)); }
.cp-message.expanded .cp-message-body { display:block; overflow:visible; white-space:pre-wrap; -webkit-line-clamp:unset; }
.cp-message-hint { display:block; margin-top:4px; color:var(--accent); font-size:.63em; }
.cp-message.user { border-left-color:#4d8ff0; }
.cp-message.assistant { border-left-color:#9975db; }
.cp-message.tool-call { border-left-color:#e6a23c; }
.cp-message.tool-result { border-left-color:#42ae9a; }
.cp-message.system { border-left-color:#94a3b8; }
.cp-message-heading { display:flex; align-items:center; justify-content:space-between; gap:8px; margin-bottom:3px; }
.cp-message-heading b { color:var(--text); font-size:.73em; }
.cp-message-heading span { color:var(--text-muted); font:500 .65em ui-monospace,monospace; white-space:nowrap; }
.cp-message-body { display:-webkit-box; overflow:hidden; color:var(--text-secondary); font-size:.72em; line-height:1.4; overflow-wrap:anywhere; -webkit-box-orient:vertical; -webkit-line-clamp:3; }
.cp-workbench { display:grid; grid-template-columns:minmax(0,1fr) minmax(210px,.65fr); gap:11px; align-items:start; }
.cp-pipeline-card,.cp-available-card { min-width:0; padding:12px; }
.cp-section-title { display:flex; align-items:baseline; justify-content:space-between; gap:8px; margin:0 0 9px; }
.cp-section-title h3 { margin:0; font-size:.88em; }
.cp-section-title span { color:var(--text-muted); font-size:.69em; }
.cp-module-list,.cp-available-list { display:flex; flex-direction:column; gap:5px; }
.cp-module { display:grid; grid-template-columns:24px minmax(0,1fr) auto; align-items:center; gap:8px; min-width:0; padding:8px 9px; border:1px solid var(--border); border-radius:9px; background:color-mix(in srgb,var(--panel) 65%,transparent); transition:border-color .18s,background .18s,transform .18s,opacity .18s; }
.cp-module:hover,.cp-module.selected { border-color:color-mix(in srgb,var(--accent) 65%,var(--border)); background:color-mix(in srgb,var(--accent) 8%,var(--panel)); }
.cp-module.dragging { opacity:.4; transform:scale(.985); }
.cp-module.drop-target { border-top:3px solid var(--accent); }
.cp-grip { color:var(--text-muted); text-align:center; font-size:1.05em; cursor:grab; user-select:none; }
.cp-module-copy { min-width:0; cursor:pointer; }
.cp-module-name { color:var(--text); font-size:.78em; font-weight:650; }
.cp-module-desc { overflow:hidden; margin-top:2px; color:var(--text-muted); font-size:.66em; text-overflow:ellipsis; white-space:nowrap; }
.cp-module-actions { display:flex; align-items:center; gap:3px; }
.cp-module-actions .cp-icon-btn { width:25px; height:25px; }
.cp-module-actions .cp-icon-btn.toggle { color:#58b987; }
.cp-boundary { display:grid; grid-template-columns:24px minmax(0,1fr) auto; align-items:center; gap:8px; width:100%; min-height:26px; padding:0; border:0; background:transparent; color:var(--text-muted); text-align:left; cursor:pointer; }
.cp-boundary-line { height:1px; background:color-mix(in srgb,var(--accent) 45%,var(--border)); transition:height .18s,background .18s,box-shadow .18s; }
.cp-boundary.selected .cp-boundary-line { height:2px; background:var(--accent); box-shadow:0 0 0 3px color-mix(in srgb,var(--accent) 14%,transparent); }
.cp-boundary-label { font-size:.64em; }
.cp-boundary-tokens { font:500 .64em ui-monospace,monospace; white-space:nowrap; }
.cp-module-empty { padding:14px 10px; border:1px dashed var(--border); border-radius:9px; color:var(--text-muted); font-size:.75em; text-align:center; }
.cp-available-list { max-height:470px; overflow:auto; padding-right:2px; }
.cp-available-group { display:flex; flex-direction:column; gap:5px; }
.cp-available-group + .cp-available-group { margin-top:11px; padding-top:10px; border-top:1px solid var(--border); }
.cp-available-group-title { display:flex; justify-content:space-between; gap:8px; margin:0 2px 2px; color:var(--text-secondary); font-size:.68em; font-weight:650; }
.cp-available-group-title span { color:var(--text-muted); font:500 .95em ui-monospace,monospace; }
.cp-available-item { display:flex; align-items:center; justify-content:space-between; gap:8px; padding:7px 8px; border:1px solid var(--border); border-radius:8px; }
.cp-available-item.blocked { background:color-mix(in srgb,var(--sunken) 55%,transparent); }
.cp-available-item b { font-size:.73em; }
.cp-available-item small { display:block; margin-top:2px; color:var(--text-muted); font-size:.64em; line-height:1.35; }
.cp-available-item .cp-available-status { color:var(--text-secondary); }
.cp-add-btn { flex:none; border:1px solid var(--border); border-radius:6px; padding:4px 7px; background:var(--sunken); color:var(--text); font-family:inherit; font-size:.68em; font-weight:600; cursor:pointer; }
.cp-unavailable { flex:none; color:var(--text-muted); font-size:.65em; white-space:nowrap; }
.cp-selected-change { margin-top:9px; padding:8px 9px; border-radius:8px; background:var(--sunken); color:var(--text-secondary); font-size:.72em; line-height:1.45; }
.cp-selected-change b { color:var(--text); }
.cp-settings { border:1px solid var(--border); border-radius:11px; background:color-mix(in srgb,var(--panel) 55%,transparent); }
.cp-settings summary { padding:9px 12px; color:var(--text-secondary); font-size:.76em; font-weight:600; cursor:pointer; }
.cp-settings[open] .cp-budget { border:0; border-top:1px solid var(--border); border-radius:0 0 11px 11px; }
.cp-settings .cp-strategy { border:0; border-top:1px solid var(--border); border-radius:0; }
.cp-settings .cp-fields { margin-top:8px; }
@media (max-width:760px) {
  #root { padding:9px 8px 14px; }
  .cp { gap:10px; }
  .cp-fields { grid-template-columns:1fr 1fr; }
  .cp-field:last-child { grid-column:span 2; }
  .cp-lower { grid-template-columns:1fr; }
  .cp-step { grid-template-columns:32px minmax(0,1fr) auto; gap:7px; padding:9px; }
  .cp-status { grid-column:2; grid-row:2; max-width:none; text-align:left; }
  .cp-step-actions { grid-column:3; grid-row:1 / span 2; }
  .cp-step-desc { font-size:.72em; }
  .cp-actions { width:100%; }
  .cp-actions .cp-btn { flex:1; }
  .cp-live { margin-left:0; }
  .cp-workbench { grid-template-columns:1fr; }
  .cp-message-compare { grid-template-columns:1fr; }
  .cp-message-list { max-height:240px; }
  .cp-meter-pair { grid-template-columns:1fr; gap:9px; }
  .cp-axis-board { padding:11px; }
}
@media (max-width:440px) {
  .cp-total { gap:5px; }
  .cp-total-box { padding:6px 7px; }
  .cp-compare-tools { align-items:flex-start; flex-direction:column; }
}
@media (prefers-reduced-motion:reduce) { *,*::before,*::after { animation-duration:.01ms!important; transition-duration:.01ms!important; scroll-behavior:auto!important; } }
"""

_SCRIPT = r"""
(function(){
'use strict';
let bridge=null, state=null, selected='', viewMode='diff', compareMode='pipeline', draft=null, draggedTier='';
const root=document.getElementById('root');
const esc=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const n=v=>Number(v||0).toLocaleString('en-US');
const pct=v=>Math.max(0,Math.min(100,Number(v||0)));
function el(q){return root.querySelector(q)}
function sendValue(key,value){if(!bridge)return;bridge.setValue(key,JSON.stringify(value));}
function action(name){if(bridge)bridge.invoke(name)}
function signed(value){const number=Number(value||0);return `${number>0?'+':''}${n(number)}`}
function messageList(items){
 if(!items||!items.length)return '<div class="cp-module-empty">没有可展示的模拟消息</div>';
 return items.map((item,index)=>{
  const body=String(item.text||''), expandable=body.length>180;
  return '<article class="cp-message ' + esc(item.kind) + '" data-expand="' + index + '" tabindex="0" role="button" aria-expanded="false"><div class="cp-message-heading"><b>' + esc(item.label) + '</b><span>' + n(item.tokens) + ' tokens</span></div><div class="cp-message-body">' + esc(body) + '</div>' + (expandable?'<small class="cp-message-hint">点击展开完整内容</small>':'') + '</article>';
 }).join('');
}
function tokenTrack(items,total,checkpoints=[]){
 const safeTotal=Math.max(1,Number(total||0)), capacity=Math.max(1,Number(state.effective_window||1));
 const filled=pct(safeTotal*100/capacity);
 const segments=(items||[]).map(item=>`<i class="cp-segment ${esc(item.kind)}" style="width:${pct(Number(item.tokens||0)*100/safeTotal)}%" title="${esc(item.label)} · ${n(item.tokens)} tokens"></i>`).join('');
 const marks=(checkpoints||[]).map(point=>`<button type="button" class="cp-track-tick checkpoint ${point.id===state.selected_tier?'selected':''}" style="left:${pct(Number(point.tokens||0)*100/capacity)}%" title="${esc(point.label)} · ${n(point.tokens)} tokens" aria-label="选择 ${esc(point.label)} 的上下文分割线" data-select="${esc(point.id)}"></button>`).join('');
 return `<div class="cp-track"><div class="cp-track-fill" style="width:${filled}%">${segments}</div><i class="cp-track-tick compact" style="left:${pct(Number(state.compact_line||0)*100/capacity)}%" title="压缩线"></i><i class="cp-track-tick handoff" style="left:${pct(Number(state.handoff_line||0)*100/capacity)}%" title="交接线"></i>${marks}</div>`;
}
function picker(key,value,options,label,extra=''){
 const current=options.find(option=>String(option.value)===String(value))||options[0]||{value:'',label:'无可用选项'};
 return `<div class="cp-picker ${extra}" data-picker="${esc(key)}"><button type="button" class="cp-picker-trigger" role="combobox" aria-label="${esc(label)}" aria-haspopup="listbox" aria-expanded="false" aria-controls="picker-menu-${esc(key)}" data-picker-toggle><span>${esc(current.label)}</span></button><div class="cp-picker-menu" id="picker-menu-${esc(key)}" role="listbox" aria-label="${esc(label)}" hidden>${options.map(option=>`<button type="button" class="cp-picker-option" role="option" aria-selected="${String(option.value)===String(value)}" data-picker-option="${esc(key)}" data-value="${esc(option.value)}">${esc(option.label)}</button>`).join('')}</div></div>`;
}
function renderLegacy(s){
 state=s||{}; draft=state.draft||{};
 const dirty=!!state.dirty;
 const ratio=Math.max(1,Number(state.effective_window||1));
 const compact=pct(Number(state.compact_line||0)*100/ratio), handoff=pct(Number(state.handoff_line||0)*100/ratio);
 const used=pct(Number(state.sample_tokens||0)*100/ratio);
 const thresholdOrderOk=!!state.threshold_order_ok;
 const stages=state.stages||[], current=stages.find(x=>x.id===state.stage)||stages[0]||{};
 const resolverOptions=(state.resolvers||[]).map(r=>({value:r.id,label:r.label+(r.missing?` · 缺少 ${r.missing}`:'')}));
 root.innerHTML=`<main class="cp">
 <header class="cp-top"><div class="cp-heading"><div class="cp-eyebrow">CONTEXT / LIVE PIPELINE</div><h1>上下文流水线</h1><div class="cp-sub">看清预算从哪里来、哪些扩展正在执行，以及每一步如何改变上下文。</div></div>
 <div class="cp-actions"><button class="cp-btn" data-action="reset" ${dirty?'':'disabled'}>撤销草稿</button><button class="cp-btn primary" data-action="apply" ${dirty&&thresholdOrderOk?'':'disabled'}>应用更改</button></div></header>
 <section class="cp-card cp-budget"><div class="cp-budget-head"><span class="cp-kicker">容量与自动决策线</span><span class="cp-window">模型窗口 ${n(state.window)} tokens</span></div>
 <div class="cp-fields">
 <div class="cp-field"><label for="effective">有效窗口</label><input id="effective" type="number" min="1" max="100" value="${esc(draft.effective)}" data-setting="effective" aria-label="有效窗口百分比"></div>
 <div class="cp-field"><label for="compact">压缩阈值</label><input id="compact" type="number" min="0" max="10000000" value="${esc(draft.compact)}" data-setting="compact" aria-label="Codex 自动压缩值">${picker('unit',draft.unit,[{value:'auto',label:'自动 / %'},{value:'percent',label:'窗口 %'},{value:'tokens',label:'tokens'}],'压缩阈值单位')}</div>
 <div class="cp-field"><label for="handoff">交接阈值</label><input id="handoff" type="number" min="50" max="99" value="${esc(draft.handoff)}" data-setting="handoff" aria-label="交接阈值百分比"></div></div>
 <div class="cp-scale-wrap"><div class="cp-scale"><div class="cp-fill" style="width:${used}%"></div><i class="cp-mark compact" style="left:${compact}%"></i><i class="cp-mark handoff" style="left:${handoff}%"></i></div><div class="cp-scale-labels"><span>0 · 空闲</span><span>有效容量 100%</span></div></div>
 <div class="cp-caption ${thresholdOrderOk?'':'warning'}"><span class="cp-key"><i class="cp-dot"></i>压缩 ${n(state.compact_line)} tokens</span><span class="cp-key"><i class="cp-dot amber"></i>交接 ${n(state.handoff_line)} tokens</span><b>有效容量 ${n(state.effective_window)} tokens</b><br>${esc(state.threshold_note||'')}${thresholdOrderOk?'':' · 请将交接线设在压缩线之后才能应用。'}</div></section>
 <section class="cp-card cp-strategy"><label>预算策略</label>${picker('resolver',draft.resolver,resolverOptions,'预算策略','strategy-picker')}<span class="cp-reason">${esc(state.reason||'')}</span><span class="cp-live"><i></i>${dirty?'草稿待应用':'运行时已同步'}</span></section>
 <div class="cp-stage-head"><div class="cp-tabs" role="tablist">${stages.map((s,i)=>`<button class="cp-tab" role="tab" aria-selected="${s.id===state.stage}" data-stage="${esc(s.id)}">${esc(s.label)} <span>${String(i+1).padStart(2,'0')}</span></button>`).join('')}</div><span class="cp-stage-label">${esc(current.note||'')}</span></div>
 <div class="cp-stage-note"><b>${esc(current.safety_title||'只读样例')}</b><span>${esc(current.safety||'样例仅在内存中投影，不触发外部操作。')}</span></div>
 <section class="cp-chain" aria-label="上下文处理层">${(current.items||[]).length?(current.items||[]).map((t,i)=>`<article class="cp-step ${t.active?'active':''} ${t.selected?'selected':''} ${t.active?'':'inactive'}" style="--delay:${Math.min(i*42,250)}ms" data-tier="${esc(t.id)}"><span class="cp-number">${String(i+1).padStart(2,'0')}</span><div class="cp-step-copy" data-select="${esc(t.id)}"><div class="cp-step-name">${esc(t.label)}</div><div class="cp-step-desc">${esc(t.description||'没有附加说明')}</div></div><div class="cp-status ${t.active?'on':'off'}">${esc(t.status)}</div><div class="cp-step-actions"><button class="cp-icon-btn toggle" title="${t.enabled?'从流水线移除':'加入流水线'}" aria-label="${t.enabled?'停用':'启用'} ${esc(t.label)}" data-toggle="${esc(t.id)}">${t.enabled?'●':'○'}</button><button class="cp-icon-btn" title="上移" aria-label="上移 ${esc(t.label)}" data-move="${esc(t.id)}:-1" ${!t.active||i===0?'disabled':''}>↑</button><button class="cp-icon-btn" title="下移" aria-label="下移 ${esc(t.label)}" data-move="${esc(t.id)}:1" ${!t.active||i===current.items.length-1?'disabled':''}>↓</button></div></article>${i<current.items.length-1?'<div class="cp-connector"></div>':''}`).join(''):'<div class="cp-empty">当前阶段没有已加载的上下文层。符合契约的已安装扩展会在启用后显示在这里。</div>'}</section>
 <div class="cp-lower"><section class="cp-card cp-summary"><h3>${esc(state.preview?.title||'样例试跑')}</h3><p>${esc(state.preview?.summary||'选取一个步骤查看输入和输出。')}</p><div class="cp-metrics">${(state.preview?.metrics||[]).map(m=>`<span class="cp-metric">${esc(m.label)} ${n(m.before)} → ${n(m.after)} ${m.skipped?'· 跳过':''}</span>`).join('')}</div></section>
 <section class="cp-card cp-diff"><div class="cp-diff-head"><h3>样例上下文变化</h3><div class="cp-diff-tabs"><button class="cp-diff-tab" data-view="diff" aria-selected="${viewMode==='diff'}">差异</button><button class="cp-diff-tab" data-view="before" aria-selected="${viewMode==='before'}">之前</button><button class="cp-diff-tab" data-view="after" aria-selected="${viewMode==='after'}">之后</button></div><span>${esc(state.preview?.selected_label||'选中流水线步骤')}</span></div><pre class="cp-code">${renderCode()}</pre></section></div>
 <div class="cp-toast" role="status">${esc(state.message||'')}</div></main>`;
 bind();
 if(bridge&&bridge.reportHeight)requestAnimationFrame(()=>bridge.reportHeight(Math.ceil(root.getBoundingClientRect().height)));
}
function render(s){
 state=s||{}; draft=state.draft||{};
 const dirty=!!state.dirty, thresholdOrderOk=!!state.threshold_order_ok;
 const ratio=Math.max(1,Number(state.effective_window||1));
 const stages=state.stages||[], current=stages.find(x=>x.id===state.stage)||stages[0]||{};
 const preview=state.preview||{}, resolvers=(state.resolvers||[]).map(item=>({value:item.id,label:item.label+(item.missing?` · 缺少 ${item.missing}`:'')}));
 const beforeItems=compareMode==='selected'?(preview.selected_before_items||preview.before_items||[]):(preview.before_items||[]);
 const afterItems=compareMode==='selected'?(preview.selected_after_items||preview.after_items||[]):(preview.after_items||[]);
 const beforeTokens=compareMode==='selected'?Number(preview.selected_before_tokens||0):Number(preview.input_tokens||0);
 const afterTokens=compareMode==='selected'?Number(preview.selected_after_tokens||0):Number(preview.output_tokens||0);
 const delta=afterTokens-beforeTokens, active=(current.items||[]).filter(item=>item.active), inactive=(current.items||[]).filter(item=>!item.active);
 const checkpoints=preview.checkpoints||[], metrics=preview.metrics||[];
 const getMetric=id=>metrics.find(metric=>metric.id===id);
 const saving=delta<0?`减少 ${n(-delta)} tokens`:delta>0?`增加 ${n(delta)} tokens`:'没有变化';
 const moduleRows=active.length?active.map((item,index)=>{
  const metric=getMetric(item.id), point=checkpoints.find(value=>value.id===item.id);
  return `<article class="cp-module ${item.selected?'selected':''}" draggable="true" data-module="${esc(item.id)}"><span class="cp-grip" title="拖动调整顺序">⠿</span><div class="cp-module-copy" data-select="${esc(item.id)}"><div class="cp-module-name">${String(index+1).padStart(2,'0')} · ${esc(item.label)}</div><div class="cp-module-desc">${esc(item.description||item.status)} · ${esc(item.source_label||'')}</div></div><div class="cp-module-actions"><button class="cp-icon-btn" title="上移" aria-label="上移 ${esc(item.label)}" data-move="${esc(item.id)}:-1" ${index===0?'disabled':''}>↑</button><button class="cp-icon-btn" title="下移" aria-label="下移 ${esc(item.label)}" data-move="${esc(item.id)}:1" ${index===active.length-1?'disabled':''}>↓</button><button class="cp-icon-btn toggle" title="从流水线移除" aria-label="停用 ${esc(item.label)}" data-toggle="${esc(item.id)}">−</button></div></article><button type="button" class="cp-boundary ${item.selected?'selected':''}" aria-label="${esc(item.label)}处理后的上下文分割线" data-select="${esc(item.id)}"><span></span><i class="cp-boundary-line"></i><span class="cp-boundary-label">处理后</span><span class="cp-boundary-tokens">${n(point?.tokens||metric?.after||0)} tokens ${metric?signed(metric.delta):''}</span></button>`;
 }).join(''):'<div class="cp-module-empty">流水线还是空的。把右侧一个可用模块加入试试。</div>';
 const addableModules=inactive.filter(item=>item.can_add);
 const unavailableModules=inactive.filter(item=>!item.can_add);
 const candidateRows=items=>items.map(item=>{
  const action=item.can_add?'<button class="cp-add-btn" data-toggle="' + esc(item.id) + '">＋ 加入</button>':'<span class="cp-unavailable">暂不可用</span>';
  return '<div class="cp-available-item ' + (item.can_add?'':'blocked') + '"><div><b>' + esc(item.label) + '</b><small>' + esc(item.description||'') + '</small><small class="cp-available-status">' + esc(item.status) + ' · ' + esc(item.source_label||'') + '</small></div>' + action + '</div>';
 }).join('');
 const availableRows='<section class="cp-available-group"><h4 class="cp-available-group-title">可加入当前阶段 <span>' + addableModules.length + '</span></h4>' + (addableModules.length?candidateRows(addableModules):'<div class="cp-module-empty">当前阶段没有可加入的模块。</div>') + '</section><section class="cp-available-group"><h4 class="cp-available-group-title">已安装，当前不可用 <span>' + unavailableModules.length + '</span></h4>' + (unavailableModules.length?candidateRows(unavailableModules):'<div class="cp-module-empty">没有其他已安装模块。</div>') + '</section>';
 const selectedMetric=getMetric(state.selected_tier);
 root.innerHTML=`<main class="cp">
 <header class="cp-top"><div class="cp-heading"><div class="cp-eyebrow">CONTEXT / PLAYGROUND</div><h1>上下文地图</h1><div class="cp-sub">拖动模块调整顺序，彩色消息轴会即时展示变化。这里只运行模拟样例。</div></div><div class="cp-actions"><button class="cp-btn" data-action="reset" ${dirty?'':'disabled'}>撤销</button><button class="cp-btn primary" data-action="apply" ${dirty&&thresholdOrderOk?'':'disabled'}>应用</button></div></header>
 <div class="cp-intro"><span><b>模拟阶段</b>${esc(current.label||'发送')}</span><span class="cp-scope">只改样例预览，点「应用」才影响后续真实请求</span><div class="cp-tabs" role="tablist">${stages.map(stage=>`<button class="cp-tab" role="tab" aria-selected="${stage.id===state.stage}" data-stage="${esc(stage.id)}">${esc(stage.label)}</button>`).join('')}</div></div>
 <section class="cp-card cp-axis-board"><div class="cp-board-head"><div class="cp-board-title"><h2>上下文轴</h2><p>彩色块代表消息，红线是压缩线，橙线是交接线。点模块刻线可以查看该步结果。</p></div><div class="cp-total"><div class="cp-total-box"><small>${compareMode==='selected'?'模块前':'流水线前'}</small><b>${n(beforeTokens)} tokens</b></div><span class="cp-total-arrow">→</span><div class="cp-total-box"><small>${compareMode==='selected'?'模块后':'流水线后'}</small><b>${n(afterTokens)} tokens</b></div><strong class="cp-saving ${delta>0?'growth':''}">${saving}</strong></div></div>
 <div class="cp-meter-pair"><div class="cp-meter"><div class="cp-meter-head"><span>输入上下文</span><b>${n(preview.input_tokens||0)} / ${n(state.effective_window)} tokens</b></div>${tokenTrack(preview.before_items,preview.input_tokens)}<div class="cp-meter-labels"><span>0</span><span>有效容量 ${n(state.effective_window)}</span></div></div><div class="cp-meter"><div class="cp-meter-head"><span>${compareMode==='selected'?'当前模块之后':'处理后上下文'}</span><b>${n(afterTokens)} / ${n(state.effective_window)} tokens</b></div>${tokenTrack(afterItems,afterTokens,checkpoints)}<div class="cp-meter-labels"><span>0</span><span>有效容量 ${n(state.effective_window)}</span></div></div></div>
 <div class="cp-legend"><span class="cp-legend-item"><i class="cp-legend-dot"></i>系统提示</span><span class="cp-legend-item"><i class="cp-legend-dot user"></i>用户消息</span><span class="cp-legend-item"><i class="cp-legend-dot assistant"></i>助手回复</span><span class="cp-legend-item"><i class="cp-legend-dot tool-call"></i>工具调用</span><span class="cp-legend-item"><i class="cp-legend-dot tool-result"></i>工具结果</span><span class="cp-legend-item"><i class="cp-legend-line"></i>压缩</span><span class="cp-legend-item"><i class="cp-legend-line handoff"></i>交接</span></div>
 <div class="cp-compare-tools"><strong>模拟消息列表</strong><div class="cp-view-switch"><button class="cp-view-btn ${compareMode==='pipeline'?'active':''}" data-compare="pipeline">整条流水线</button><button class="cp-view-btn ${compareMode==='selected'?'active':''}" data-compare="selected">当前模块</button></div></div><div class="cp-message-compare"><section class="cp-message-column"><header class="cp-message-head">${compareMode==='selected'?'当前模块之前':'应用前'}<span>${n(beforeTokens)} tokens</span></header><div class="cp-message-list">${messageList(beforeItems)}</div></section><section class="cp-message-column after"><header class="cp-message-head">${compareMode==='selected'?'当前模块之后':'应用后'}<span>${n(afterTokens)} tokens</span></header><div class="cp-message-list">${messageList(afterItems)}</div></section></div></section>
 <div class="cp-workbench"><section class="cp-card cp-pipeline-card"><header class="cp-section-title"><h3>我的处理流水线</h3><span>拖住 ⠿ 排序 · 分割线显示每步 token</span></header><div class="cp-module-list">${moduleRows}</div><div class="cp-selected-change">${selectedMetric?`当前选中 <b>${esc(selectedMetric.label)}</b> · ${selectedMetric.skipped?'样例跳过':`${signed(selectedMetric.delta)} tokens`}${selectedMetric.note?` · ${esc(selectedMetric.note)}` : ''}`:'点一个模块或上方刻线，看它处理前后的消息。'}　${esc(preview.summary||'')}</div></section><section class="cp-card cp-available-card" aria-label="可加入的模块与暂不可用项"><header class="cp-section-title"><h3>候选模块</h3><span>${addableModules.length} 个可加入</span></header><div class="cp-available-list">${availableRows}</div></section></div>
 <details class="cp-settings"><summary>高级设置 · 阈值与预算策略</summary><section class="cp-card cp-budget"><div class="cp-budget-head"><span class="cp-kicker">容量与自动决策线</span><span class="cp-window">模型窗口 ${n(state.window)} tokens</span></div><div class="cp-fields"><div class="cp-field"><label for="effective">有效窗口</label><input id="effective" type="number" min="1" max="100" value="${esc(draft.effective)}" data-setting="effective" aria-label="有效窗口百分比"></div><div class="cp-field"><label for="compact">压缩阈值</label><input id="compact" type="number" min="0" max="10000000" value="${esc(draft.compact)}" data-setting="compact" aria-label="Codex 自动压缩值">${picker('unit',draft.unit,[{value:'auto',label:'自动 / %'},{value:'percent',label:'窗口 %'},{value:'tokens',label:'tokens'}],'压缩阈值单位')}</div><div class="cp-field"><label for="handoff">交接阈值</label><input id="handoff" type="number" min="50" max="99" value="${esc(draft.handoff)}" data-setting="handoff" aria-label="交接阈值百分比"></div></div><div class="cp-scale-wrap"><div class="cp-scale"><div class="cp-fill" style="width:${pct(Number(preview.output_tokens||0)*100/ratio)}%"></div><i class="cp-mark compact" style="left:${pct(Number(state.compact_line||0)*100/ratio)}%"></i><i class="cp-mark handoff" style="left:${pct(Number(state.handoff_line||0)*100/ratio)}%"></i></div><div class="cp-scale-labels"><span>0 · 空闲</span><span>有效容量 100%</span></div></div><div class="cp-caption ${thresholdOrderOk?'':'warning'}"><span class="cp-key"><i class="cp-dot"></i>压缩 ${n(state.compact_line)} tokens</span><span class="cp-key"><i class="cp-dot amber"></i>交接 ${n(state.handoff_line)} tokens</span><b>有效容量 ${n(state.effective_window)} tokens</b><br>${esc(state.threshold_note||'')}${thresholdOrderOk?'':' · 请将交接线设在压缩线之后才能应用。'}</div></section><section class="cp-card cp-strategy"><label>预算策略</label>${picker('resolver',draft.resolver,resolvers,'预算策略','strategy-picker')}<span class="cp-reason">${esc(state.reason||'')}</span><span class="cp-live"><i></i>${dirty?'草稿待应用':'运行时已同步'}</span></section></details><div class="cp-toast" role="status">${esc(state.message||'')}</div></main>`;
 bind();
 if(bridge&&bridge.reportHeight)requestAnimationFrame(()=>bridge.reportHeight(Math.ceil(root.getBoundingClientRect().height)));
}
function renderCode(){
 const p=state&&state.preview||{};
 if(viewMode==='before')return esc(p.before||'');
 if(viewMode==='after')return esc(p.after||'');
 const diff=String(p.diff||'');
 return diff.split('\n').map(line=>`<span class="${line.startsWith('+')&&!line.startsWith('+++')?'add':line.startsWith('-')&&!line.startsWith('---')?'del':''}">${esc(line)}</span>`).join('\n');
}
function closePickers(){
 root.querySelectorAll('[data-picker-toggle]').forEach(button=>button.setAttribute('aria-expanded','false'));
 root.querySelectorAll('.cp-picker-menu').forEach(menu=>menu.hidden=true);
}
function openPicker(button,focusOption=false){
 const pickerRoot=button.closest('.cp-picker');
 const menu=pickerRoot&&pickerRoot.querySelector('.cp-picker-menu');
 if(!menu)return;
 closePickers();
 button.setAttribute('aria-expanded','true');
 menu.hidden=false;
 menu.style.left='0';
 menu.style.right='auto';
 const width=document.documentElement.clientWidth||window.innerWidth;
 if(menu.getBoundingClientRect().right>width-8){menu.style.left='auto';menu.style.right='0';menu.classList.add('edge-right');}
 if(menu.getBoundingClientRect().left<8){menu.style.left='0';menu.style.right='auto';menu.classList.remove('edge-right');}
 if(focusOption){
  const selectedOption=menu.querySelector('[aria-selected=true]')||menu.querySelector('[role=option]');
  if(selectedOption)selectedOption.focus();
 }
}
root.addEventListener('click',event=>{
 const target=event.target;
 const toggle=target.closest('[data-picker-toggle]');
 if(toggle){
  if(toggle.getAttribute('aria-expanded')==='true')closePickers();
  else openPicker(toggle);
  event.preventDefault();
  return;
 }
 const option=target.closest('[data-picker-option]');
 if(option){
  sendValue(option.dataset.pickerOption,option.dataset.value);
  closePickers();
  event.preventDefault();
  return;
 }
 if(!target.closest('.cp-picker'))closePickers();
});
root.addEventListener('keydown',event=>{
 const target=event.target;
 const pickerRoot=target.closest('.cp-picker');
 if(!pickerRoot)return;
 const toggle=pickerRoot.querySelector('[data-picker-toggle]');
 const options=Array.from(pickerRoot.querySelectorAll('[data-picker-option]'));
 const current=options.indexOf(target.closest('[data-picker-option]'));
 if(event.key==='Escape'){
  closePickers();
  toggle.focus();
  event.preventDefault();
 }else if((event.key==='ArrowDown'||event.key==='ArrowUp')&&target===toggle){
  openPicker(toggle,true);
  event.preventDefault();
 }else if(current>=0&&(event.key==='ArrowDown'||event.key==='ArrowUp'||event.key==='Home'||event.key==='End')){
  const next=event.key==='Home'?0:event.key==='End'?options.length-1:(current+(event.key==='ArrowDown'?1:options.length-1))%options.length;
  options[next]?.focus();
  event.preventDefault();
 }
});
function bind(){
 root.querySelectorAll('[data-expand]').forEach(card=>{
  const toggle=()=>{const expanded=card.getAttribute('aria-expanded')!=='true';card.setAttribute('aria-expanded',String(expanded));card.classList.toggle('expanded',expanded);};
  card.addEventListener('click',toggle);
  card.addEventListener('keydown',event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();toggle();}});
 });
 root.querySelectorAll('[data-stage]').forEach(b=>b.addEventListener('click',()=>action('stage:'+b.dataset.stage)));
 root.querySelectorAll('[data-select]').forEach(b=>b.addEventListener('click',()=>{compareMode='selected';action('select:'+b.dataset.select)}));
 root.querySelectorAll('[data-toggle]').forEach(b=>b.addEventListener('click',()=>action('toggle:'+b.dataset.toggle)));
 root.querySelectorAll('[data-move]').forEach(b=>b.addEventListener('click',()=>action('move:'+b.dataset.move)));
 root.querySelectorAll('[data-action]').forEach(b=>b.addEventListener('click',()=>action(b.dataset.action)));
 root.querySelectorAll('[data-compare]').forEach(b=>b.addEventListener('click',()=>{compareMode=b.dataset.compare;render(state)}));
 root.querySelectorAll('[data-view]').forEach(b=>b.addEventListener('click',()=>{viewMode=b.dataset.view; const node=el('.cp-code'); if(node)node.innerHTML=renderCode();root.querySelectorAll('[data-view]').forEach(x=>x.setAttribute('aria-selected',String(x===b)));}));
 root.querySelectorAll('[data-setting]').forEach(node=>node.addEventListener('change',()=>sendValue(node.dataset.setting,node.value)));
 root.querySelectorAll('[data-module]').forEach(row=>{
  row.addEventListener('dragstart',event=>{
   draggedTier=row.dataset.module;
   row.classList.add('dragging');
   event.dataTransfer?.setData('text/plain',draggedTier);
   if(event.dataTransfer)event.dataTransfer.effectAllowed='move';
  });
  row.addEventListener('dragover',event=>{if(!draggedTier||draggedTier===row.dataset.module)return;event.preventDefault();row.classList.add('drop-target')});
  row.addEventListener('dragleave',()=>row.classList.remove('drop-target'));
  row.addEventListener('drop',event=>{
   event.preventDefault();
   const source=event.dataTransfer?.getData('text/plain')||draggedTier, target=row.dataset.module;
   const order=Array.from(root.querySelectorAll('[data-module]')).map(item=>item.dataset.module);
   const from=order.indexOf(source), to=order.indexOf(target);
   if(from>=0&&to>=0&&from!==to){order.splice(from,1);order.splice(to,0,source);action('reorder:'+order.join('|'))}
   row.classList.remove('drop-target');
  });
  row.addEventListener('dragend',()=>{draggedTier='';row.classList.remove('dragging');root.querySelectorAll('.cp-module').forEach(item=>item.classList.remove('drop-target'))});
 });
}
window.connectSettings=function(transport){ if(bridge)return; new QWebChannel(transport,function(channel){ bridge=channel.objects.settings; bridge.state(function(raw){try{const parsed=JSON.parse(raw);render(parsed.values||{});}catch(e){root.textContent='上下文设置加载失败';}}); }); };
window.contextUpdate=function(next){const old=el('.cp');if(old){old.classList.add('leaving');old.style.opacity='.35';old.style.transform='translateY(-4px)';}setTimeout(()=>render(next),120);};
window.contextTheme=function(css){const theme=document.getElementById('theme');if(theme)theme.textContent=css;};
window.addEventListener('resize',()=>requestAnimationFrame(()=>bridge&&bridge.reportHeight&&bridge.reportHeight(Math.ceil(root.getBoundingClientRect().height))));
if(window.qt&&qt.webChannelTransport)window.connectSettings(qt.webChannelTransport);
})();
"""


class ContextPipelinePage(SettingsWebPage):
    """Servo 驱动的上下文控制台。配置由同一注册表解释并应用于真实请求。"""

    def __init__(self, settings_card, parent=None):
        self.settings_card = settings_card
        self.registry = ContextPolicyRegistry.get_instance()
        self.stage = "ingest"
        self.draft = self.registry.layout
        self.selected_tier = ""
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
        # 显示网页首帧前保留空间，避免 Servo 初始化期间页面区域塌成零高。
        self.setMinimumHeight(320)

    @staticmethod
    def _load_settings():
        from app.plugins.managers.plugin_config_store import PluginConfigStore

        store = PluginConfigStore()
        codex = store.effective_values("codex-context")
        handoff = store.effective_values("system-handoff")
        return {
            "effective": _int(codex.get("codex_effective_percent"), 95),
            "compact": _int(codex.get("codex_auto_compact_limit"), 0),
            "unit": str(codex.get("codex_compact_unit", "auto") or "auto"),
            "handoff": _int(handoff.get("handoff_threshold_percent"), 95),
        }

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

    def refresh_runtime(self):
        self.registry = ContextPolicyRegistry.get_instance()
        if not self._dirty():
            self._draft_values = self._load_settings()
            self._saved_values = dict(self._draft_values)
        self._update_js()

    def _unregistered_context_modules(self, registered_sources: dict[str, str]) -> list[dict[str, Any]]:
        """列出未由所属插件提供的已安装层，并说明加载状态或 ID 冲突。"""
        try:
            from app.plugins.component_items import list_component_items
            from app.plugins.managers.plugin_manager import PluginManager

            manager = PluginManager.get_instance()
            modules = []
            for plugin in manager.list_plugins():
                if not plugin.has_component("context_tiers"):
                    continue
                disabled_items = set(manager.disabled_items(plugin.name, "context_tiers"))
                for item in list_component_items(plugin.name, "context_tiers", plugin.path):
                    plugin_source = f"plugin:{plugin.name}"
                    registered_source = registered_sources.get(item.id, "")
                    if registered_source == plugin_source:
                        continue
                    if not manager.is_enabled(plugin.name):
                        status = "所属插件未启用"
                    elif plugin.load_blocked:
                        reason = (plugin.deps_conflict_reason or plugin.plugin_deps_reason or
                                  plugin.version_reason or plugin.api_reason or "当前环境无法加载")
                        status = f"插件加载受阻 · {reason}"
                    elif not manager.is_component_enabled(plugin.name, "context_tiers"):
                        status = "上下文处理层组件已停用"
                    elif item.id in disabled_items:
                        status = "此处理模块已停用"
                    elif registered_source:
                        owner = registered_source.removeprefix("plugin:") or "内置"
                        status = f"模块 ID 冲突 · 当前由「{owner}」提供"
                    else:
                        status = "插件已启用，但处理层未注册"
                    if registered_source and registered_source != plugin_source and "ID 冲突" not in status:
                        owner = registered_source.removeprefix("plugin:") or "内置"
                        status += f" · ID 冲突，当前由「{owner}」提供"
                    modules.append({
                        "id": item.id,
                        "label": item.display_label,
                        "description": item.description or "启用并加载后可查看处理阶段",
                        "active": False,
                        "enabled": False,
                        "can_add": False,
                        "selected": False,
                        "status": status,
                        "source_label": plugin.name,
                        "registered": False,
                    })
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

    def closeEvent(self, event):
        self._clear_preview_artifacts()
        super().closeEvent(event)

    def _llm_config(self):
        widget = self.settings_card
        while widget is not None:
            getter = getattr(widget, "_get_current_model_config", None)
            if callable(getter):
                try:
                    return getter() or {}
                except Exception:
                    break
            widget = widget.parentWidget()
        return {"模型名称": "gpt-4", "context_limit": 8192}

    def _codex_values(self):
        values = self._draft_values
        return {
            "codex_effective_percent": values["effective"],
            "codex_auto_compact_limit": values["compact"],
            "codex_compact_unit": values["unit"],
        }

    def _thresholds(self):
        config = self._llm_config()
        values = self._draft_values
        try:
            from app.core.modelmeta.model_capabilities import resolve_context_limit
            import importlib

            resolver_type = importlib.import_module("plugins.codex-context.budget_resolvers.codex").CodexBudgetResolver
            resolved = resolver_type.resolve_config(config, "", self._codex_values())
            window = resolve_context_limit(config)
            effective = int(resolved.window_tokens or resolved.budget)
            compact = int(resolved.compact_tokens or resolved.target_tokens)
        except Exception:
            window, effective, compact = 128000, 121600, 115200
        handoff = effective * min(99, max(50, _int(values["handoff"], 95))) // 100
        return window, effective, compact, handoff

    def _state(self):
        plan = self.registry.describe(self.stage, self.draft)
        if self.selected_tier not in {tier.id for tier in plan.chain}:
            self.selected_tier = plan.chain[0].id if plan.chain else ""
        window, effective, compact, handoff = self._thresholds()
        stages = []
        registered_sources = {key: source for key, (_tier, source) in plan.tiers.items()}
        installed_unregistered = self._unregistered_context_modules(registered_sources)
        stage_labels = {"ingest": "入库", "send": "发送", "ui": "界面预览"}
        for key, label in (("ingest", "入库"), ("send", "发送"), ("ui", "界面预览")):
            current = self.registry.describe(key, self.draft)
            active = {tier.id: tier for tier in current.chain}
            # 候选区展示全部已注册层，跨阶段项保留可见并标明支持阶段。
            all_items = list(current.tiers.values())
            source_by_id = {tier.id: source for tier, source in all_items}
            rows = []
            ordered = list(current.chain)
            ordered.extend(sorted((tier for tier, _source in all_items if tier.id not in active), key=lambda t: t.order))
            for tier in ordered:
                tier_active = tier.id in active
                tier_stages = tuple(getattr(tier, "stages", ()))
                supported_stages = [stage for stage in stage_labels if stage in tier_stages]
                stage_supported = key in tier_stages
                supported_labels = "、".join(stage_labels.get(stage, stage) for stage in supported_stages)
                reason = current.inactive.get(tier.id, "")
                can_add = False
                if stage_supported and tier.id in self.draft.excluded:
                    proposed = self._with_module(tier.id, current)
                    proposed_plan = self.registry.describe(key, proposed)
                    can_add = any(candidate.id == tier.id for candidate in proposed_plan.chain)
                    reason = proposed_plan.inactive.get(tier.id, reason)
                if reason.startswith("由 "):
                    for other in current.chain:
                        if tier.id in getattr(other, "replaces", ()):
                            reason = f"由「{other.label}」替代"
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
                    "selected": tier.id == self.selected_tier,
                    "status": status,
                    "source_label": source.removeprefix("plugin:") or "内置",
                    "registered": True,
                })
            rows.extend(installed_unregistered)
            stages.append({
                "id": key,
                "label": label,
                "items": rows,
                "note": f"{len(current.chain)} 个运行步骤 · 按依赖与顺序执行",
                "safety_title": "纯内存预览" if key != "ingest" else "临时目录试跑",
                "safety": (
                    "入库步骤按运行时规则处理样例。长结果写入系统临时目录，不接触会话数据；下一次试跑或页面销毁时清理。未明确标记可预览的插件层会跳过。"
                    if key == "ingest" else
                    "样例经选定层逐步投影，不调用模型、不保存检查点、不触碰真实会话。"
                ),
            })
        resolvers = []
        for key, (resolver, _source) in sorted(plan.resolvers.items()):
            missing = [name for name in getattr(resolver, "required_tiers", ()) if name not in plan.tiers or name in self.draft.excluded]
            resolvers.append({"id": key, "label": getattr(resolver, "label", key), "missing": ", ".join(missing)})
        preview = self._preview(plan)
        return {
            "draft": {**self._draft_values, "resolver": self.draft.resolver},
            "dirty": self._dirty(),
            "stage": self.stage,
            "selected_tier": self.selected_tier,
            "stages": stages,
            "resolvers": [{"id": "", "label": "自动选择", "missing": ""}, *resolvers],
            "reason": plan.reason,
            "window": window,
            "effective_window": effective,
            "compact_line": compact,
            "handoff_line": handoff,
            "threshold_order_ok": handoff > compact,
            "threshold_note": self._threshold_note(window, effective, compact, handoff),
            "preview": preview,
            "sample_tokens": preview.get("sample_tokens", 0),
            "message": self._message,
        }

    def _threshold_note(self, window, effective, compact, handoff):
        unit = self._draft_values["unit"]
        meaning = "原始窗口的百分比" if unit == "percent" or (unit == "auto" and 0 < self._draft_values["compact"] <= 100) else "绝对 Token 值"
        if not self._draft_values["compact"]:
            meaning = "自动按原始窗口 90% 计算"
        return f"标尺按有效容量计满格。模型原始窗口 {window:,} tokens，压缩线 {compact:,} tokens；交接线按有效容量百分比换算为 {handoff:,} tokens。Codex 先压缩，仍越过橙线才交接。"

    def _sample_context(self):
        system = "你是软件工程助手。遵循当前项目的 API 兼容和测试约束，保留用户目标、关键决策、未解决问题及最近工具结果。"
        payload = json.dumps({
            "status": "ok",
            "files": [{"path": f"src/module_{i:02}.py", "summary": ("implementation detail with caller contract and regression notes " * 16)} for i in range(100)],
            "tests": [{"name": f"test_case_{i}", "result": "passed", "details": ("assertion trace and expected state transition " * 12)} for i in range(75)],
            "logs": [("worker completed; cache refreshed; no pending error; session checkpoint validated") * 12 for _ in range(40)],
        }, ensure_ascii=False, indent=2)
        messages = [
            {"role": "user", "content": "检查工具链并修复回归问题，保持公开 API 与用户约束。"},
            {"role": "assistant", "content": "先定位实现入口和相关测试，再整理低风险改动。"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "call_sample", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"src/module.py"}'}}]},
            {"role": "tool", "name": "read_file", "tool_call_id": "call_sample", "content": payload},
            {"role": "assistant", "content": "工具读取了源码、测试结果和运行日志。接下来保留近期输入，归纳早期调查。"},
            {"role": "user", "content": "保留兼容性要求，并说明哪些检查没有通过。"},
            {"role": "assistant", "content": "将按现有架构修复，并验证上下文压缩后的请求投影。"},
        ]
        return system, messages

    def _project_sample(self, plan):
        from app.core.context.pipeline import ContextPipeline

        system, messages = self._sample_context()
        config = self._llm_config() or {"模型名称": "gpt-4", "context_limit": 8192}
        config = dict(config)
        if not any(config.get(k) for k in ("声明_上下文长度", "context_limit", "上下文长度")):
            config["声明_上下文长度"] = 8192
        pipeline = ContextPipeline(self.registry)
        ingest = self.stage == "ingest"
        # 入库只收本批工具结果，不能把用户文本也交给落盘层。轴上仍展示完整对话。
        sample = [m for m in messages if m["role"] == "tool"] if ingest else messages
        chain = [t for t in plan.chain if not ingest or getattr(t, "preview_safe", False) is True]
        safe_ids = {t.id for t in chain}
        view = pipeline._build_view(
            copy.deepcopy(sample), config, self.stage, system_content="" if ingest else system, resolver=plan.resolver
        )
        if not ingest and getattr(plan.resolver, "id", "") == "codex":
            budget = plan.resolver.resolve_config(config, system, self._codex_values())
            view.budget, view.target_tokens = budget.budget, budget.target_tokens
        view.step_outputs = {}
        if ingest:
            view.session_id = "context-preview"
            view.artifact_root = self._new_preview_artifact_root()
        pipeline.run(view, chain)

        def conversation(output):
            if not ingest:
                return output
            replacements = iter(output)
            return [
                next(replacements, message) if message.get("role") == "tool" else message
                for message in messages
            ]

        stats = {stat.tier_id: stat for stat in view.stats}
        initial = previous = _message_cards(system, messages)
        before = after = initial
        metrics, checkpoints = [], []
        summary, title = "当前阶段没有启用模块。", ""
        for tier in plan.chain:
            label = getattr(tier, "label", tier.id)
            stat = stats.get(tier.id)
            current = previous
            if tier.id in view.step_outputs:
                current = _message_cards(system, conversation(view.step_outputs[tier.id]))
            skipped = tier.id not in safe_ids
            applied = stat is not None and not stat.skipped
            if skipped:
                note = "未声明可安全预览，已跳过"
            elif stat is None:
                note = "样例未触发"
            else:
                note = stat.note or "已执行"
            left, right = _total(previous), _total(current)
            metrics.append({
                "id": tier.id, "label": label, "before": left, "after": right, "delta": right - left,
                "skipped": not applied, "preview_skipped": skipped, "note": note,
                "failed": bool(stat and stat.skipped),
            })
            checkpoints.append({"id": tier.id, "label": label, "tokens": right, "applied": applied})
            if tier.id == self.selected_tier:
                before, after, summary, title = previous, current, note, label
            previous = current
        return {
            "title": title, "summary": summary, "metrics": metrics, "checkpoints": checkpoints,
            "before_items": initial, "after_items": previous, "input_tokens": _total(initial),
            "output_tokens": _total(previous), "selected_before_items": before, "selected_after_items": after,
            "selected_before_tokens": _total(before), "selected_after_tokens": _total(after),
            "sample_tokens": _total(previous),
        }

    def _preview(self, plan):
        try:
            return self._project_sample(plan)
        except Exception as exc:
            return {"title": "样例试跑失败", "summary": f"{type(exc).__name__}: {exc}", "metrics": [], "before": "", "after": "", "diff": "检查插件日志获取详细信息。"}

    def _dirty(self):
        return self.draft != self.registry.layout or self._draft_values != self._saved_values

    def _update_js(self):
        if self._view is not None:
            self.call_js("contextUpdate", self._state())

    def _write_value(self, key, raw):
        try:
            value = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            value = raw
        if key in self._draft_values and key != "unit":
            self._draft_values[key] = _int(value, self._draft_values[key])
        elif key == "unit" and value in ("auto", "percent", "tokens"):
            self._draft_values[key] = value
        elif key == "resolver":
            self.draft = replace(self.draft, resolver=str(value or ""))
        if key == "effective":
            self._draft_values[key] = max(1, min(100, self._draft_values[key]))
        elif key == "handoff":
            self._draft_values[key] = max(50, min(99, self._draft_values[key]))
        elif key == "compact":
            self._draft_values[key] = max(0, min(10_000_000, self._draft_values[key]))
        self._message = "草稿已更新 · 点击「应用更改」后影响后续请求。"
        self._update_js()

    def _with_module(self, key, plan):
        active = [t.id for t in plan.chain]
        rest = [k for k in self.draft.order if k not in active and k != key]
        return replace(self.draft, excluded=tuple(k for k in self.draft.excluded if k != key),
                       order=tuple(rest + active + [key]))

    def _action(self, action):
        self._message = ""
        if action.startswith("stage:"):
            next_stage = action.split(":", 1)[1]
            if next_stage != "ingest":
                self._clear_preview_artifacts()
            self.stage = next_stage
            self.selected_tier = ""
        elif action.startswith("select:"):
            self.selected_tier = action.split(":", 1)[1]
        elif action.startswith("toggle:"):
            key = action.split(":", 1)[1]
            plan = self.registry.describe(self.stage, self.draft)
            if key in self.draft.excluded:
                proposed = self._with_module(key, plan)
                if any(t.id == key for t in self.registry.describe(self.stage, proposed).chain):
                    self.draft = proposed
                    self.selected_tier = key
            elif any(t.id == key for t in plan.chain):
                self.draft = replace(self.draft, excluded=tuple(sorted((*self.draft.excluded, key))))
        elif action.startswith("move:"):
            value = action.split(":", 1)[1]
            key, delta_raw = value.rsplit(":", 1)
            self._move(key, int(delta_raw))
        elif action.startswith("reorder:"):
            requested = [item for item in action.split(":", 1)[1].split("|") if item]
            active = [tier.id for tier in self.registry.describe(self.stage, self.draft).chain]
            if len(requested) == len(active) and set(requested) == set(active):
                self._reorder(requested)
        elif action == "reset":
            self.draft = self.registry.layout
            self._draft_values = dict(self._saved_values)
            self.selected_tier = ""
            self._message = "已撤销未应用的改动。"
        elif action == "apply":
            self._apply()
        self._update_js()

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

    def _reorder(self, ids):
        rest = [value for value in self.draft.order if value not in ids]
        proposed = replace(self.draft, order=tuple(rest + ids))
        chain = self.registry.describe(self.stage, proposed).chain
        if [tier.id for tier in chain] != ids:
            self._message = "模块有先后依赖，保留原顺序。"
            return
        self.draft = proposed

    def _apply(self):
        _window, _effective, compact, handoff = self._thresholds()
        if self.registry.describe("send", self.draft).resolver and handoff <= compact:
            self._message = "交接线必须高于压缩线，请先调整阈值顺序。"
            return
        from app.plugins.managers.plugin_config_store import PluginConfigStore

        store = PluginConfigStore()
        codex_values = {
            "codex_effective_percent": str(self._draft_values["effective"]),
            "codex_auto_compact_limit": str(self._draft_values["compact"]),
            "codex_compact_unit": self._draft_values["unit"],
        }
        if not store.set_values("codex-context", codex_values):
            self._message = "保存 Codex 配置失败，请检查日志。"
            return
        if not store.set_values("system-handoff", {"handoff_threshold_percent": str(self._draft_values["handoff"])}):
            self._message = "保存交接配置失败。Codex 配置已保存，其他改动仍保留在草稿。"
            return
        if not self.registry.apply_layout(self.draft):
            self._message = "保存流水线布局失败，流水线尚未应用。"
            return
        self._saved_values = dict(self._draft_values)
        self._message = "已应用 · 后续上下文投影将采用新策略。"


def _int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _total(items):
    return sum(item["tokens"] for item in items)


def _system_tokens(system: str) -> int:
    from app.core.infra.token_estimator import per_message_tokens

    return per_message_tokens({"role": "system", "content": system})


def _message_cards(system: str, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from app.core.infra.token_estimator import per_message_tokens

    items = [{
        "id": "system",
        "kind": "system",
        "label": "系统提示",
        "tokens": _system_tokens(system),
        "text": system,
    }]
    for index, message in enumerate(messages):
        role = str(message.get("role") or "assistant")
        calls = message.get("tool_calls") or []
        if role == "user":
            kind, label = "user", "用户消息"
        elif role == "tool":
            kind, label = "tool-result", f"工具结果 · {message.get('name') or 'tool'}"
        elif calls:
            kind, label = "tool-call", "工具调用"
        else:
            kind, label = "assistant", "助手回复"

        content = message.get("content")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            text = "\n".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
        else:
            text = ""
        if calls:
            call_labels = []
            for call in calls:
                function = call.get("function") or {}
                name = function.get("name") or "tool"
                arguments = function.get("arguments") or "{}"
                call_labels.append(f"{name}({arguments})")
            text = "\n".join(part for part in (text, *call_labels) if part)
        if not text:
            text = "（空消息）"
        # 列表传递有限摘录，token 数仍按完整消息计量。
        if len(text) > 5000:
            text = text[:5000] + "\n…（列表仅展示前 5,000 字符）"
        items.append({
            "id": f"message-{index}",
            "kind": kind,
            "label": label,
            "tokens": per_message_tokens(message),
            "text": text,
        })
    return items
