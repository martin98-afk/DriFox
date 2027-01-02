"""桌面 API 只接受窗口读取操作和设置变更通知，地址由服务自身持有。"""

from ..dependencies import base_settings
from . import api_server
from .session_handler import APISessionHandler


def bind(model_reader, workdir_reader):
    handler = APISessionHandler(lambda: None, model_reader=model_reader, workdir_reader=workdir_reader)
    service = api_server.LLMAPIService
    service.set_session_handler(handler)

    def release():
        # 热更新后旧窗口退出不能停止新窗口的监听。
        if service.get_session_handler() is handler:
            service.set_session_handler(None)
            api_server.stop_llm_api_service()

    return release


def running() -> bool:
    return api_server.is_service_running()


def _start(cfg):
    port = cfg.llm_api_port.value
    if type(port) is not int or not cfg.llm_api_port.validator.validate(port):
        raise ValueError("本地 API 端口无效")
    service = api_server.get_llm_api_service()
    service.port = port
    # start 会等待前一代监听退出，并保持原有 host，避免重启时扩大监听范围。
    service.start(background=True)


def enabled_changed():
    cfg = base_settings()
    if cfg.llm_api_enabled.value is True:
        if not running():
            _start(cfg)
    elif running():
        api_server.stop_llm_api_service()


def port_changed():
    cfg = base_settings()
    if cfg.llm_api_enabled.value is True and running():
        _start(cfg)
