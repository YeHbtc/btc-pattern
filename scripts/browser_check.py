"""Headless loopback UI matrix. BTC_CASES accepts comma-separated, case-sensitive
globs, e.g. desktop:1M:price,mobile:15m:*. CHROME_PATH overrides the browser.
Set BTC_POSTS_PER_MINUTE=0 only when the local fixture disables rate limiting.
BTC_REGRESSION=1 runs the state, refresh and replay checks instead of the matrix.
"""
from playwright.sync_api import sync_playwright, expect
from datetime import datetime,timezone,timedelta
from fnmatch import fnmatchcase
from urllib.parse import urlsplit
import os,time,shutil
from pathlib import Path
OUTPUT=Path(os.getenv('BTC_SCREENSHOTS','runtime/checks'))
URL=os.getenv('BTC_BASE_URL','http://127.0.0.1:18742/').rstrip('/')+'/'
INTERVALS={'1M':'月 K','1w':'周 K','1d':'日 K','4h':'4H','1h':'1H','15m':'15m'}
LENGTHS={'1M':12,'1w':24,'1d':90,'4h':180,'1h':336,'15m':288}
MODES={'price':'价格走势','candle':'蜡烛形态','volume':'量价关系','elastic':'时间弹性','combined':'综合匹配','vector':'向量检索 · 实验'}
BEIJING=timezone(timedelta(hours=8))
def dt(t): return datetime.fromtimestamp(t/1000, tz=BEIJING).strftime('%Y-%m-%d %H:%M')
def log(*args): print(*args,flush=True)

