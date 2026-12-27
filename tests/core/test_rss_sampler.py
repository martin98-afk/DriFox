from types import SimpleNamespace

import pytest

import plugins.foundation.infra.rss_sampler as sampler_module
from plugins.foundation.infra.rss_sampler import RssSampler, _RssSample


class _FakeProcess:
    def __init__(self, pid: int, name: str, rss: int, children=()):
        self.pid = pid
        self._name = name
        self._rss = rss
        self._children = list(children)

    def memory_info(self):
        return SimpleNamespace(rss=self._rss)

    def name(self):
        return self._name

    def children(self, recursive=False):
        return self._children


def test_process_sample_keeps_rss_and_records_pressure_memory(monkeypatch):
    renderer = _FakeProcess(22, "drifox-servo-host", 645 * 1024 * 1024)
    unrelated = _FakeProcess(23, "helper", 50 * 1024 * 1024)
    parent = _FakeProcess(11, "python", 971 * 1024 * 1024, [renderer, unrelated])
    monkeypatch.setitem(sampler_module.sys.modules, "psutil", SimpleNamespace(Process=lambda: parent))
    monkeypatch.setattr(
        sampler_module,
        "_pressure_memory_mb",
        lambda pid, rss: {11: 1244.0, 22: 2401.0}.get(pid, rss),
    )

    sample = RssSampler._sample_once()

    assert sample.rss_mb == pytest.approx(971)
    assert sample.web_rss_mb == pytest.approx(645)
    assert sample.pressure_mb == pytest.approx(1244)
    assert sample.web_pressure_mb == pytest.approx(2401)
    assert sample.web_by_pid == {22: pytest.approx(645)}
    assert sample.web_pressure_by_pid == {22: pytest.approx(2401)}


def test_pressure_memory_falls_back_to_rss(monkeypatch):
    monkeypatch.setattr(sampler_module.sys, "platform", "linux")
    monkeypatch.setattr(sampler_module, "_darwin_footprint_mb", lambda pid: 0.0)

    assert sampler_module._pressure_memory_mb(11, 971) == pytest.approx(971)


def test_cached_pressure_totals_are_distinct_from_rss():
    sampler = RssSampler(interval_s=2)
    sampler._sample = _RssSample(
        971,
        645,
        sampler_module.time.monotonic(),
        {22: 645},
        1244,
        2401,
        {22: 2401},
    )

    assert sampler.cached_totals() == pytest.approx((971, 645))
    assert sampler.cached_pressure_totals() == pytest.approx((1244, 2401))
    assert sampler.web_pressure_by_pid() == {22: 2401}


def test_expired_cached_pressure_sample_is_ignored():
    sampler = RssSampler(interval_s=1)
    sampler._sample = _RssSample(971, 645, sampler_module.time.monotonic() - 3, pressure_mb=1244)

    assert sampler.cached_pressure_totals() == (0.0, 0.0)
