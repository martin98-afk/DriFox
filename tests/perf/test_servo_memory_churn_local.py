import gc, sys, psutil
from PyQt5 import sip
from PyQt5.QtWidgets import QWidget
import pytest
from app.widgets.servo_view import ServoView
pytestmark = pytest.mark.perf

def test_local_churn(qtbot):
    owner=QWidget(); qtbot.addWidget(owner)
    def open_view(i):
        v=ServoView(owner, transparent=True, chat_owner=owner)
        v.resize(900,700)
        html=f'''<body><main>{''.join(f"<p style='height:20px'>round {i} row {j} {'text '*20}</p>" for j in range(1200))}</main><canvas id=c width=900 height=700></canvas><script>let c=document.querySelector('canvas').getContext('2d');for(let i=0;i<10000;i++){{c.fillStyle=`hsl(${{i%360}} 70% 50%)`;c.fillRect(i%900,i%700,3,3)}}</script></body>'''
        with qtbot.waitSignal(v.loadFinished,timeout=15000):v.setHtml(html)
        qtbot.waitUntil(lambda:not v._image.isNull(),timeout=5000)
        return v
    kept=open_view(0); host=kept._process; proc=psutil.Process(host.processId())
    def sample(tag):
        gc.collect();qtbot.wait(500);a=[];kept.requestDebugStats(a.append);qtbot.waitUntil(lambda:bool(a),timeout=5000)
        print('MEM',tag,'rss',round(proc.memory_info().rss/1048576,1),'threads',proc.num_threads(),'views',len(a[0]['views']),'stats',a[0]['views'])
    sample('base')
    reports=[]; original_dispatch=kept._dispatch
    def dispatch(event):
        if event.get('event')=='memory_report': reports.append(event)
        original_dispatch(event)
    kept._dispatch=dispatch
    kept._send('memory_report',id=880);qtbot.waitUntil(lambda:bool(reports),timeout=15000)
    print('REPORT base',reports[-1])
    for group in range(5):
        for j in range(5):
            v=open_view(group*5+j+1);v.shutdownRenderer();v.deleteLater();qtbot.wait(20)
        sample(f'after{(group+1)*5}')
        kept._send('memory_report',id=881+group);qtbot.waitUntil(lambda:len(reports)>group+1,timeout=15000);print('REPORT',group,reports[-1])
    kept.shutdownRenderer();qtbot.waitUntil(lambda:sip.isdeleted(host) or host.state()==host.NotRunning,timeout=10000)
