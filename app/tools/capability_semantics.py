"""离线意图向量。原型表达用途而非工具名，不依赖外部服务。"""

from __future__ import annotations

import math
from array import array
from collections import defaultdict

# 一个维度是一个用途。短语可描述用户想得到的结果，也可描述插件的输入或产物。
_PROTOTYPES = {
    "meeting": "会议纪要|会议记录|开会|会上的讨论|会上讨论|会后|会议内容|会议录音|meeting minutes|meeting notes|meeting transcript",
    "tasks": "接下来要做|接下来需要做|需要完成的事|谁来做|谁负责|要做的事|待办|任务清单|行动项|任务分解|action items|next steps|todo|todos|tasks|follow up",
    "delegate": "分配给|分派给|分发给|交给各自|派发|派给|指派|assign|delegate|dispatch",
    "digest": "提炼|提取要点|重点是什么|归纳|整理成要点|概括|太长了|长话短说|摘要|summarize|summarise|summary|digest|key points",
    "slides": "给领导讲|演示文稿|幻灯片|路演|汇报材料|演示稿|每页一张|slide deck|pitch deck|slides|presentation|pptx",
    "sheet": "电子表格|工作簿|每行一条|按列整理|表格|透视表|spreadsheet|workbook|xlsx|excel|csv",
    "chart": "画图表|画成图|趋势图|看走势|看趋势|柱状图|折线图|可视化|图表|chart|plot|graph trends|visualization",
    "sales": "销售额|营业额|营收|卖了多少|销售数据|销售业绩|成交金额|revenue|sales|turnover",
    "report": "周报|月报|季报|年报|报告|报表|汇报材料|report|reports|reporting",
    "invoice": "发票|开票|票据|报销凭证|invoice|invoices|invoicing",
    "ticket": "报障|故障单|客诉|客户反馈|工单|support cases|issue tracker|ticket|tickets",
    "mail": "电子邮件|邮件|收件箱|发封信|写封信|发一封信|email|mail|inbox|smtp",
    "schedule": "哪天有空|腾个时间|安排会议|约个时间|空闲时间|日程|日历|calendar|schedule|availability",
    "reminder": "别让我忘|别忘了|到点叫我|提醒|remind|reminder|reminders",
    "translate": "换成英文|用中文怎么说|译成|翻译|translate|translation|localize",
    "ocr": "图里的字|图中的字|提取图片文字|扫描件|识别文字|文字识别|ocr|text recognition",
    "speech": "录音转|语音转|听写|字幕|语音识别|transcription|transcribe|speech to text|subtitles",
    "web": "上网查|网上找|网上查|网上搜|网页检索|网络搜索|网页搜索|联网搜索|web search|websearch|search the internet",
    "source": "在哪定义|在哪实现|实现在哪|跳到声明|跳转定义|查找引用|函数定义|语言服务器|go to definition|find references|lsp",
    "review": "把关代码|看看这次改动|检查改动|评审代码|代码审查|审查代码|合并请求|拉取请求|code review|pull request|merge request",
    "test": "跑一遍用例|跑用例|有没有回归|回归验证|运行测试|执行测试|测试套件|run tests|pytest|unittest|test suite",
    "debug": "排查故障|为什么报错|哪里出错|定位问题|找出原因|根因|调试|诊断|debug|diagnose|troubleshoot|root cause",
    "weather": "带伞|下雨|降雨|天气|气温|降水|weather|precipitation|rainfall",
    "vault": "保管口令|保管密码|门禁口令|密码库|密码管理|passwords|credentials|password manager",
    "archive": "打包压缩|压缩包|解压|归档|archive|zip|unzip|tarball",
    "pdf": "便携文档|合并页面|拆分页面|pdf",
}

# 中文短语用首个双字定位，英文用首词定位。仅在锚点命中后检查完整短语。
_ANCHORS = defaultdict(list)
for _axis, _phrases in _PROTOTYPES.items():
    for _phrase in _phrases.split("|"):
        _first = _phrase.split()[0] if _phrase.isascii() else _phrase[:2]
        _ANCHORS[_first].append((_axis, _phrase))


def encode(tokens, text: str) -> frozenset[str]:
    hints = _ANCHORS.keys() & tokens
    execution = "测试" in tokens and ("执行" in tokens or "运行" in tokens)
    if not hints and not execution:
        return frozenset()
    normalized = text.casefold().replace("_", " ").replace("-", " ")
    return frozenset({"test"} if execution else ()) | frozenset(
        axis
        for hint in hints
        for axis, phrase in _ANCHORS[hint]
        if phrase == hint or phrase in normalized
    )


class IntentIndex:
    """稀疏二值向量的倒排表。归一化点积即余弦相似度，不逐项扫描目录。"""

    def __init__(self):
        self.axes = defaultdict(lambda: array("Q"))

    def add(self, index, tokens, text):
        axes = encode(tokens, text)
        for axis in axes:
            self.axes[axis].append((index << 8) | len(axes))

    def similar(self, vector):
        hits = {}
        for axis in sorted(vector):
            for packed in self.axes.get(axis, ()):
                hits[packed] = hits.get(packed, 0) + 1
        for packed, overlap in hits.items():
            yield packed >> 8, overlap / math.sqrt(len(vector) * (packed & 255))
