#!/usr/bin/env python3
"""Проверка доступности сайтов и сборка данных для табло.

Запускается GitHub Actions (см. .github/workflows/check.yml):
  python check.py                      — обычная проверка всех сайтов, раз в 30 минут
  python check.py --watch-until EPOCH  — пока есть упавшие сайты, перепроверять
                                         их раз в минуту до указанного времени
  python check.py --rebuild            — пересобрать status.json из истории, без запросов

Что считается «доступен»: HTTP 200 И полный HTML (больше MIN_BYTES байт).
Заглушка Beget (274 байта, код 200) и страница-ошибка DDoS-Guard — это НЕ
доступен. Один повтор через RETRY_AFTER секунд, чтобы не поднимать тревогу
из-за единичного сбоя сети.

Пишет:
  docs/data/history.jsonl — одна строка на сайт на проверку, хранится DAYS_KEEP дней
  docs/data/status.json   — сводка для табло (docs/index.html)
"""
import argparse
import json
import os
import sys
import time
import urllib.request
import urllib.error
import ssl
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

SITES = [
    {"id": "centrfenix", "name": "centrfenix.ru", "url": "https://centrfenix.ru/"},
    {"id": "fenix-siz", "name": "fenix-siz.ru", "url": "https://fenix-siz.ru/"},
    {"id": "ncarus", "name": "ncarus.ru", "url": "https://ncarus.ru/"},
    {"id": "csb-fenix", "name": "csb-fenix.ru", "url": "https://csb-fenix.ru/"},
    # добавлен 15.12.2026; check.centrfenix.ru и check.fenix-siz.ru в тот же день убраны
    {"id": "eurasiacert", "name": "eurasiacert.ru", "url": "https://eurasiacert.ru/"},
]

TIMEOUT = 30          # секунд на один запрос
RETRY_AFTER = 15      # пауза перед повтором при сбое
MIN_BYTES = 5000      # меньше — заглушка или страница ошибки, не сайт
SLOW_MS = 5000        # дольше — «медленно»
DAYS_KEEP = 90
INCIDENTS_KEEP = 30   # сколько последних сбоев сайта отдавать табло

# Как из отдельных проверок получается время простоя: состояние держится до
# следующей проверки. Если следующая пришла позже GAP_CAP, значит наблюдение
# прерывалось: одинаковое состояние по обе стороны паузы (до FILL_MAX)
# считаем непрерывным, иначе засчитываем один обычный интервал, дальше — «нет данных».
INTERVAL = timedelta(minutes=30)
GAP_CAP = timedelta(minutes=45)
FILL_MAX = timedelta(hours=6)

FAST_EVERY = 60       # секунд между перепроверками упавшего сайта
EXIT_CHANGED = 11     # код выхода --watch-until: состояние сменилось, пора коммитить

LOCAL_TZ = timezone(timedelta(hours=5))  # UTC+5, Москва +2 ч — часовой пояс пользователя

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "docs" / "data"
HISTORY = DATA / "history.jsonl"
STATUS = DATA / "status.json"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36 site-uptime/1.0",
    "Cookie": "beget=begetok",
    "Accept": "text/html,*/*;q=0.8",
    "Accept-Language": "ru,en;q=0.5",
}


def fetch(url: str) -> dict:
    """Один запрос. Возвращает code, ms, bytes, err."""
    ctx = ssl.create_default_context()
    req = urllib.request.Request(url, headers=HEADERS)
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=ctx) as r:
            body = r.read()
            ms = int((time.perf_counter() - t0) * 1000)
            return {"code": r.status, "ms": ms, "bytes": len(body), "err": ""}
    except urllib.error.HTTPError as e:
        ms = int((time.perf_counter() - t0) * 1000)
        try:
            n = len(e.read())
        except Exception:
            n = 0
        return {"code": e.code, "ms": ms, "bytes": n, "err": f"HTTP {e.code}"}
    except Exception as e:  # таймаут, DNS, TLS, отказ соединения
        ms = int((time.perf_counter() - t0) * 1000)
        name = type(e).__name__
        msg = str(e).strip() or name
        if "timed out" in msg.lower() or name == "timeout":
            msg = f"таймаут {TIMEOUT} с"
        return {"code": 0, "ms": ms, "bytes": 0, "err": msg[:120]}


