"""普通会话续聊不能因为列表中还存在若干团队而重复生成每条普通记录。"""

from datetime import datetime, timedelta
from statistics import median
from time import perf_counter
from types import SimpleNamespace

import pytest

from plugins.session_storage import dependencies
from tests.perf.test_history_refresh_pipeline import _pipeline


@pytest.mark.perf
@pytest.mark.parametrize("teams", [0, 1, 100])
def test_refresh_with_teams(monkeypatch, tmp_path, teams):
    _, manager, page, scripts, refresh = _pipeline(monkeypatch, tmp_path)
    for i in range(teams * 3):
        record = manager._history_sessions[100 + i]
        record.update(team_run_id=f"run{i // 3}", agent_name=f"agent{i % 3}", project="项目0")
    service = SimpleNamespace(get_team_title_for_run_id=lambda run: "团队 " + run)
    monkeypatch.setattr(dependencies, "teams", lambda: service)
    monkeypatch.setattr(manager, "get_team_first_question", lambda run: "团队首问 " + run)
    refresh()
    scripts.clear()
    elapsed = []
    for i in range(15):
        stamp = (datetime.now() + timedelta(seconds=i)).strftime("%Y-%m-%d %H:%M:%S")
        messages = [{"role": "user", "timestamp": stamp, "content": f"新问题 {i}"}]
        sid = f"s{4500 - i}"
        start = perf_counter()
        assert manager.update_session_by_id(sid, messages, system_prompt="")
        refresh()
        elapsed.append((perf_counter() - start) * 1000)
        scripts.clear()
        rows = page._rows_cache[0]
        assert rows[0]["id"] == sid and len(rows) == 5000 - 2 * teams
        if teams:
            group = next(row for row in rows if row["team"])
            assert group["title"] == "团队 run0" and group["desc"] == "团队首问 run0"
            assert len(group["members"]) == 3
    print(f"mixed teams={teams} median_ms={median(elapsed[3:]):.3f}")
