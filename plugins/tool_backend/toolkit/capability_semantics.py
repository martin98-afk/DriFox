"""离线意图向量。原型表达用途而非工具名，不依赖外部服务。"""

from __future__ import annotations

import math
import re
from array import array
from collections import defaultdict

# 跨语言编码意图只匹配任务动作或专用术语。具体承接者由工具注册元数据声明。
# 先判具体操作（工作树、后台进程、按路径查找），再判通用命令，避免宽泛词抢占。
_PATH = r"[\w./-]+\.[a-z0-9]{1,10}\b"
_CODING = {
    "web_fetch": (
        r"(?:打开|读取|抓取|访问|获取|查看).{0,24}(?:https?://\S+|链接|网页内容|\burl\b)"
        r"|\b(?:open|fetch|read) (?:a |the )?(?:url\b|https?://\S+|web ?page\b)"
    ),
    "web_search": r"(?:联网|上网|网上|网页|网络)(?:查|搜|检索)|\b(?:web search|search the (?:web|internet))\b",
    "orchestrate": r"(?:编排|串联|并发调用).{0,8}工具|\borchestrate (?:multiple )?tools\b",
    "agent_status": r"子(?:代理|智能体).{0,6}(?:进度|状态)|\bsubagent status\b",
    "todo_write": r"(?:新增|创建|更新|修改|添加).{0,6}待办|\b(?:add|update|create) (?:a )?todo\b",
    "todo_read": r"(?:查看|列出|读取).{0,6}待办|\b(?:show|list) todos\b",
    "memory_read": r"(?:读取|查看|查询).{0,6}(?:项目|长期|全局|助手)记忆|\bread project memory\b",
    "memory_write": r"(?:写入|保存到|加入).{0,6}(?:项目|长期|全局|助手)记忆|\bwrite project memory\b",
    "load_skill": r"(?:加载|调用).{0,8}技能|\bload (?:a )?skill\b",
    "manage_mcp": r"(?:列出|临时启用|查看|开启|关闭).{0,12}mcp\s*服务|\blist mcp servers\b",
    "handoff": r"(?:更新|生成|准备|写).{0,8}交接文档|\bupdate handoff\b",
    "artifacts": (
        r"(?:放入|展示在|放到|加入).{0,6}成果栏|\bshow artifacts\b"
        r"|(?:交付|(?:在)?(?:汇报|回复|总结)中(?:引用|展示)|展示(?:生成|导出|制作)的).{0,10}(?:图片|图像|截图|图表|视频|录屏|动图)"
        r"|\b(?:show|present|deliver) (?:the )?(?:generated|exported|final) (?:images?|screenshots?|videos?|charts?)\b"
    ),
    "worktree": r"工作树|\bworktrees?\b",
    "background_process": (
        r"(?:挂|放|转)(?:到|在)?后台|在后台.{0,6}(?:跑|运行|执行)|(?:起|启动|停止|关闭).{0,8}(?:前端|后端|本地)服务|(?:服务|进程)日志|后台(?:运行|启动|执行"
        r"|进程|任务|服务)|(?:启动|停止|重启|关闭|运行|查看|跟踪).{0,16}(?:开发服务|本地服务|后台任务|后台进程)"
        r"|(?:后台|开发服务器).{0,10}(?:日志|端口)|\b(?:background (?:task|job|process)|dev server|run in background)\b"
    ),
    "delegate_code": r"(?:委派|交给|派发|启动|调用).{0,10}(?:子代理|子智能体)|\b(?:delegate to|launch|spawn) (?:a )?subagent\b",
    "repository": (
        r"(?:仓库|项目|代码库).{0,8}(?:结构|架构概览|概况|全貌|怎么组织|如何组织)|(?:扫描|熟悉|概览).{0,6}(?:项目|仓库|代码库)|\b(?:repo(?:sitory)?"
        r"|codebase) (?:layout|overview|structure|map)\b"
    ),
    "file_pattern": (
        r"(?:名为|名字叫|文件名为).{1,40}的文件|(?:哪些|哪个)目录.{0,16}\w+\.\w+|(?:所有|查找|匹配).{0,12} [a-z0-9]+ 文件|(?:文件名|通配符|文件模式"
        r"|哪些.{0,8}测试文件)|(?:找出|查找|匹配|列出|找到|所有).{0,35}(?:\*\*?/|\.[a-z0-9]+ ?文件)"
        r"|\bfind (?:all )?\*\.\S+|\b(?:find|match|locate) (?:all )?files? (?:named|matching|by name"
        r"|with extension)|\bglob\b"
    ),
    "source_text": (
        r"(?:仓库|项目|代码).{0,8}(?:哪里|哪儿)(?:用|出现|包含)|(?:搜|查找).{0,8}(?:仓库|代码库|项目中|项目代码)|(?:正则|全文|全仓|全局|项目内"
        r"|代码库里).{0,6}(?:搜|查|匹配)|(?:哪些|哪个)文件.{0,10}(?:出现|包含|用到)"
        r"|(?:搜|查找).{0,16}(?:字符串|注释|错误消息|文本内容)|\b(?:grep|ripgrep|search for (?:text|a string)|find text)\b"
    ),
    "code_navigation": (
        r"(?:函数|接口|类|方法|变量).{0,12}(?:声明|哪些方法)|在哪(?:里)?声明|(?:文件|模块).{0,10}symbols|跳转?到?.{0,12}定义|定义在哪|在哪实现|(?:查找"
        r"|找下|查一下|列出|所有).{0,28}引用|谁(?:在)?调用|调用方|类型(?:错误|信息|诊断)|悬停|代码诊断|符号列表|类和方法|语言服务器"
        r"|\b(?:lsp|go to definition|definition of|find (?:all )?references|document symbols|hover type"
        r"|diagnostics|type errors?)\b"
    ),
    "file_batch": (
        r"(?:同一?个?文件).{0,12}(?:改|替换).{0,6}处|批量(?:编辑|替换|修改)|多处(?:替换|编辑|修改)|\b(?:multiple edits|batch edit"
        r"|multi[_ -]edit)\b"
    ),
    "file_patch": (
        rf"{_PATH}.{{0,42}}(?:替换为|改成|改为|更新为)"
        r"|(?:修改|编辑).{0,8}(?:现有文件|多个文件)|(?:函数|变量|方法)名.{0,20}(?:改成|改为)|(?:精确|文本|文案|局部|字符串)替换|(?:修改|改动).{0,12}(?:一行"
        r"|几行|函数体)|替换.{0,12}(?:文本|文件中)|\b(?:replace (?:this )?(?:exact )?text|edit (?:a |one )?line)\b"
    ),
    "file_create": (
        rf"(?:新建|创建|写入|覆盖|create|write)\s*.{{0,12}}{_PATH}"
        r"|(?:新建|创建|覆盖|写入).{0,10}文件|\b(?:create|write) (?:a )?(?:new )?(?:source |text |config )?file\b"
    ),
    "directory": (
        r"(?:列|查看|看看).{0,22}/.{0,6}(?:下面|有什么)|(?:列出|看看|查看).{0,8}(?:目录|文件夹)|(?:目录|文件夹).{0,6}有什么|(?:files in"
        r"|contents of) (?:the )?(?:current )?(?:folder|directory)|\blist (?:the )?directory\b"
    ),
    "file_read": (
        r"\b(?:view_image|view (?:a |the )?(?:local )?image)\b"
        r"|(?:查看|打开|看下|读取|显示).{0,8}(?:图片|截图|图像|照片)|^本地图片$"
        rf"|(?:打开|读取?|查看|看下|看一下|显示|\b(?:open|read|show)\b).{{0,50}}{_PATH}"
        r"|(?:打开|读取?|查看|看下|看一下|显示).{0,42}(?:文件内容|(?:第|最后|前|后).{1,8}行)"
        r"|\b(?:read|show) .{0,32}(?:file|lines? (?:of|\d+))\b"
    ),
    "command": (
        r"(?:查看|看看|检查|显示)?\s*git\s*(?:状态|变更|差异|日志)"
        r"|\b(?:git (?:status|log|diff|blame|show|branch|switch|checkout|add|commit|merge|rebase|stash|pull|push"
        r"|fetch|restore|tag)"
        r"|pytest|unittest|ruff|pyright|mypy|eslint|prettier|tsc|cargo test|go test|jest|vitest|lint|shell command"
        r"|build (?:the |a )?(?:project|docker image)|install (?:project )?dependencies"
        r"|(?:npm|pnpm|yarn|pip|uv|cargo|poetry) (?:install|add|sync|run|build|test)"
        r"|run (?:the )?(?:unit )?tests?|docker (?:build|compose))\b"
        r"|(?:执行|运行|跑|重跑).{0,12}(?:测试|单测|回归|用例|命令|迁移|格式化)|(?:工作区|暂存区)状态|提交(?:记录|历史)|(?:查看|检查|对比|看看).{0,16}(?:差异|diff)"
        r"|(?:单测|测试用例|回归测试).{0,8}(?:再跑|重跑|跑一遍)"
        r"|(?:项目|源码|模块).{0,10}(?:构建|编译|打包)|(?:分支|工作区).{0,12}(?:未|没)提交|未提交(?:的)?(?:修改|改动)|谁改.{0,10}行|git.{0,12}提交"
        r"|(?:切换|创建|合并|查看|列出).{0,14}分支|(?:安装|更新|同步).{0,10}依赖|(?:构建|编译|打包).{0,12}(?:项目|镜像|应用|源码)"
        r"|(?:查看|检查).{0,10}(?:python|node|java|go|rust|npm).{0,6}版本|格式化(?:代码|项目)"
    ),
}
_CODING_PATTERNS = [(name, re.compile(pattern, re.I)) for name, pattern in _CODING.items()]


