"""Предпросмотр табло на своей машине: сеть не трогает, docs/data не меняет.

Запуск из папки проекта:  python -X utf8 tools/make_preview.py
Всё складывает в scratch/ (в git не идёт):
preview/      — реальная история как есть (eurasiacert ещё без проверок)
preview_ok/   — та же история + выдуманные проверки eurasiacert: все пять работают
preview_down/ — как preview_ok + идущий сейчас сбой ncarus
варианты/     — по одному файлу на вариант оформления, открываются двойным щелчком
"""
import json, pathlib, shutil, sys
from datetime import timedelta
PROJECT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
import check

root = PROJECT / "scratch"
root.mkdir(exist_ok=True)
page = (PROJECT / "docs" / "index.html").read_text(encoding="utf-8")
real = check.load_history()
real.sort(key=lambda r: (r["t"], r["site"]))
last = check.parse_t(real[-1]["t"])

def build(name, rows, now):
    d = root / name / "data"
    d.mkdir(parents=True, exist_ok=True)
    (root / name / "index.html").write_text(page, encoding="utf-8")
    rows = sorted(rows, key=lambda r: (r["t"], r["site"]))
    st = check.build_status(rows, now)
    (d / "status.json").write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    print(name, check.iso(now))
    return st

build("preview", real, last)

ok = list(real)
for r in real:
    if r["site"] == "fenix-siz":
        ok.append({**r, "site": "eurasiacert", "state": "up", "code": 200, "ms": 1900, "bytes": 312151, "err": ""})
st_ok = build("preview_ok", ok, last)

down = list(ok)
for i in range(1, 43):          # ncarus лежит 42 минуты, перепроверка каждую минуту
    down.append({"site": "ncarus", "t": check.iso(last + timedelta(minutes=i)), "state": "down",
                 "attempts": 1, "code": 0, "ms": 30021, "bytes": 0, "err": "таймаут 30 с"})
build("preview_down", down, last + timedelta(minutes=42))

# Самостоятельные файлы: данные вшиты внутрь, «проверено» = момент открытия.
FETCH = "await fetch('data/status.json?_=' + Date.now(), {cache:'no-store'})"
DEFAULT = "|| 'm').toLowerCase()"
assert page.count(FETCH) == 1 and page.count(DEFAULT) == 1
out = root / "варианты"
out.mkdir(exist_ok=True)
data = json.dumps(st_ok, ensure_ascii=False)
for v, title in [("a1", "А1 — синий и оранжевый"), ("a2", "А2 — бирюза и малиновый"),
                 ("b", "B — ситуационный центр"), ("c", "C — скетч"),
                 ("m", "D — матрица"), ("an", "E — в стиле Anthropic")]:
    html = page.replace(DEFAULT, f"|| '{v}').toLowerCase()")
    html = html.replace(FETCH, "new Response(JSON.stringify(Object.assign(" + data + ", {generated: new Date().toISOString()})))")
    (out / f"{title}.html").write_text(html, encoding="utf-8")
print("варианты:", [p.name for p in sorted(out.glob('*.html'))])
