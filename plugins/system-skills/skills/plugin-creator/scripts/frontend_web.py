"""在临时客户端的 Servo 页面中检查 DOM，操作通过视图本身转发。"""

import json
import runpy
import time
from pathlib import Path
from typing import Callable, cast

from PyQt5 import sip
from PyQt5.QtCore import QPoint, Qt, QPointF, QEvent
from PyQt5.QtGui import QMouseEvent
from PyQt5.QtWidgets import QApplication, QWidget
from PyQt5.QtTest import QTest


def _check(value, why):
    if not value:
        raise ValueError(why)


def _js(screen, expression, *args):
    values = []
    packed = json.dumps(args, ensure_ascii=True)
    screen.page().runJavaScript(
        "(()=>{try{const [key,x,y]="
        + packed
        + ";const el=document.getElementById(key);return JSON.stringify({v:("
        + expression
        + ")})}catch(e){return JSON.stringify({error:String(e)})}})()",
        values.append,
    )
    for _ in range(120):
        if values:
            data = json.loads(values[0] or "{}")
            _check("error" not in data, "网页脚本异常 " + str(data.get("error", "")))
            return data.get("v")
        yield 16
    raise ValueError("Servo 执行脚本超时")


def _click(host, screen, key, pts=()):
    x, y = pts[:2] or (0.5, 0.5)
    hit = yield from _js(
        screen,
        """(()=>{
        if(!el||el.disabled)return null;
        const r=el.getBoundingClientRect(),a=r.left+r.width*x,b=r.top+r.height*y;
        const hit=document.elementFromPoint(a,b);
        return [a,b,!!hit&&el.contains(hit),innerWidth,innerHeight,r.width,r.height,hit?.id||hit?.tagName]
    })()""",
        key,
        x,
        y,
    )
    _check(hit, f"缺少可点击的 #{key}，请检查 ID、显隐和 disabled")
    a, b, ok, w, h, width, height, actual = hit
    _check(
        0 <= a < w and 0 <= b < h,
        f"#{key} 的点击点 ({a:.0f},{b:.0f}) 在 {w}×{h} 窗口外。检查消息区祖先的 min-height:0，避免新消息挤走输入栏",
    )
    _check(ok, f"#{key} 被遮住，实际命中 {actual}，请检查覆盖层的 pointer-events")

    def local(s, t):
        return QPoint(round(s * screen.width() / w), round(t * screen.height() / h))

    pt = local(a, b)
    target = host.childAt(screen.mapTo(host, pt))
    _check(target is not None and (target is screen or screen.isAncestorOf(target)), f"#{key} 被网页外部遮住")
    ancestor = target
    while ancestor is not None and ancestor is not screen:
        _check(ancestor.objectName() != "drifoxFrontendPanel", f"#{key} 被嵌入面板遮住")
        ancestor = ancestor.parentWidget()
    pos = target.mapFrom(screen, pt)
    left = Qt.MouseButton.LeftButton
    mods = Qt.KeyboardModifier.NoModifier
    if len(pts) == 4:
        end = target.mapFrom(screen, local(a + (pts[2] - x) * width, b + (pts[3] - y) * height))
        cast(Callable, QTest.mousePress)(target, left, mods, pos)
        try:
            for i in range(1, 9):
                point = pos + (end - pos) * i / 8
                event = QMouseEvent(
                    QEvent.Type.MouseMove,
                    QPointF(point),
                    QPointF(target.mapToGlobal(point)),
                    Qt.MouseButton.NoButton,
                    left,
                    mods,
                )
                QApplication.sendEvent(target, event)
        finally:
            cast(Callable, QTest.mouseRelease)(target, left, mods, end)
    else:
        cast(Callable, QTest.mouseClick)(target, left, mods, pos)
    yield 100
    return target


def _type(screen, key, value):
    yield from _js(
        screen,
        """(()=>{
        if(!el||!('value' in el)||el.disabled||el.readOnly)throw Error('目标无法编辑 '+key)
        el.value=x;el.dispatchEvent(new Event('input',{bubbles:true}));return true;
    })()""",
        key,
        value,
    )
    yield 110


def _wait(screen, expression, why, key="", value="", seconds=4):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if (yield from _js(screen, expression, key, value)):
            return
        yield 75
    problem = yield from _js(screen, "document.getElementById('frontError')?.textContent")
    raise ValueError(why + ("。" + str(problem)[:240] if problem else ""))