def classify(r: dict) -> str:
    if r["code"] == 200 and r["bytes"] >= MIN_BYTES:
        return "slow" if r["ms"] > SLOW_MS else "up"
    return "down"


def check_site(site: dict) -> dict:
    r = fetch(site["url"])
    state = classify(r)
    attempts = 1
    if state == "down":
        time.sleep(RETRY_AFTER)
        r2 = fetch(site["url"])
        attempts = 2
        if classify(r2) != "down":
            r, state = r2, classify(r2)
        else:
            r = r2
    if state == "down" and r["code"] == 200 and 0 < r["bytes"] < MIN_BYTES:
        r["err"] = f"код 200, но тело {r['bytes']} байт — заглушка, не сайт"
    return {"site": site["id"], "state": state, "attempts": attempts, **r}


def load_history() -> list:
    if not HISTORY.exists():
        return []
    out = []
    with HISTORY.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return out


def save_history(rows: list) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    with HISTORY.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def parse_t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def spans(rows: list, now: datetime) -> list:
    """Проверки одного сайта (по времени) → отрезки (начало, конец, 'up' | 'down')."""
    out = []
    for i, r in enumerate(rows):
        a = parse_t(r["t"])
        down = r["state"] == "down"
        if i + 1 < len(rows):
            b = parse_t(rows[i + 1]["t"])
            same = (rows[i + 1]["state"] == "down") == down
            if b - a > GAP_CAP and not (same and b - a <= FILL_MAX):
                b = a + INTERVAL
        else:
            b = min(now, a + GAP_CAP)
        out.append((a, max(a, b), "down" if down else "up"))
    return out


def merge(intervals: list) -> list:
    """Склеивает пересекающиеся и соприкасающиеся отрезки (начало, конец)."""
    out = []
    for a, b in sorted(intervals):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def minutes_per_day(intervals: list, first_day: date, n: int) -> list:
    """Сколько минут отрезков пришлось на каждый из n местных (UTC+5) дней."""
    day0 = datetime.combine(first_day, datetime.min.time(), LOCAL_TZ)
    sec = [0.0] * n
    for a, b in intervals:
        i = max(0, (a - day0).days)
        while i < n:
            ds = day0 + timedelta(days=i)
            if ds >= b:
                break
            part = (min(b, ds + timedelta(days=1)) - max(a, ds)).total_seconds()
            if part > 0:
                sec[i] += part
            i += 1
    return [round(x / 60) for x in sec]


