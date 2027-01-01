import sys, time, threading, asyncio
sys.path.insert(0, "/Users/dingma/work/DriFox/DriFox")
import importlib
import plugins
# set plugins .- package path
m_plugin = types.ModuleType("tmp_tb"); m_plugin.__path__ = ["/Users/dingma/work/DriFox/DriFox/plugins/tool_backend"]
import types
sys.meta_path.insert(0, type("F", (), {"find_spec": staticmethod(lambda fullname, path=None, target=None: __import__('importlib.machinery', fromlist=['PathFinder']).PathFinder.find_spec(fullname.replace('tmp_tb', 'tb_pkg'), ['/Users/dingma/work/DriFox/DriFox/plugins/tool_backend'] if fullname.startswith('tmp_tb') else None)) if fullname.startswith('tmp_tb') else None})())