def coding_intent(query: str, *, complete: bool = False) -> str:
    """一次只判断一个已拆分步骤，不用代码块、否定指令或说明性提问推断操作。"""
    if len(query) > 512 or re.search(
        r"\x60{3}|不要(?!阻塞)|禁止|不用|别执行|无需|只解释|解释一下|如何使用|怎么使用|是什么|什么是|^(?:explain|what is|do not|don't)\b",
        query,
        re.I,
    ):
        return ""
    for name, pattern in _CODING_PATTERNS:
        match = pattern.fullmatch if complete else pattern.search
        if match(query):
            return name
    return ""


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
    "mail": "电子邮件|邮件|邮箱|收件箱|发封信|写封信|发一封信|email|mail|inbox|smtp",
    "inventory": "库存|存货|在库数量|库存量|库存余额|inventory|stock level|in stock|stock on hand",
    "schedule": "哪天有空|腾个时间|安排会议|约个时间|空闲时间|日程|日历|calendar|schedule|availability",
    "reminder": "别让我忘|别忘了|到点叫我|提醒|remind|reminder|reminders",
    "translate": "换成英文|用中文怎么说|译成|翻译|translate|translation|localize",
    "ocr": "图里的字|图中的字|提取图片文字|扫描件|识别文字|文字识别|ocr|text recognition",
    "speech": "录音转|语音转|听写|字幕|语音识别|transcription|transcribe|speech to text|subtitles",
    "web": "上网查|网上关于|网上找|网上查|网上搜|网页检索|网络搜索|网页搜索|联网搜索|web search|websearch|search the internet",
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
        axis for hint in hints for axis, phrase in _ANCHORS[hint] if phrase == hint or phrase in normalized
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
        # 单个意图的倒排表中每个文档只出现一次，无需构建重叠计数字典。
        if len(vector) == 1:
            for packed in self.axes.get(next(iter(vector)), ()):
                yield packed >> 8, 1 / math.sqrt(packed & 255)
            return
        hits = {}
        for axis in sorted(vector):
            for packed in self.axes.get(axis, ()):
                hits[packed] = hits.get(packed, 0) + 1
        for packed, overlap in hits.items():
            yield packed >> 8, overlap / math.sqrt(len(vector) * (packed & 255))