_OBSERVE = """(()=>{
 const get=id=>document.getElementById(id);
 const rect=e=>{const r=e.getBoundingClientRect();return [r.left,r.top,r.width,r.height].map(Math.round)};
 const bubble=(role,text)=>{
    const node=Array.from(document.querySelectorAll('[data-role="'+role+'"]')).reverse()
       .find(e=>e.textContent.replace(/\\s/g,'').includes(text.replace(/\\s/g,'')));
    if(!node)throw Error('找不到 data-role='+role+' 的独立消息正文');
    const [l,t,w,h]=rect(node);
    if(w<=0||h<=0||node.scrollHeight>h+3||node.scrollWidth>w+3)throw Error(role+' 正文内部被裁切 '+[w,h,node.scrollHeight]);
    for(let p=node.parentElement;p;p=p.parentElement){
      const [a,b,c,d]=rect(p), style=getComputedStyle(p);
      if((style.overflowY!=='visible'&&(t<b-3||t+h>b+d+3))||
         (style.overflowX!=='visible'&&(l<a-3||l+w>a+c+3)))throw Error(role+' 气泡裁切 '+[l,t,w,h]+' 父区域 '+[a,b,c,d]+' 滚动 '+p.scrollTop);
    }
    if(l< -2||t< -2||l+w>innerWidth+3||t+h>innerHeight+3||getComputedStyle(node).visibility==='hidden')throw Error(role+' 正文在窗口外');
    return [rect(node),parseFloat(getComputedStyle(node).fontSize)]
 };
 const u=bubble('user',key),v=bubble('assistant',x);
 const buttons=Array.from(document.querySelectorAll('button')).filter(b=>b.offsetWidth&&b.offsetHeight);
 return {editor:rect(get('frontInput')),send:rect(get('frontSend')),reply:v[0],question:u[0],
    font_px:Math.min(u[1],v[1]),focus:get('frontInput').tabIndex>=0,
    buttons:buttons.length,small_targets:buttons.filter(b=>Math.min(...rect(b).slice(2))<28).length,
    anchors:{frontExit:rect(get('frontExit')),frontNew:rect(get('frontNew')),frontStop:rect(get('frontStop'))},
    scroll:Array.from(document.querySelectorAll('*')).some(e=>['auto','scroll'].includes(getComputedStyle(e).overflowY)),
    viewport:[innerWidth,innerHeight]};
})()"""


def _readable_panel(frame):
    layout = frame.layout()
    if not layout or not layout.count():
        return False
    item = layout.itemAt(0)
    content = item.widget() if item is not None else None
    if content is not None and content.objectName() == "drifoxFrontendForm":
        content = content.widget()
    if not content or not content.isVisible():
        return False
    bounds = content.rect()
    parent = content.parentWidget()
    while parent is not None:
        bounds = bounds.intersected(parent.rect().translated(content.mapFrom(parent, QPoint(0, 0))))
        parent = parent.parentWidget()
    return bounds.width() >= 120 and bounds.height() >= 72


