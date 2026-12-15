"""Тесты логики табло. Сеть не трогают: запросы и часы подменяются.

Запуск из папки проекта:  python -X utf8 -m pytest -q
"""
import json
from datetime import date

import pytest

import check


def T(s):
    return check.parse_t(s)


def row(site, t, state="up", **kw):
    down = state == "down"
    return {"site": site, "t": t, "state": state, "attempts": 1,
            "code": 502 if down else 200, "ms": 800, "bytes": 600 if down else 90000,
            "err": "HTTP 502" if down else "", **kw}


# ---------- сколько времени сайт лежал ----------

def test_spans_state_holds_until_next_check():
    rows = [row("a", "2026-12-01T10:00:00Z", "down"),
            row("a", "2026-12-01T10:01:00Z", "down"),
            row("a", "2026-12-01T10:02:00Z", "up")]
    s = check.spans(rows, T("2026-12-01T10:02:00Z"))
    assert s[0] == (T("2026-12-01T10:00:00Z"), T("2026-12-01T10:01:00Z"), "down")
    assert s[1] == (T("2026-12-01T10:01:00Z"), T("2026-12-01T10:02:00Z"), "down")
    assert s[2] == (T("2026-12-01T10:02:00Z"), T("2026-12-01T10:02:00Z"), "up")


def test_spans_slow_counts_as_up():
    rows = [row("a", "2026-12-01T10:00:00Z", "slow"), row("a", "2026-12-01T10:30:00Z", "up")]
    assert check.spans(rows, T("2026-12-01T10:30:00Z"))[0][2] == "up"


def test_spans_gap_with_changed_state_is_unknown_after_one_interval():
    # работал в 05:40, следующая проверка только в 13:54 и сайт лежит:
    # что было между — не знаем, «работал» засчитываем на одну обычную паузу
    rows = [row("a", "2026-12-01T05:40:00Z", "up"), row("a", "2026-12-01T13:54:00Z", "down")]
    s = check.spans(rows, T("2026-12-01T13:54:00Z"))
    assert s[0] == (T("2026-12-01T05:40:00Z"), T("2026-12-01T06:10:00Z"), "up")


def test_spans_gap_with_same_state_is_filled():
    # лежал в 05:40 и лежал в 09:40 — считаем, что лежал всё это время
    rows = [row("a", "2026-12-01T05:40:00Z", "down"), row("a", "2026-12-01T09:40:00Z", "down")]
    s = check.spans(rows, T("2026-12-01T09:40:00Z"))
    assert s[0] == (T("2026-12-01T05:40:00Z"), T("2026-12-01T09:40:00Z"), "down")


def test_spans_gap_longer_than_six_hours_is_never_filled():
    rows = [row("a", "2026-12-01T00:00:00Z", "down"), row("a", "2026-12-01T12:00:00Z", "down")]
    s = check.spans(rows, T("2026-12-01T12:00:00Z"))
    assert s[0] == (T("2026-12-01T00:00:00Z"), T("2026-12-01T00:30:00Z"), "down")


def test_spans_last_check_holds_until_now():
    rows = [row("a", "2026-12-01T10:00:00Z", "down")]
    assert check.spans(rows, T("2026-12-01T10:20:00Z"))[0][1] == T("2026-12-01T10:20:00Z")


def test_spans_last_check_holds_at_most_45_minutes():
    rows = [row("a", "2026-12-01T10:00:00Z", "down")]
    assert check.spans(rows, T("2026-12-01T12:00:00Z"))[0][1] == T("2026-12-01T10:45:00Z")


def test_merge_joins_overlapping_and_touching_intervals():
    a = [(T("2026-12-01T10:00:00Z"), T("2026-12-01T10:02:00Z")),
         (T("2026-12-01T10:02:00Z"), T("2026-12-01T10:05:00Z")),
         (T("2026-12-01T10:04:00Z"), T("2026-12-01T10:06:00Z")),
         (T("2026-12-01T11:00:00Z"), T("2026-12-01T11:10:00Z"))]
    assert check.merge(a) == [(T("2026-12-01T10:00:00Z"), T("2026-12-01T10:06:00Z")),
                              (T("2026-12-01T11:00:00Z"), T("2026-12-01T11:10:00Z"))]


