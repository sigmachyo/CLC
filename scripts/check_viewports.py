"""Run against local dev server only; optional playwright + Chromium."""
import os
from playwright.sync_api import sync_playwright
base = "http://127.0.0.1:8765"
with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH","/usr/bin/chromium"), args=["--no-sandbox"])
    for width,height in [(320,640),(390,844),(768,1024),(1024,768),(1440,900),(1920,1080)]:
        page=browser.new_page(viewport={"width":width,"height":height})
        for url in ["/","/events/","/about/","/visit/","/alpha/"]:
            response=page.goto(base+url)
            assert response.status==200,(width,url,response.status)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"),(width,url,"horizontal overflow")
            assert page.locator("main h1").count()==1,(width,url,"heading")
            assert page.locator("link[rel=stylesheet]").count()==1
        print(f"{width}×{height}: 5 pages OK")
        if width in (390,1440):
            page.goto(base+"/")
            page.screenshot(path=f"/tmp/kclc-{width}.png",full_page=True)
        page.close()
    browser.close()