def drive(host, view, screen, case, base, result, active, sid):
    result.update(engine="Servo", widgets=1)
    steps = result["steps"]
    yield from _wait(
        screen,
        "document.documentElement.dataset.frontReady==='1'",
        "网页未就绪，请检查 frontInput、renderChat 和脚本",
        seconds=8,
    )
    steps.append("mount")
    first = view.grab().toImage()
    yield 430
    after = view.grab().toImage()
    result["animation_samples_changed"] = sum(
        first.pixel(x, y) != after.pixel(x, y)
        for x in range(0, first.width(), 12)
        for y in range(0, first.height(), 12)
    )
    if active:
        _check((yield from _js(screen, "el.value", "frontInput")) == "接续草稿", "未读取当前草稿")
        steps.append("attach")
    box = yield from _click(host, screen, "frontInput")
    yield from _type(screen, "frontInput", "")
    cast(Callable, QTest.keyClick)(box, Qt.Key.Key_A)
    yield from _wait(screen, "el.value.toLowerCase()==='a'", "网页输入框无法接收键盘字符", "frontInput")
    cast(Callable, QTest.keyClick)(box, Qt.Key.Key_Backspace)
    yield from _wait(screen, "!el.value", "网页输入框退格失败", "frontInput")
    steps.append("keyboard")
    yield from _type(screen, "frontInput", case["text"])
    yield from _click(host, screen, "frontSend")
    steps.append("click")
    received = """Array.from(document.querySelectorAll('[data-role="assistant"]')).some(n=>n.textContent.includes(x))"""
    yield from _wait(
        screen,
        received,
        "客户端未在网页气泡收到回复，检查 data-role 和消息绑定",
        value=case["expect"],
        seconds=case["wait"],
    )
    _check(not (yield from _js(screen, "el.value", "frontInput")), "输入框未清空")
    metrics = runpy.run_path(str(Path(__file__).with_name("metrics.py")))
    for name, w, h in (("wide", 1320, 870), ("narrow", 1080, 755)):
        host.resize(w, h)
        yield 550
        _check(screen.size() == host.size() and host.width() <= w, "网页没有填满整窗或固定了最小尺寸")
        image = view.grab().toImage()
        _check(image.save(str(base / (name + ".png"))), "网页抓帧失败")
        data = yield from _js(screen, _OBSERVE, case["text"], case["expect"])
        ratio = image.width() / data["viewport"][0]
        data["contrast_estimate"] = [metrics["_contrast"](image, data[k], ratio) for k in ("question", "reply")]
        result.setdefault("layout", {})[name] = metrics["assess"](image, data)
        result[name] = [data[k][2:] for k in ("question", "reply")]
        steps.append(name)
    if active:
        state = active("state", session_id=sid)
        _check(
            any(m.get("role") == "assistant" and case["expect"] in str(m.get("content")) for m in state["messages"]),
            "没有在原会话收发",
        )
        steps.append("same_session")
    if marker := case.get("interrupt"):
        yield from _wait(screen, "document.documentElement.dataset.frontBusy!=='1'", "上一轮还未结束")
        yield from _type(screen, "frontInput", marker)
        yield from _click(host, screen, "frontSend")
        for _ in range(60):
            if (base / "streaming").exists():
                break
            yield 75
        yield 360
        _check((base / "streaming").exists() and not (base / "disconnected").exists(), "第二轮长回复没有开始")
        start = time.monotonic()
        yield from _click(host, screen, "frontStop")
        for _ in range(45):
            if (base / "disconnected").exists():
                break
            yield 80
        _check((base / "disconnected").exists(), "网页停止按钮未中断后端长回复")
        result["stop_ms"] = round((time.monotonic() - start) * 1000)
        steps.append("stop_stream")
        yield 400
    yield from _click(host, screen, "frontNew")
    yield from _wait(screen, "!(" + received + ")", "未切换到新会话", value=case["expect"])
    steps.append("new")
    for step in case.get("steps", []):
        action, key = step["action"], step["target"]
        text = step.get("text", "")
        if action in ("click", "drag"):
            # 附加操作可能位于长列表中。只在可滚动的容器内寻找，基本聊天控件始终按原位置验收。
            if key not in {"frontInput", "frontSend", "frontNew", "frontStop", "frontExit"}:
                scrolled = yield from _js(
                    screen,
                    """(()=>{
                  if(!el)return false;
                  const r=el.getBoundingClientRect();
                  const x=r.left+r.width/2,y=r.top+r.height/2;
                  if(x>=0 && y>=0 && x<innerWidth && y<innerHeight && el.contains(document.elementFromPoint(x,y)))return false;
                  for(let p=el.parentElement;p;p=p.parentElement){
                    const css=getComputedStyle(p);
                    if ((/^(auto|scroll)$/.test(css.overflowY) && p.scrollHeight>p.clientHeight) ||
                        (/^(auto|scroll)$/.test(css.overflowX) && p.scrollWidth>p.clientWidth)) {
                      el.scrollIntoView({block:"center",inline:"nearest"});
                      return true;
                    }
                  }
                  return false;
                })()""",
                    key,
                )
                if scrolled:
                    yield 260
            yield from _click(host, screen, key, step.get("points", []))
        elif action == "scroll":
            _check(
                (yield from _js(screen, "el && (el.scrollIntoView({block:'center'}),true)", key)), f"没有找到 #{key}"
            )
            yield 260
        elif action == "panel":
            for _ in range(32):
                frames = [
                    child
                    for child in screen.findChildren(QWidget)
                    if child.objectName() == "drifoxFrontendPanel"
                    and child.property("panel") == key
                    and child.isVisible()
                ]
                if any(_readable_panel(frame) for frame in frames):
                    break
                yield 90
            else:
                raise ValueError(f"{key} 没有可用的面板区域，请检查容器显隐、滚动位置和尺寸")
        elif action == "type":
            yield from _type(screen, key, text)
        elif action == "contains":
            yield from _wait(
                screen,
                "el && (el.matches('input,textarea,select')?el.value:el.textContent).includes(x) && el.offsetWidth>0",
                f"{key} 未显示 {text}",
                key,
                text,
            )
        elif action == "enter":
            target = yield from _click(host, screen, key)
            cast(Callable, QTest.keyClick)(target, Qt.Key.Key_Return)
        steps.append(f"{action}({key})")
        yield 150
    if case.get("steps"):
        _check(view.grab().save(str(base / "scenario.png")), "交互后抓帧失败")
    yield from _click(host, screen, "frontExit")
    yield 420
    _check(sip.isdeleted(view) or not view.isVisible(), "退出后仍覆盖原窗口")
    steps.append("exit")