def build_status(rows: list, now: datetime) -> dict:
    by_site = {s["id"]: [] for s in SITES}
    for r in rows:
        if r["site"] in by_site:
            by_site[r["site"]].append(r)
    first_day = now.astimezone(LOCAL_TZ).date() - timedelta(days=DAYS_KEEP - 1)
    sites_out, all_down, all_obs = [], [], []
    for s in SITES:
        sr = sorted(by_site[s["id"]], key=lambda r: r["t"])
        last = sr[-1] if sr else None
        sp = spans(sr, now)
        down_iv = merge([(a, b) for a, b, st in sp if st == "down"])
        obs_iv = merge([(a, b) for a, b, _ in sp])
        all_down += down_iv
        all_obs += obs_iv
        errs = {}
        for r in sr:
            if r["state"] == "down":
                errs.setdefault(r["t"], r.get("err", ""))
        is_down = bool(last) and last["state"] == "down"
        incidents = []
        for a, b in down_iv:
            still = is_down and b >= parse_t(last["t"])
            incidents.append({"start": iso(a), "end": iso(b), "min": round((b - a).total_seconds() / 60),
                              "err": errs.get(iso(a), ""), "resolved": not still})
        okms = [r["ms"] for r in sr if r["state"] != "down" and parse_t(r["t"]) >= now - timedelta(days=1)]
        sites_out.append({
            "id": s["id"], "name": s["name"], "url": s["url"],
            "state": last["state"] if last else "unknown",
            "last": last,
            "down_since": incidents[-1]["start"] if incidents and not incidents[-1]["resolved"] else None,
            "avg_ms_24h": int(sum(okms) / len(okms)) if okms else None,
            "down": minutes_per_day(down_iv, first_day, DAYS_KEEP),
            "obs": minutes_per_day(obs_iv, first_day, DAYS_KEEP),
            "incidents": incidents[-INCIDENTS_KEEP:][::-1],
        })
    return {
        "generated": iso(now),
        "interval_min": 30,
        "fast_sec": FAST_EVERY,
        "rules": {"min_bytes": MIN_BYTES, "slow_ms": SLOW_MS, "timeout_s": TIMEOUT},
        "days": [(first_day + timedelta(days=i)).isoformat() for i in range(DAYS_KEEP)],
        # по всем сайтам сразу: минуты, когда не работал хотя бы один (пересечения не удваиваются)
        "all": {"down": minutes_per_day(merge(all_down), first_day, DAYS_KEEP),
                "obs": minutes_per_day(merge(all_obs), first_day, DAYS_KEEP)},
        "sites": sites_out,
    }


# ---------- Telegram ----------
# Токен и чат берутся из переменных окружения (в GitHub — Secrets репозитория):
#   TELEGRAM_BOT_TOKEN — токен от @BotFather
#   TELEGRAM_CHAT_ID   — id личного чата или группы (у группы отрицательный)
# Без них уведомления молча отключены. Пишем только при смене состояния:
# «работал → упал» и «лежал → поднялся»; «медленно» считается «работает».


