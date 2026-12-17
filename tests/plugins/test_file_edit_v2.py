import importlib.util
import sys
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[2]

SPEC = importlib.util.spec_from_file_location("file_edit_v2_test", ROOT / "plugins/system-core/tools/_file_edit_v2.py")
EDIT = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = EDIT
SPEC.loader.exec_module(EDIT)
@pytest.mark.parametrize("base,edits,visible,expected", [
    ("a=1\nb=2\nc=3\n", [{"action":"replace","start_line":1,"end_line":1,"text":"a=10\n"},{"action":"insert_before","line":3,"text":"x=0\n"}], ((1,3),), "a=10\nb=2\nx=0\nc=3\n"),
    ("a\nb\n", [{"action":"insert_after","line":1,"text":"x\n"}], ((1,2),), "a\nx\nb\n"),
])
def test_batch_edits_use_snapshot_lines(base,edits,visible,expected):
    assert EDIT.apply(base,edits,visible)==expected

def test_unrelated_external_change_merges():
    base="def a():\n    return 1\n\ndef b():\n    return 2\n"
    current=base.replace("return 1","return 10")
    desired=base.replace("return 2","return 20")
    assert EDIT.merge(base,current,desired)==current.replace("return 2","return 20")

def test_overlapping_external_change_rejects():
    with pytest.raises(ValueError,match="目标区间已被外部修改"):
        EDIT.merge("x=1\n","x=2\n","x=3\n")

def test_idempotent_retry():
    desired="x=2\n"
    assert EDIT.merge("x=1\n",desired,desired)==desired

def test_rejects_edits_outside_seen_ranges():
    with pytest.raises(ValueError,match="超出已读取区间"):
        EDIT.apply("a\nb\n",[{"action":"replace","start_line":2,"end_line":2,"text":"x\n"}],((1,1),))

def test_rejects_overlapping_batch():
    with pytest.raises(ValueError,match="重叠"):
        EDIT.apply("a\nb\nc\n",[{"action":"replace","start_line":1,"end_line":2,"text":"x\n"},{"action":"replace","start_line":2,"end_line":2,"text":"y\n"}],((1,3),))

def test_symbol_outline_and_read():
    modpath=ROOT / "plugins/system-core/tools/_file_read_v2.py"
    spec=importlib.util.spec_from_file_location("file_read_v2_test",modpath)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    source="class A:\n    def f(self):\n        return 1\n"
    assert "A.f" in module.outline(source,".py")
    assert "return 1" in module.read_symbols(source,".py",["A.f"])

def test_atomic_edit_and_preserves_bom(tmp_path):
    path=tmp_path/"x.py"
    path.write_bytes(b"\xef\xbb\xbf"+"a=1\n".encode())
    store=EDIT.Store()
    path_owner=(None,"test",str(tmp_path))
    ref=store.issue(path_owner,path,b"a=1\n",[(1,1)])
    ctx={"workdir":str(tmp_path),"session_id":"test","services":{"window_state":{"get":lambda key: store,"set":lambda key,value:None}}}
    result,note=EDIT.edit(ctx,path,ref,[{"action":"replace","start_line":1,"end_line":1,"text":"a=2\n"}])
    assert result=="a=2\n" and not note
    assert path.read_bytes()==b"\xef\xbb\xbf"+"a=2\n".encode()
