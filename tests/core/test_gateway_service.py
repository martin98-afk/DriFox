# -*- coding: utf-8 -*-
"""GatewayService（应用级 Gateway 服务）单测。

不依赖 Qt 事件循环的部分：平台解析。
"""

import io
import sys

from im_services.gateway import GatewayService, _gw_str_platform


def test_gw_str_platform():

    # 平台入参一律归一成 str（平台 id 即 registry 键，不设闭集）
    assert _gw_str_platform("feishu") == "feishu"
    assert _gw_str_platform("pt-awesome") == "pt-awesome"


def test_singleton():
    """同进程重复 get_instance 返回同一实例"""
    assert GatewayService.get_instance() is GatewayService.get_instance()


if __name__ == "__main__":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"OK   {fn.__name__}")
        except Exception as e:
            failed += 1
            print(f"FAIL {fn.__name__}: {e}")
    print(f"{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
