import sys
from playwright.sync_api import sync_playwright
name = sys.argv[1]; frag = sys.argv[2] if len(sys.argv) > 2 else ""
with sync_playwright() as p:
    b = p.chromium.launch(headless=True, executable_path="/root/browsers/chrome/chrome",
                          args=["--no-sandbox", "--disable-dev-shm-usage"])
    pg = b.new_page(viewport={"width": 420, "height": 900}, device_scale_factor=2)
    pg.goto("http://127.0.0.1:8788/" + frag)
    pg.wait_for_timeout(2500)
    pg.screenshot(path="/workspace/原型/直播录制-%s.png" % name, full_page=True)
    b.close()
print("ok", name)
