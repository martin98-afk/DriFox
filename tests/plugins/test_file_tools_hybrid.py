"""混合协议：直接走磁盘与真实工具返回值。"""
from importlib import import_module

import pytest

ft = import_module('plugins.system-core.tools.file_tools')


@pytest.fixture
def case(tmp_path):
    path = tmp_path / 'sample.py'
    path.write_bytes(b'a = 1\r\nb = 1\r\na = 1\r\nb = 1\r\n')
    ctx = {'workdir': str(tmp_path)}
    ref = ft._read_impl(ctx, path=path.name, endline=2).data['ref']
    return path, ctx, ref


def test_mixed_adjacent_and_scoped_reuse(case):
    p, ctx, ref = case
    r = ft._multi_edit_impl(ctx, path=p.name, ref=ref, edits=[
        {'start_line': 1, 'text': 'a = 2'}, {'oldString': 'b = 1', 'newString': 'b = 3'}])
    assert r.success, r.error
    assert p.read_bytes() == b'a = 2\r\nb = 3\r\na = 1\r\nb = 1\r\n'
    r = ft._edit_impl(ctx, path=p.name, ref=r.data['ref'], oldString='b = 3', newString='b = 5')
    assert r.success and 'b = 5' in p.read_text()
    assert not ft._edit_impl(ctx, path=p.name, ref=r.data['ref'], oldString='b = 1', newString='oops').success


def test_adjacent_batch_in_repeated_block(case):
    p, ctx, ref = case
    r = ft._multi_edit_impl(ctx, path=p.name, ref=ref, edits=[
        {'start_line': 1, 'text': 'x = 2'}, {'start_line': 2, 'text': 'y = 3'}])
    assert r.success and p.read_text().startswith('x = 2\ny = 3\n')


@pytest.mark.parametrize('args', [dict(), dict(oldString='1', newString='2'),
    dict(oldString='a', newString='a'), dict(oldString='a'), dict(oldString='a', newString='('),
    dict(edits=[{'oldString':'a', 'newString':'x'}, {'start_line':1, 'text':'q = 1'}]),
    dict(edits=[{'start_line':1, 'text':'q = 1'}, None]),
    dict(oldString='a', newString='x', edits=[{'start_line':2, 'text':'q = 1'}])])
def test_invalid_or_ambiguous_never_writes(case, args):
    p, ctx, ref = case
    before = p.read_bytes()
    assert not ft._edit_impl(ctx, path=p.name, ref=ref, **args).success
    assert p.read_bytes() == before


def test_short_stale_and_missing_ref(case):
    p, ctx, ref = case
    p.write_text('a = 2\nb = 3\n')
    assert not ft._edit_impl(ctx, path=p.name, ref=ref, oldString='a', newString='x').success
    assert 'ref' in ft._edit_impl(ctx, path=p.name, edits=[{'start_line':1, 'text':'x = 1'}]).error


def test_grep_visible_only_and_python_names(case):
    p, ctx, _ = case
    p.write_text('a = 1  # a\nb = "a"\na = 3\n')
    g = ft._grep_impl(ctx, path=p.name, pattern='a', max_matches=2)
    assert '结果未全部展示' in g.content
    ref = g.data['refs'][p.name]
    r = ft._edit_impl(ctx, path=p.name, ref=ref, oldString='a', newString='z', replaceAll=True, identifier=True)
    assert r.success and p.read_text() == 'z = 1  # a\nb = "a"\na = 3\n'


def test_long_window_and_followup(case):
    _, ctx, _ = case
    p = ft.Path(ctx['workdir']) / 'data.json'
    before = 'x' * 1000 + 'needleX' + 'y' * 1000 + 'hidden'
    p.write_text(before)
    g = ft._grep_impl(ctx, path=p.name, pattern='needleX')
    assert 'needleX' in g.content and len(g.content) < 340
    ref = g.data['refs'][p.name]
    assert not ft._edit_impl(ctx, path=p.name, ref=ref, edits=[{'start_line':1, 'text':'oops'}]).success
    r = ft._edit_impl(ctx, path=p.name, ref=ref, oldString='needleX', newString='changed-longer')
    assert r.success and p.read_text() == before.replace('needleX', 'changed-longer')
    assert not ft._edit_impl(ctx, path=p.name, ref=r.data['ref'], oldString='hidden', newString='oops').success


def test_cache_keeps_syntax_check(case, monkeypatch):
    p, ctx, ref = case
    engine = ft._edit_engine
    calls = []
    parse = engine.ast.parse
    def counted(src, *args, **kwargs):
        calls.append(src)
        return parse(src, *args, **kwargs)
    with monkeypatch.context() as m:
        m.setattr(engine.ast, 'parse', counted)
        r = ft._edit_impl(ctx, path=p.name, ref=ref, oldString='a', newString='unique_91823')
        count = len(calls)
        bad = ft._edit_impl(ctx, path=p.name, ref=r.data['ref'], oldString='unique_91823', newString='(')
    assert r.success and not bad.success and len(calls) - count == 1


@pytest.mark.parametrize('tail', [b'', b'\n'])
def test_insert_end_and_reuse_scope(case, tail):
    p, ctx, _ = case
    p.write_bytes(b'hidden = 0\nseen = 1' + tail)
    ref = ft._read_impl(ctx, path=p.name, startline=2).data['ref']
    r = ft._edit_impl(ctx, path=p.name, ref=ref, edits=[{'action':'insert_after', 'line':2, 'text':'z = 3'}])
    assert r.success and p.read_bytes() == b'hidden = 0\nseen = 1\nz = 3\n'
    assert not ft._edit_impl(ctx, path=p.name, ref=r.data['ref'], oldString='hidden', newString='oops').success
    assert ft._edit_impl(ctx, path=p.name, ref=r.data['ref'], edits=[{'start_line':3, 'text':'z = 4'}]).success


def test_grep_context_and_truncation_are_not_authority(case, monkeypatch):
    p, ctx, _ = case
    result = ft._grep_impl(ctx, path=p.name, pattern='^a', context=1, max_matches=1)
    ref = result.data['refs'][p.name]
    assert not ft._edit_impl(ctx, path=p.name, ref=ref, oldString='b', newString='c').success
    monkeypatch.setattr(ft._ops, '_MAX_GREP_CONTENT_LENGTH', 32)
    result = ft._grep_impl(ctx, path=p.name, pattern='1')
    assert '[ref=' not in result.content and not result.data


def test_window_state_upgrade(case):
    p, ctx, _ = case
    state = {'file_edit_v2': object()}
    ctx['services'] = {'window_state': {'get':state.get, 'set':state.__setitem__}}
    result = ft._grep_impl(ctx, path=p.name, pattern='^a')
    assert result.success and result.data['text'] == result.content
    assert ft._edit_impl(ctx, path=p.name, ref=result.data['refs'][p.name], oldString='a', newString='z', replaceAll=True).success
    assert p.read_bytes() == b'z = 1\r\nb = 1\r\nz = 1\r\nb = 1\r\n'