def test_minutes_per_day_splits_at_local_midnight():
    # день считается по UTC+5: местная полночь — это 19:00 UTC
    iv = [(T("2026-12-01T18:30:00Z"), T("2026-12-01T19:30:00Z"))]
    assert check.minutes_per_day(iv, date(2026, 12, 1), 3) == [30, 30, 0]


# ---------- сводка для табло ----------

def status_for(rows, now="2026-12-15T10:10:00Z"):
    return check.build_status(sorted(rows, key=lambda r: (r["t"], r["site"])), T(now))


def site(st, sid):
    return next(s for s in st["sites"] if s["id"] == sid)


def test_status_lists_five_sites_without_check_subdomains():
    st = status_for([row("check-centrfenix", "2026-12-15T10:00:00Z", "down")])
    assert [s["id"] for s in st["sites"]] == ["centrfenix", "fenix-siz", "ncarus", "csb-fenix", "eurasiacert"]


def test_status_days_end_with_local_today():
    st = status_for([], now="2026-12-15T20:00:00Z")   # в UTC+5 уже 16 декабря, 01:00
    assert len(st["days"]) == check.DAYS_KEEP
    assert st["days"][-1] == "2026-12-16"
    assert st["days"][-2] == "2026-12-15"


def test_status_site_downtime_in_minutes_by_day():
    st = status_for([row("centrfenix", "2026-12-15T10:00:00Z", "down"),
                     row("centrfenix", "2026-12-15T10:01:00Z", "down"),
                     row("centrfenix", "2026-12-15T10:02:00Z", "up")])
    s = site(st, "centrfenix")
    assert s["down"][-1] == 2
    assert s["obs"][-1] == 10          # с 10:00 до 10:10 — под наблюдением
    assert s["down"][-2] == 0 and s["obs"][-2] == 0


def test_status_total_downtime_does_not_double_count_overlap():
    st = status_for([row("centrfenix", "2026-12-15T10:00:00Z", "down"),
                     row("centrfenix", "2026-12-15T10:02:00Z", "up"),
                     row("ncarus", "2026-12-15T10:01:00Z", "down"),
                     row("ncarus", "2026-12-15T10:03:00Z", "up")])
    assert site(st, "centrfenix")["down"][-1] == 2
    assert site(st, "ncarus")["down"][-1] == 2
    assert st["all"]["down"][-1] == 3   # 10:00–10:03, а не 2 + 2


def test_status_closed_incident_ends_at_first_good_check():
    st = status_for([row("centrfenix", "2026-12-15T09:30:00Z", "down", err="HTTP 502"),
                     row("centrfenix", "2026-12-15T09:31:00Z", "down", err="таймаут 30 с"),
                     row("centrfenix", "2026-12-15T09:47:00Z", "up")])
    s = site(st, "centrfenix")
    assert s["state"] == "up" and s["down_since"] is None
    assert s["incidents"] == [{"start": "2026-12-15T09:30:00Z", "end": "2026-12-15T09:47:00Z",
                               "min": 17, "err": "HTTP 502", "resolved": True}]


def test_status_open_incident_sets_down_since():
    st = status_for([row("ncarus", "2026-12-15T09:30:00Z", "up"),
                     row("ncarus", "2026-12-15T10:00:00Z", "down"),
                     row("ncarus", "2026-12-15T10:01:00Z", "down")])
    s = site(st, "ncarus")
    assert s["state"] == "down"
    assert s["down_since"] == "2026-12-15T10:00:00Z"
    assert s["incidents"][0]["resolved"] is False
    assert s["incidents"][0]["min"] == 10      # до момента сборки сводки, 10:10


def test_status_newest_incident_first():
    st = status_for([row("ncarus", "2026-12-14T10:00:00Z", "down"),
                     row("ncarus", "2026-12-14T10:30:00Z", "up"),
                     row("ncarus", "2026-12-15T09:00:00Z", "down"),
                     row("ncarus", "2026-12-15T09:30:00Z", "up")])
    assert [i["start"] for i in site(st, "ncarus")["incidents"]] == ["2026-12-15T09:00:00Z", "2026-12-14T10:00:00Z"]


# ---------- упавший сайт перепроверяется каждую минуту ----------