def tg_send(text: str) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        return
    data = urllib.parse.urlencode({"chat_id": chat, "text": text, "disable_web_page_preview": "1"}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            r.read()
        print("telegram: отправлено", flush=True)
    except Exception as e:  # уведомление не должно ронять проверку
        print(f"telegram: не отправлено — {str(e)[:120]}", flush=True)


def fmt_local(t: str) -> str:
    return parse_t(t).astimezone(LOCAL_TZ).strftime("%d.%m %H:%M")


def fmt_dur(seconds: int) -> str:
    m = seconds // 60
    if m < 60:
        return f"{m} мин"
    h, m = divmod(m, 60)
    return f"{h} ч {m:02d} мин"


def notify_changes(prev_rows: list, results: list) -> None:
    """Сравнивает состояние каждого сайта с прошлой проверкой и шлёт в Telegram."""
    last = {}
    for r in prev_rows:  # отсортированы по времени → останется последняя
        last[r["site"]] = r
    down_since = {}
    for r in prev_rows:  # начало текущего падения: первая down-проверка подряд
        if r["state"] == "down":
            down_since.setdefault(r["site"], r["t"])
        else:
            down_since.pop(r["site"], None)
    names = {s["id"]: s["name"] for s in SITES}
    lines = []
    for r in results:
        was = last.get(r["site"], {}).get("state")
        now_down = r["state"] == "down"
        was_down = was == "down"
        if was is None or now_down == was_down:
            continue
        name = names.get(r["site"], r["site"])
        if now_down:
            why = r["err"] or f"код {r['code']}"
            lines.append(f"🔴 {name} недоступен с {fmt_local(r['t'])} (UTC+5) — {why}. "
                         f"Перепроверяю каждую минуту.")
        else:
            start = down_since.get(r["site"], last[r["site"]]["t"])
            dur = int((parse_t(r["t"]) - parse_t(start)).total_seconds())
            lines.append(f"🟢 {name} снова работает ({r['ms']} мс), простой {fmt_dur(dur)}")
    if lines:
        tg_send("\n".join(lines) + "\n\nТабло: https://parctron-hub.github.io/site-uptime/")


def record(results: list, now: datetime) -> None:
    """Дописывает проверки в историю, шлёт уведомления, пересобирает сводку."""
    prev_rows = load_history()
    prev_rows.sort(key=lambda r: (r["t"], r["site"]))
    notify_changes(prev_rows, results)

    rows = prev_rows + results
    cutoff = now - timedelta(days=DAYS_KEEP)
    rows = [r for r in rows if parse_t(r["t"]) >= cutoff]
    rows.sort(key=lambda r: (r["t"], r["site"]))
    save_history(rows)
    write_status(rows, now)


def write_status(rows: list, now: datetime) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    STATUS.write_text(json.dumps(build_status(rows, now), ensure_ascii=False, indent=1), encoding="utf-8")


def show(site: dict, r: dict) -> None:
    print(f"{site['name']:16} {r['state']:5} code={r['code']} {r['ms']} ms {r['bytes']} B "
          f"{'повтор ' if r['attempts'] > 1 else ''}{r['err']}", flush=True)


def check_all() -> int:
    now = datetime.fromtimestamp(time.time(), timezone.utc).replace(microsecond=0)
    results = []
    for s in SITES:
        r = check_site(s)
        r["t"] = iso(now)
        results.append(r)
        show(s, r)
    record(results, now)
    return 0


def down_sites(rows: list) -> list:
    last = {}
    for r in sorted(rows, key=lambda r: r["t"]):
        last[r["site"]] = r["state"]
    return [s for s in SITES if last.get(s["id"]) == "down"]


def recheck(site: dict) -> dict:
    """Перепроверка упавшего сайта: один запрос, без паузы и повтора — следующий через минуту."""
    r = fetch(site["url"])
    return {"site": site["id"], "state": classify(r), "attempts": 1, **r}


def watch(until: float) -> int:
    """Пока есть упавшие сайты — перепроверять их раз в минуту, остальные не трогать.

    Возвращает EXIT_CHANGED, как только какой-то сайт поднялся (вызывающий
    коммитит и запускает снова), и 0, когда упавших нет или подошло время
    `until` — время обычной проверки всех сайтов.
    """
    while True:
        down = down_sites(load_history())
        if not down:
            return 0
        tick = (time.time() // FAST_EVERY + 1) * FAST_EVERY
        if tick > until - 45:       # обычная проверка вот-вот, не мешаем ей
            return 0
        time.sleep(tick - time.time())
        now = datetime.fromtimestamp(tick, timezone.utc)
        with ThreadPoolExecutor(len(down)) as pool:   # разом: пять таймаутов подряд не уложатся в минуту
            results = list(pool.map(recheck, down))
        for s, r in zip(down, results):
            r["t"] = iso(now)
            show(s, r)
        record(results, now)
        if any(r["state"] != "down" for r in results):
            return EXIT_CHANGED


def rebuild() -> int:
    rows = load_history()
    rows.sort(key=lambda r: (r["t"], r["site"]))
    now = parse_t(rows[-1]["t"]) if rows else datetime.fromtimestamp(time.time(), timezone.utc)
    write_status(rows, now)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Проверка доступности сайтов. Без ключей — сразу проверяет "
                                             "все сайты и переписывает docs/data (локально не запускать).")
    ap.add_argument("--watch-until", type=float, metavar="EPOCH",
                    help="перепроверять упавшие сайты раз в минуту до этого времени (секунды Unix)")
    ap.add_argument("--rebuild", action="store_true", help="пересобрать status.json из истории, без запросов")
    args = ap.parse_args(argv)
    if args.rebuild:
        return rebuild()
    if args.watch_until is not None:
        return watch(args.watch_until)
    return check_all()


if __name__ == "__main__":
    sys.exit(main())
