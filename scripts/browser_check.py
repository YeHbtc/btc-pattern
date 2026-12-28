"""Run on loopback against a built BTC UI with the full six-period local dataset."""
from playwright.sync_api import sync_playwright, expect
from datetime import datetime,timezone
import os,time,shutil
from pathlib import Path
OUTPUT=Path(os.getenv('BTC_SCREENSHOTS','runtime/checks'))
OUTPUT.mkdir(parents=True,exist_ok=True)
URL=os.getenv('BTC_BASE_URL','http://127.0.0.1:18742/').rstrip('/')+'/'
INTERVALS={'1M':'月 K','1w':'周 K','1d':'日 K','4h':'4H','1h':'1H','15m':'15m'}
MODES={'price':'价格走势','candle':'蜡烛形态','volume':'量价关系','elastic':'时间弹性','combined':'综合匹配','vector':'向量检索 · 实验'}
def dt(t): return datetime.fromtimestamp(t/1000, tz=timezone.utc).strftime('%Y-%m-%d %H:%M')
def log(*args): print(*args,flush=True)
def run(b,mobile=False):
    width=390 if mobile else 1500
    p=b.new_page(viewport={'width':width,'height':844 if mobile else 1050},device_scale_factor=1,is_mobile=mobile,has_touch=mobile,locale='zh-CN')
    errors=[];res=[];boards=[];digests={}
    p.on('pageerror',lambda e:errors.append(str(e)))
    def capture(r):
        if '/api/v2/matches' in r.url and r.status==200:res.append(r)
        if '/api/v2/scanner' in r.url and r.status==200:boards.append(r)
        if '/api/v2/' in r.url and r.status>=400:errors.append(str([r.url,r.status]))
    p.on('response',capture)
    p.set_default_timeout(20000)
    def snap(label):
        path=OUTPUT/(('mobile-' if mobile else 'desktop-')+label+'.png')
        p.screenshot(path=path,full_page=mobile)
        log('saved',path)
    def wait_result(n):
        deadline=time.time()+60
        while len(res)<=n and time.time()<deadline:
            if errors or p.locator('[role=alert]').count():raise AssertionError((errors,p.locator('[role=alert]').all_text_contents()))
            p.wait_for_timeout(100)
        assert len(res)>n,'timeout'
        result=res[-1].json()
        p.wait_for_selector('.graph .pc-line',timeout=10000)
        assert result['options']['market']=='spot'
        assert result['matches']
        return result
    def verify(result,itv,mode='price',index=0):
        m=result['matches'][index]
        label=INTERVALS[itv]
        q=result['query']
        length=len(q)
        a=result['asof']
        assert result['options']['interval']==itv and result['options']['mode']==mode and result['engine']==mode
        assert a==q[-1][0] and m['end']==m['bars'][-1][0] and m['future'][-1][0]<q[0][0]
        assert len(m['future'])==result['options']['horizon']
        assert length==result['options']['length']
        expect(p.locator('.hlevels .focus b')).to_have_text(label)
        expect(p.locator('.graph h2')).to_contain_text(f"{label} · {length} 根")
        expect(p.locator('.graph h2 .label')).to_have_text(MODES[mode])
        expect(p.locator('.graph .dates span').first).to_contain_text(dt(a))
        expect(p.locator('.dates .amber')).to_contain_text('历史 #'+str(index+1))
        expect(p.locator('.dates .amber')).to_contain_text(dt(m['end']))
        expect(p.locator('.matchtable .picked td').nth(1)).to_have_text(dt(m['end']))
        expect(p.locator('.matchtable .picked td').first).to_have_text(f"{index+1:02}")
        p.mouse.move(2,2)
        p.wait_for_timeout(250)
        expect(p.locator('.pc-readout')).to_contain_text(dt(a))
        expect(p.locator('.pc-readout')).to_contain_text('历史 '+dt(m['end']))
        expect(p.locator('.pc-readout')).to_contain_text(f"{q[-1][4]:,.2f}")
        high=max(m['future'],key=lambda b:b[2]);low=min(m['future'],key=lambda b:b[3])
        for i,target in enumerate((high,low)):
            title=p.locator('.pc-events button').nth(i).get_attribute('title')
            assert dt(target[0]) in title,(dt(target[0]),title)
        if len(result['matches'])<10:
            assert result['warnings'] and p.locator('.alertline').count()
            log('small sample',result['warnings'])
        assert p.locator('.part').count()>1 and p.locator('.note').count()>0
        assert p.locator('.pc-host').count()==1
        canv=p.locator('.pc-host canvas').evaluate_all('''nodes=>{
            const n=nodes.sort((a,b)=>b.width*b.height-a.width*a.height)[0];
            const data=n.getContext("2d").getImageData(0,0,n.width,n.height).data;
            let gold=0,col=0,h=0;
            for(let i=0;i<data.length;i+=4){
                let [r,g,b]=[data[i],data[i+1],data[i+2]];
                if(r>205&&r>g&&g>=120&&b<130)gold++;
                if(g>=140&&g>r&&b>=120||r>200&&b>90&&g<120)col++;
                h=Math.imul(31,h)+r+g+b|0;
            }
            return [n.width,n.height,gold,col,h];
        }''')
        assert canv[2]>10 and canv[3]>10,canv
        # Separate ranking modes can legitimately select the same path. Reused
        # pixels must always correspond to exactly the same underlying series.
        pixels=(canv[0],canv[1],canv[4])
        series=(itv,q,m['bars'],m['future'])
        if pixels in digests:
            assert digests[pixels]==series,('unchanged chart for different bars',itv,mode,index)
            log('same path verified',width,itv,mode,index+1,dt(m['end']))
        digests[pixels]=series
        assert not errors,errors
        log('OK',width,itv,length,mode,index+1,dt(a),dt(m['end']),m['score'],len(result['matches']),canv)
    try:
        p.goto(URL,wait_until='domcontentloaded')
        expect(p.locator('.scanner .dividerTitle small')).to_contain_text('已完成',timeout=120000)
        start=wait_result(0)
        board=boards[-1].json()['rows']
        assert {r['interval'] for r in board}==set(INTERVALS)
        assert all(r['market']=='spot' for r in board)
        top=next(r for r in board if not r['rare'])
        assert start['options']['interval']==top['interval'] and start['options']['length']==top['length']
        assert p.locator('.hlevels .celltitle b').all_text_contents()==list(INTERVALS.values())
        p.wait_for_timeout(500)
        snap('overview')
        assert p.evaluate('document.documentElement.scrollWidth')<=width+1
        for i,(itv,label) in enumerate(INTERVALS.items()):
            n=len(res)
            p.locator('.hlevels button').nth(i).click()
            result=wait_result(n)
            rep=next(r for r in boards[-1].json()['rows'] if r['interval']==itv)
            assert result['asof']==rep['query_end']
            assert result['matches'][0]['end']==rep['end'],(itv,result['matches'][0]['end'],rep['end'])
            verify(result,itv)
            if i==0:snap('month')
            if i==5:snap('15m')
            if len(result['matches'])>1:
                p.locator('.matchtable tbody tr').nth(1).click()
                p.wait_for_timeout(500 if mobile else 120)
                verify(result,itv,index=1)
        p.locator('.rankTabs button').last.click()
        n=len(res)
        p.locator('.scanrow').filter(has_text='月 K').first.click()
        result=wait_result(n)
        assert len(result['matches'])<10
        verify(result,'1M')
        snap('small')
        n=len(res)
        p.locator('.hlevels button').last.click()
        wait_result(n)
        p.locator('nav button').nth(1).click()
        for mode in ['candle','volume','elastic','combined','vector']:
            n=len(res)
            p.locator('form select').first.select_option(mode)
            p.locator('form .primary').click()
            result=wait_result(n)
            verify(result,'15m',mode)
            if mode=='elastic':snap(mode)
        p.locator('nav button').nth(3).click()
        expect(p.locator('main table tbody tr')).to_have_count(7)
        assert p.locator('main table tbody tr td:first-child').all_text_contents()==list(INTERVALS.values())+['1m 底库']
        snap('coverage')
        assert not errors,errors
        log(width,'PASS')
    except:
        log('failure',errors,p.locator('[role=alert]').all_text_contents(),p.locator('.graph .dates').all_text_contents())
        snap('failure')
        raise
    finally:p.close()
with sync_playwright() as pw:
    browser=pw.chromium.launch(executable_path=shutil.which('chromium'))
    for mobile in (False,True):run(browser,mobile)
    browser.close()