def run(b,size,cases,posts):
    mobile=size=='mobile'
    width=390 if mobile else 1500
    p=b.new_page(viewport={'width':width,'height':844 if mobile else 1050},device_scale_factor=1,
                 is_mobile=mobile,has_touch=mobile,locale='zh-CN',timezone_id='America/Los_Angeles' if mobile else 'UTC')
    errors=[];res=[];boards=[];digests={}
    limit=int(os.getenv('BTC_POSTS_PER_MINUTE','29'))
    def pace():
        if limit>0 and len(posts)>=limit:
            delay=61-(time.monotonic()-posts[-limit])
            if delay>0:
                log('rate limit pause',round(delay,1))
                p.wait_for_timeout(delay*1000)
    p.on('pageerror',lambda e:errors.append(str(e)))
    def capture(r):
        if r.request.method=='POST':posts.append(time.monotonic())
        if '/api/v2/matches' in r.url and r.status==200:res.append(r)
        if '/api/v2/scanner' in r.url and r.status==200:boards.append(r)
        if '/api/v2/' in r.url and r.status>=400:errors.append(str([r.url,r.status]))
    p.on('response',capture)
    p.set_default_timeout(20000)
    def snap(label,graph=False):
        path=OUTPUT/f'{size}-{label}.png'
        if graph:p.locator('.graph').screenshot(path=path,animations='disabled')
        else:p.screenshot(path=path,full_page=mobile)
        log('saved',path)
    def wait_result(n):
        deadline=time.monotonic()+120
        while len(res)<=n and time.monotonic()<deadline:
            if errors or p.locator('[role=alert]').count():raise AssertionError((errors,p.locator('[role=alert]').all_text_contents()))
            p.wait_for_timeout(100)
        assert len(res)>n,'timeout'
        result=res[-1].json()
        assert result['options']['market']=='spot'
        assert result['matches']
        expect(p.locator('.graph .pc-line').first).to_be_visible(timeout=10000)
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
        assert length==result['options']['length']==LENGTHS[itv]
        assert result['options']['horizon']==max(3,min(72,round(length*3/7)))
        assert all(v['end']==v['bars'][-1][0]<v['future'][0][0]<=v['future'][-1][0]<q[0][0] for v in result['matches'])
        expect(p.locator('.hlevels .focus b')).to_have_text(label)
        expect(p.locator('.graph h2')).to_contain_text(f"{label} · {length} 根")
        expect(p.locator('.graph h2 .label')).to_have_text(MODES[mode])
        expect(p.locator('.pc-tools button[title*="历史蜡烛"]')).to_have_attribute('aria-pressed','true')
        expect(p.locator('.graph .dates span').filter(has_text='查询').first).to_contain_text(dt(a))
        expect(p.locator('.dates .amber')).to_contain_text('历史 #'+str(index+1))
        expect(p.locator('.dates .amber')).to_contain_text(dt(m['end']))
        expect(p.locator('.matchtable .picked td').nth(1)).to_have_text(dt(m['end']))
        expect(p.locator('.matchtable .picked td').first).to_have_text(f"{index+1:02}")
        p.mouse.move(2,2)
        expect(p.locator('form .primary')).to_be_enabled()
        expect(p.locator('.pc-readout')).to_contain_text('北京时间')
        expect(p.locator('.pc-readout')).to_contain_text(dt(a))
        expect(p.locator('.pc-readout')).to_contain_text('历史 '+dt(m['end']))
        expect(p.locator('.pc-readout')).to_contain_text(f"{q[-1][4]:,.2f}")
        high=max(m['future'],key=lambda b:b[2]);low=min(m['future'],key=lambda b:b[3])
        for i,target in enumerate((high,low)):
            title=p.locator('.pc-events button').nth(i).get_attribute('title')
            assert dt(target[0]) in title and '北京时间' in title,(dt(target[0]),title)
        if len(result['matches'])<10:
            assert result['warnings'] and p.locator('.alertline').count()
            log('small sample',result['warnings'])
        assert p.locator('.part').count()>1 and p.locator('.note').count()>0
        assert p.locator('.pc-host').count()==1
        p.evaluate('() => new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve(true))))')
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
        assert p.evaluate('document.documentElement.scrollWidth')<=width+1
        log('verified',case,'N',length,'candidate',index+1,'query',dt(a),'history',dt(m['end']),
            'score',m['score'],'samples',len(result['matches']),'canvas',canv)
    case=size+':overview'
    try:
        pace()
        p.goto(URL,wait_until='domcontentloaded')
        expect(p.locator('.scanner .dividerTitle small')).to_contain_text('已完成 · 6',timeout=180000)
        start=wait_result(0)
        board=boards[-1].json()['rows']
        assert len(board)==6 and {r['interval']:r['length'] for r in board}==LENGTHS
        assert all(r['market']=='spot' for r in board)
        assert start['options']['interval']=='1h' and len(start['query'])==336
        assert p.locator('.hlevels .celltitle b').all_text_contents()==list(INTERVALS.values())
        snap('overview')
        assert p.evaluate('document.documentElement.scrollWidth')<=width+1
        for i,itv in enumerate(INTERVALS):
            modes=[mode for mode in MODES if (itv,mode) in cases]
            if not modes:continue
            case=f'{size}:{itv}:price'
            pace()
            n=len(res)
            p.locator('.hlevels button').nth(i).click()
            expect(p.locator('form select').first).to_have_value('price')
            expect(p.locator('form .primary')).to_be_enabled(timeout=120000)
            result=start if itv=='1h' and len(res)==n else wait_result(n)
            rep=next(r for r in board if r['interval']==itv)
            assert result['asof']==rep['query_end']
            assert result['matches'][0]['end']==rep['end'],(itv,result['matches'][0]['end'],rep['end'])
            for mode in modes:
                case=f'{size}:{itv}:{mode}'
                if mode!='price':
                    pace()
                    n=len(res)
                    p.locator('form select').first.select_option(mode)
                    p.locator('form .primary').click()
                    result=wait_result(n)
                verify(result,itv,mode)
                snap(f'{itv}-{mode}',graph=True)
                if mode=='price' and len(result['matches'])>1:
                    p.locator('.matchtable tbody tr').nth(1).click()
                    verify(result,itv,mode,1)
                log('CELL PASS',case)
        case=size+':coverage'
        p.locator('nav button').nth(3).click()
        expect(p.locator('main table tbody tr')).to_have_count(7)
        assert p.locator('main table tbody tr td:first-child').all_text_contents()==list(INTERVALS.values())+['1m 底库']
        snap('coverage')
        assert not errors,errors
        log(width,'PASS')
    except:
        log('failure',case,errors,p.locator('[role=alert]').all_text_contents(),p.locator('.graph .dates').all_text_contents())
        snap('failure')
        raise
    finally:p.close()

