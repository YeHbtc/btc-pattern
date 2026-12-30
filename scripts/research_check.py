"""Check the unrendered text pages and V2.5 diagnostics on a local fixture."""
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, expect
from browser_check import URL, OUTPUT, INTERVALS, os, shutil


def verify(browser, width):
    p=browser.new_page(viewport={'width':width,'height':880}, timezone_id='America/New_York')
    errors=[]
    p.on('pageerror',lambda error: errors.append(str(error)))
    p.set_default_timeout(90000)
    p.goto(URL+'?interval=1h',wait_until='domcontentloaded')
    expect(p.locator('.evidence-summary')).to_be_visible()
    expect(p.locator('.evidence-summary .history-rate')).to_be_visible()
    p.locator('.evidence-references summary').click()
    expect(p.locator('.evidence-random')).to_contain_text('10,000')
    p.locator('.evidence-summary').screenshot(path=OUTPUT/f'evidence-{width}.png')
    assert p.evaluate('document.documentElement.scrollWidth')<=width+1
    p.get_by_role('button',name='历史验证',exact=True).click()
    expect(p.locator('.comparisons')).to_be_visible()
    check=p.get_by_role('button',name='运行验证',exact=True)
    check.locator('..').locator('select').select_option('10')
    check.click()
    expect(p.locator('.validation-paired tbody tr')).to_have_count(3)
    expect(p.locator('.validation-trends tbody tr')).to_have_count(3)
    assert len(set(p.locator('.validation-paired .metric-n').all_text_contents()))==1
    assert p.locator('.validation-plot canvas').count() or p.locator('.validation-plot svg').count()
    for kind,counts in [('modes',[6]),('periods',[6,4])]:
        p.locator('[data-compare="'+kind+'"]').click()
        groups=p.locator('.comparison-result')
        expect(groups).to_have_count(len(counts))
        for i,count in enumerate(counts):
            table=groups.nth(i)
            expect(table.locator('tbody tr')).to_have_count(count)
            assert len(set(table.locator('.metric-n').all_text_contents()))==1
            table.locator('summary').click()
            assert table.locator('details small').count()>0
            print(width,kind,table.locator('h3').inner_text())
        assert p.evaluate('document.documentElement.scrollWidth')<=width+1
        p.locator('.comparisons').screenshot(path=OUTPUT/f'{kind}-{width}.png')
    assert not errors,errors
    p.close()


def main():
    if urlsplit(URL).hostname not in ('127.0.0.1','localhost','::1'):
        raise SystemExit('Use only a local research fixture.')
    OUTPUT.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as pw:
        b=pw.chromium.launch(executable_path=os.getenv('CHROME_PATH') or shutil.which('chromium'))
        p=b.new_page(java_script_enabled=False,viewport={'width':390,'height':844})
        for path in ['', 'method']+['history/'+iv for iv in INTERVALS]:
            assert p.goto(URL+path).status==200
            expect(p.locator('main')).to_contain_text('相似分不代表上涨概率')
            if path!='method':
                expect(p.locator('main')).to_contain_text('中位涨跌')
            assert p.evaluate('document.documentElement.scrollWidth')<=391
        p.screenshot(path=OUTPUT/'no-js-15m.png',full_page=True)
        p.close()
        for size in [1450,390]:
            verify(b,size)
        b.close()
        print('RESEARCH PASS')


if __name__=='__main__':
    main()
