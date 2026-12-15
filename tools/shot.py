"""Скриншот предпросмотра табло через Playwright (сам поднимает локальный сервер).

python -X utf8 tools/shot.py <папка> <ширина> <высота> <ISO-время «сейчас»> <файл> [v=вариант] [dark] [селектор для клика…]
Пример: python -X utf8 tools/shot.py scratch/preview_down 390 800 2026-12-15T10:43:30Z scratch/телефон.jpg v=m
Время «сейчас» подменяется, чтобы табло не писало «данные не обновлялись». У «матрицы» фон закреплён
за окном: для снимка всей страницы высоту окна брать не меньше высоты страницы.
"""
import sys, http.server, threading, functools, pathlib
from datetime import datetime
from playwright.sync_api import sync_playwright

folder, w, h, now, out = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4], sys.argv[5]
dark = "dark" in sys.argv[6:]
var = next((a[2:] for a in sys.argv[6:] if a.startswith("v=")), "")
clicks = [a for a in sys.argv[6:] if a != "dark" and not a.startswith("v=")]
handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=folder)
handler.log_message = lambda *a: None
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page(viewport={"width": w, "height": h}, color_scheme="dark" if dark else "light")
    errors = []
    pg.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.clock.set_fixed_time(datetime.fromisoformat(now.replace("Z", "+00:00")))
    pg.goto(f"http://127.0.0.1:{srv.server_address[1]}/index.html" + (f"?v={var}" if var else ""))
    pg.wait_for_selector(".site")
    pg.evaluate("document.fonts.ready")
    for c in clicks:
        pg.click(c)
    pg.wait_for_timeout(1200)
    fonts = pg.evaluate("[...document.fonts].filter(f=>f.status==='loaded').map(f=>f.family+' '+f.weight)")
    overflow = pg.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    pg.screenshot(path=out, full_page=True, type="jpeg", quality=72)
    print("fonts:", sorted(set(fonts)))
    print("horizontal overflow px:", overflow, "| page height:", pg.evaluate("document.documentElement.scrollHeight"))
    print("js errors:", errors)
    b.close()