def regression(b):
    p=b.new_page(viewport={'width':1500,'height':1050},locale='zh-CN',timezone_id='America/Los_Angeles')
    p.set_default_timeout(20000)
    errors=[]; posts=[]
    p.on('pageerror',lambda e:errors.append(str(e)))
    def capture(r):
        if r.method=='POST' and r.url.endswith('/api/v2/matches'):posts.append(r.post_data_json)
    p.on('request',capture)
    # Use two real snapshots from the local fixture. Stage the earlier 15m
    # snapshot as "latest", then release the last closed bar during a poll.
    status=p.request.get(URL+'api/v2/data-status',fail_on_status_code=True).json()
    row=next(r for r in status['rows'] if r['interval']=='15m')
    latest=row['last_time']
    row['last_time']-=900000
    endpoint=URL+'api/v2/matches'
    response=p.request.post(endpoint,data={'interval':'15m','end':row['last_time']},fail_on_status_code=True)
    deadline=time.monotonic()+120
    while response.status==202:
        assert time.monotonic()<deadline,'15m fixture timeout'
        p.wait_for_timeout(200)
        response=p.request.get(endpoint+'/'+response.json()['id'],fail_on_status_code=True)
    staged=response.json()
    assert staged['asof']==row['last_time'] and len(staged['matches'])>1
    staged['options'].pop('end')
    p.route('**/api/v2/data-status',lambda route:route.fulfill(json=status))
    def stage(route):
        if row['last_time']<latest and route.request.post_data_json['interval']=='15m':
            route.fulfill(json=staged)
        else:route.continue_()
    p.route('**/api/v2/matches',stage)
    # Drive the app's real poll callback deterministically and inject a fresh
    # trade even when the offline fixture has no SSE producer.
    p.add_init_script("""{
        const original=window.setInterval.bind(window);
        window.setInterval=(fn,ms,...args)=>{
          if(ms===20000){window.testPoll=fn;return 0}
          return original(fn,ms,...args)
        };
        window.EventSource=class {
          constructor(){window.testTrade=()=>this.onmessage({data:JSON.stringify({
            quote:{time:Date.now(),price:9876543.21}
          })})}
          close(){}
        }
    }""")
    submit=p.locator('form .primary')
    mode=p.locator('form select').first
    count=p.locator('form .fields select').first
    start=p.locator('form input[type=date]').first
    candles=p.locator('.pc-tools button[title*="历史蜡烛"]')
    split=p.get_by_role('button',name='双图',exact=True)
    picked=p.locator('.matchtable .picked td').first
    def switch(iv):p.locator('.hlevels button').nth(list(INTERVALS).index(iv)).click()
    def match(action,iv,engine='price'):
        with p.expect_response(lambda r:'/api/v2/matches' in r.url and r.status==200,timeout=120000) as event:
            action()
        result=event.value.json()
        assert result['options']['interval']==iv and result['engine']==engine
        assert len(result['query'])==LENGTHS[iv] and result['matches']
        expect(p.locator('.graph h2 .label')).to_have_text(MODES[engine])
        expect(p.locator('.graph .dates span').filter(has_text='查询').first).to_contain_text(dt(result['asof']))
        expect(submit).to_be_enabled(timeout=120000)
        expect(picked).to_have_text('01')
        return result
    def chart(overlay,dual):
        expect(candles).to_have_attribute('aria-pressed',str(overlay).lower())
        expect(split).to_have_attribute('aria-pressed',str(dual).lower())
        expect(p.locator('.pc.dual')).to_have_count(int(dual))
        expect(p.locator('.pc-host canvas:visible').first).to_be_visible()
    def second():
        p.locator('.matchtable tbody tr').nth(1).click()
        expect(picked).to_have_text('02')
        expect(p.locator('.graph .dates')).to_contain_text('已暂停跟随')
    def poll():p.evaluate('() => window.testPoll()')
    phase='interval state'
    try:
        p.goto(URL,wait_until='domcontentloaded')
        expect(p.locator('.graph .pc-line').first).to_be_visible(timeout=120000)
        switch('1h')
        expect(submit).to_be_enabled(timeout=120000)
        mode.select_option('candle')
        p.get_by_role('button',name='筛选',exact=True).click()
        count.select_option('5');start.fill('2018-01-01')
        saved=match(submit.click,'1h','candle')
        assert posts[-1]['filters']['from']==int(datetime(2018,1,1,tzinfo=BEIJING).timestamp()*1000)
        assert posts[-1]['count']==5 and 2<=len(saved['matches'])<=5
        second();chart(True,False)
        candles.click();split.click();chart(False,True)
        for iv in INTERVALS:
            if iv=='1h':continue
            match(lambda:switch(iv),iv)
            expect(mode).to_have_value('price')
            expect(start).to_have_count(0)
            chart(True,False)
        phase='poll and paused candidate'
        second()
        n=len(posts)
        row['last_time']=latest
        poll()
        expect(p.locator('.health b')).to_contain_text(dt(latest))
        expect(p.locator('.dates .amber')).to_contain_text(dt(staged['matches'][1]['end']))
        expect(picked).to_have_text('02')
        expect(submit).to_be_enabled()
        assert len(posts)==n,'poll replaced a paused candidate'
        p.locator('.matchtable tbody tr').first.click()
        mode.select_option('volume')  # Leave this draft unsubmitted.
        current=match(poll,'15m')
        assert current['asof']==latest and len(posts)==n+1 and posts[-1]['mode']=='price'
        expect(mode).to_have_value('volume')
        log('POLL PASS (staged close)',dt(staged['asof']),'->',dt(latest),'paused #2 preserved')
        phase='restore interval'
        n=len(posts)
        switch('1h')
        expect(picked).to_have_text('02')
        expect(p.locator('.dates .amber')).to_contain_text(dt(saved['matches'][1]['end']))
        expect(mode).to_have_value('candle')
        expect(count).to_have_value('5');expect(start).to_have_value('2018-01-01')
        chart(False,True)
        assert len(posts)==n,'cached workspace unexpectedly reloaded'
        split.click();candles.click();chart(True,False)
        p.evaluate('() => window.testTrade()')
        expect(p.locator('.quote')).to_contain_text('最新成交')
        log('WORKSPACE PASS six intervals, filters, #2, overlay and split')
        phase='replay'
        replay=match(lambda:p.locator('nav button').nth(2).click(),'1h')
        asof=replay['asof']
        assert replay['options']['end']==asof==saved['asof']-72*3600000
        assert all(m['future'][-1][0]<replay['query'][0][0] for m in replay['matches'])
        expect(p.locator('form input[type=datetime-local]')).to_have_value(dt(asof).replace(' ','T'))
        chart(True,False)
        def revealed(i):
            p.mouse.move(2,2)
            expect(p.locator('.transport span')).to_have_text(f'{i} / 72 根')
            expect(p.locator('.pc-readout')).to_contain_text(dt(asof+i*3600000)+' 北京时间')
            if i:expect(p.locator('.pc-caption')).to_contain_text(f'已揭晓 {i} 根')
            p.evaluate('() => window.testTrade()')
            expect(p.locator('.quote')).to_contain_text('查询收盘')
            expect(p.locator('.quote strong')).to_have_text(f"{replay['query'][-1][4]:,.2f}")
        step=p.get_by_role('button',name='下一根',exact=True)
        revealed(0);step.click();revealed(1)
        p.get_by_role('button',name='收藏',exact=True).click()
        expect(p.locator('.shelf b')).to_have_text('1')
        step.click();revealed(2)
        p.locator('.shelf').click();p.locator('.openmark').click()
        expect(p.locator('.graph .dates')).to_contain_text('收藏快照')
        revealed(1);step.click();revealed(2)
        p.locator('.graph').screenshot(path=OUTPUT/'regression-replay.png',animations='disabled')
        assert not errors,errors
        log('REGRESSION PASS Beijing replay',dt(asof),'0 -> 1 -> 2 -> saved 1 -> 2; injected trade hidden')
    except:
        log('REGRESSION FAIL',phase,errors,p.locator('[role=alert]').all_text_contents(),p.locator('.graph .dates').all_text_contents())
        p.screenshot(path=OUTPUT/'regression-failure.png',full_page=True)
        raise
    finally:p.close()

def main():
    url=urlsplit(URL)
    if url.scheme not in ('http','https') or url.hostname not in ('localhost','127.0.0.1','::1'):
        raise SystemExit('BTC_BASE_URL must be a loopback URL')
    patterns=os.getenv('BTC_CASES','*').split(',')
    cells=[(size,iv,mode) for size in ('desktop','mobile') for iv in INTERVALS for mode in MODES]
    chosen=[cell for cell in cells if any(fnmatchcase(':'.join(cell),s.strip()) for s in patterns)]
    checks=os.getenv('BTC_REGRESSION')=='1'
    if not checks and not chosen:raise SystemExit('No cells match BTC_CASES')
    OUTPUT.mkdir(parents=True,exist_ok=True)
    posts=[]
    with sync_playwright() as pw:
        path=os.getenv('CHROME_PATH') or shutil.which('chromium')
        browser=pw.chromium.launch(executable_path=path,headless=True)
        try:
            if checks:return regression(browser)
            for size in ('desktop','mobile'):
                cases={(iv,mode) for target,iv,mode in chosen if target==size}
                if cases:run(browser,size,cases,posts)
        finally:browser.close()
    log('MATRIX PASS',len(chosen))

if __name__=='__main__':main()