class Clock:
    def __init__(self, start):
        self.now = float(start)
        self.sleeps = []

    def time(self):
        return self.now

    def sleep(self, s):
        self.sleeps.append(s)
        self.now += s


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Свой каталог данных, свои часы, перехваченные запросы и Telegram."""
    monkeypatch.setattr(check, "DATA", tmp_path)
    monkeypatch.setattr(check, "HISTORY", tmp_path / "history.jsonl")
    monkeypatch.setattr(check, "STATUS", tmp_path / "status.json")
    w = type("W", (), {})()
    w.clock = Clock(T("2026-12-15T10:00:20Z").timestamp())
    monkeypatch.setattr(check.time, "time", w.clock.time)
    monkeypatch.setattr(check.time, "sleep", w.clock.sleep)
    w.fetched, w.sent = [], []
    w.answer = {"code": 200, "ms": 700, "bytes": 90000, "err": ""}

    def fake_fetch(url):
        w.fetched.append(url)
        return dict(w.answer)

    monkeypatch.setattr(check, "fetch", fake_fetch)
    monkeypatch.setattr(check, "tg_send", w.sent.append)
    w.history = lambda: [json.loads(x) for x in check.HISTORY.read_text(encoding="utf-8").splitlines()]
    return w


def test_watch_does_nothing_when_all_sites_work(world):
    check.save_history([row("centrfenix", "2026-12-15T10:00:00Z", "up")])
    assert check.watch(world.clock.now + 1800) == 0
    assert world.fetched == [] and world.clock.sleeps == []


def test_watch_rechecks_only_the_fallen_site_at_the_next_minute(world):
    check.save_history([row("centrfenix", "2026-12-15T10:00:00Z", "up"),
                        row("ncarus", "2026-12-15T10:00:00Z", "down")])
    code = check.watch(world.clock.now + 1800)
    assert world.fetched == ["https://ncarus.ru/"]
    last = world.history()[-1]
    assert (last["site"], last["state"], last["t"]) == ("ncarus", "up", "2026-12-15T10:01:00Z")
    assert code == check.EXIT_CHANGED


def test_watch_reports_recovery_with_downtime_to_telegram(world):
    check.save_history([row("ncarus", "2026-12-15T09:30:00Z", "down"),
                        row("ncarus", "2026-12-15T10:00:00Z", "down")])
    check.watch(world.clock.now + 1800)
    assert len(world.sent) == 1
    assert "ncarus.ru снова работает" in world.sent[0] and "простой 31 мин" in world.sent[0]


def test_watch_keeps_rechecking_every_minute_while_site_is_down(world):
    world.answer = {"code": 502, "ms": 300, "bytes": 585, "err": "HTTP 502"}
    check.save_history([row("ncarus", "2026-12-15T10:00:00Z", "down")])
    # до границы 5 минут: проверки в 10:01, 10:02, 10:03, 10:04; в 10:05 — уже обычная
    code = check.watch(T("2026-12-15T10:05:00Z").timestamp())
    times = [r["t"][11:16] for r in world.history() if r["t"] > "2026-12-15T10:00:00Z"]
    assert times == ["10:01", "10:02", "10:03", "10:04"]
    assert code == 0 and world.sent == []
    assert all(r["state"] == "down" for r in world.history())


def test_watch_recheck_is_a_single_request_without_retry_pause(world):
    world.answer = {"code": 502, "ms": 300, "bytes": 585, "err": "HTTP 502"}
    check.save_history([row("ncarus", "2026-12-15T10:00:00Z", "down")])
    check.watch(T("2026-12-15T10:02:00Z").timestamp())
    assert world.fetched == ["https://ncarus.ru/"]
    assert check.RETRY_AFTER not in world.clock.sleeps


def test_watch_updates_status_file(world):
    check.save_history([row("ncarus", "2026-12-15T10:00:00Z", "down")])
    check.watch(world.clock.now + 1800)
    st = json.loads(check.STATUS.read_text(encoding="utf-8"))
    assert site(st, "ncarus")["state"] == "up"


def test_rebuild_writes_status_from_history_without_requests(world):
    check.save_history([row("ncarus", "2026-12-15T10:00:00Z", "down")])
    assert check.main(["--rebuild"]) == 0
    st = json.loads(check.STATUS.read_text(encoding="utf-8"))
    assert st["generated"] == "2026-12-15T10:00:00Z"
    assert world.fetched == [] and len(world.history()) == 1
