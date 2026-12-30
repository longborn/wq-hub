from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b=p.chromium.launch()
    t=b.new_page(viewport={"width":1440,"height":940})
    errors=[]
    t.on("pageerror",lambda e:errors.append(str(e)))
    t.on("response",lambda r:errors.append(str(r.status)+r.url) if r.status>=400 else None)
    t.goto('http://127.0.0.1:8765')
    t.locator('td.mono').first.wait_for(timeout=20000)
    t.screenshot(path='data/dashboard.png')
    t.locator('td.mono').first.click()
    t.locator('.drawer pre').first.wait_for()
    t.keyboard.press('Escape')
    for n in ['Alpha 中心','已提交','研究任务','今日工作台']:
        t.locator('aside').get_by_text(n,exact=True).click()
        t.locator('h1').get_by_text(n,exact=True).wait_for()
        if n in ['Alpha 中心','已提交']:
            t.locator('tbody tr').first.wait_for()
    print(t.locator('h1').inner_text(),errors)
    assert not errors
    b.close()
