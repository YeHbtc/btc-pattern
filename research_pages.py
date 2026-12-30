"""Public text views of the last completed price scan. No searches on GET."""
from html import escape
import json
import re
from pathlib import Path
from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, Response, PlainTextResponse

from engine import beijing_time
from scanner import WINDOWS, horizon

NAMES = {'1M':'月 K','1w':'周 K','1d':'日 K','4h':'4H','1h':'1H','15m':'15m'}
WARNING = '相似分不代表上涨概率。历史后续仅供研究，不代表未来走势。'
PATHS = ['/', '/method', *('/history/'+iv for iv in WINDOWS)]
INTRO = '刻舟求剑用币安 BTCUSDT 现货已收盘 K 线寻找形态相似的历史片段，对照它们随后实际发生的涨跌。'
STYLE = """
.research{max-width:1040px;margin:auto;padding:28px 5% 48px;color:#e4eef5;
font:15px/1.8 system-ui,sans-serif;font-variant-numeric:tabular-nums}
.research a{color:#61dfc1;text-decoration:none}.research a:hover{text-decoration:underline}
.research nav{display:flex;gap:12px 20px;flex-wrap:wrap;margin:10px 0 24px}
.research h1{font-size:clamp(22px,4vw,32px);line-height:1.3;margin:24px 0 12px}
.research h2{font-size:18px;margin:0 0 8px}.research p{color:#b7c8d8;font-size:15px;margin:8px 0}
.research small{color:#9cb0c4;font-size:13px}.research b{color:#f8b85a}
.research section{border:1px solid #273747;border-radius:12px;padding:18px;background:#101922;margin:12px 0}
.research .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,330px),1fr));gap:12px}
.research .grid section{margin:0}.research strong{font-weight:600;color:#f3f7fa}
.research .stats{border-left:2px solid #61dfc1;padding-left:14px}
"""


def origin(request):
    # Use only the HTTP host, never arbitrary forwarded values in JSON or XML.
    host = request.headers.get('host','')
    if not re.fullmatch(r'(?:[A-Za-z0-9.-]+|\[[0-9a-fA-F:]+\])(?::[0-9]{1,5})?',host):
        raise HTTPException(400,'无效域名')
    return request.scope['scheme']+'://'+host


def date(ms):
    return beijing_time(ms).strftime('%Y-%m-%d %H:%M') if ms is not None else '暂无'


def signed(n):
    return f'{n:+.2f}%' if n is not None else '暂无'


def frequency(n):
    return f'{n:.2f}%' if n is not None else '暂无'


def links():
    items = ''.join(f'<a href="/history/{iv}">{NAMES[iv]}</a>' for iv in WINDOWS)
    return f'<nav><a href="/">刻舟求剑</a><a href="/method">算法与验证</a>{items}</nav>'


def document(req, path, title, description, body, shell=None):
    address = origin(req)+path
    meta = {'@context':'https://schema.org','@type':'WebPage','name':title,'url':address,
            'inLanguage':'zh-CN','description':description}
    head = (f'<title>{escape(title)}</title><meta name="description" content="{escape(description)}">'
            f'<link rel="canonical" href="{escape(address)}">'
            f'<script type="application/ld+json">{json.dumps(meta,ensure_ascii=False)}</script>'
            f'<style>{STYLE}</style>')
    main = (f'<main class="research">{links()}<h1>{escape(title)}</h1><p>{INTRO}</p>'
            f'<p><b>{WARNING}</b></p>{body}<p>数据来自币安现货公开归档及行情接口，时间均为北京时间。</p></main>')
    if shell:
        # Vue replaces the fallback on mount. Preserve Vite's hashed assets.
        src = re.sub(r'<title>.*?</title>',lambda _:head,shell,count=1,flags=re.S)
        return HTMLResponse(src.replace('<div id="app"></div>',f'<div id="app">{main}</div>',1))
    return HTMLResponse('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
                        '<meta name="viewport" content="width=device-width,initial-scale=1">'+head+
                        '</head><body style="background:#090f15;margin:0">'+main+'</body></html>')


def references(refs):
    out = '<section><h2>同一观察期的历史对照</h2>'
    for k, title in [('history','全部合格窗口'),('regime','同趋势与相近波动')]:
        r = refs.get(k)
        if not r or not r['count']:
            out += f'<p>{title} · 暂无完整样本</p>'
            continue
        out += (f'<p>{title} · {r["count"]:,} 个窗口，上涨占 {frequency(r["up_rate"])}，'
                f'中位涨跌 {signed(r["median"])}，平均 {signed(r["mean"])}。</p>')
    draw = refs.get('random')
    if draw:
        out += (f'<p>随机抽取 {draw["draws"]:,} 组，每组 {draw["size"]} 段。上涨段数达到本组或更高的占 '
                f'{frequency(draw["up_tail"])}，中位涨跌达到本组或更高的占 {frequency(draw["median_tail"])}。</p>')
    else:
        out += '<p>暂缺同规模随机对照。</p>'
    return out+'<small>历史基准窗口可重叠。随机组内的片段不重叠。以上比率描述历史，不能作为预测概率。</small></section>'


def summary(iv, status, r, detail):
    n = WINDOWS[iv][0]
    h = horizon(n)
    name = NAMES[iv]
    out = (f'<section><h2><a href="/history/{iv}">{name} · 回看 {n} 根</a></h2>'
           f'<small>价格走势 · 观察随后 {h} 根 · 最新闭线开盘 {date(status.get("last_time"))}</small>')
    if status.get('stale'):
        out += '<p><b>采集滞后，仅列出上次可用数据。</b></p>'
    if r and r.get('query_end') == status.get('last_time') and 'references' in r:
        size = r['count']
        label = '样本极少' if size<5 else '样本有限' if size<10 else '已达到展示上限'
        flat = size-r['up']-r['down']
        out += (f'<p>{size} 个不重叠样本 · {label}。{r["up"]} 涨、{r["down"]} 跌、{flat} 平。</p>'
                f'<p class="stats">上涨占 <strong>{frequency(r["up_rate"])}</strong>，中位涨跌 '
                f'<strong>{signed(r["median"])}</strong>，平均 {signed(r["mean"])}。'
                f'期末最好 {signed(r["best"])}，最差 {signed(r["worst"])}。</p>'
                f'<small>扫描于 {date(r["saved"])} 北京时间</small>')
    else:
        r = None
        out += '<p>当前闭线的扫描结果等待更新或样本不足，暂不报告比例。</p>'
    out += (f'<p>已收录 {status.get("count",0):,} 根闭线，内部缺口 {status.get("gaps",0):,} 根。</p>'
            f'<a href="/?interval={iv}">打开 {name} 交互图表 →</a></section>')
    if detail:
        if r:
            out += references(r['references'])
        out += ('<section><h2>样本范围</h2>'
                f'<p>第一根记录开盘于 {date(status.get("first_time"))}。日、周、月线按币安原始边界划分，'
                '首个周期仅含上市后的成交。缺口不补造，跨缺口窗口不参与匹配。</p>'
                f'<a href="/api/v2/export/{iv}">下载此周期 CSV</a>　<a href="/method">了解计算方法</a></section>')
    return out


def overview(req, iv=None):
    jobs = req.app.state.jobs
    status = {r['interval']:r for r in jobs.status() if r['market']=='spot'}
    rows = {r['interval']:r for r in jobs.board.results('spot')['rows']}
    if iv:
        return summary(iv,status.get(iv,{}),rows.get(iv),True)
    return '<div class="grid">'+''.join(summary(k,status.get(k,{}),rows.get(k),False) for k in WINDOWS)+'</div>'


METHOD = """
<section><h2>一段相似行情如何入选</h2>
<p>仅用已收盘的现货 K 线。默认价格模式按对数价格相关性 42%、标准化路径接近程度 20%、逐根对数收益相关性 18%、起终点在区间中的位置 10% 和波动幅度相近程度 10% 合成相似分。蜡烛、量价、时间弹性等模式另行计算。</p>
<p>从高分到低分取最多 10 段。每个匹配段及随后的完整观察期都必须早于查询起点，不能跨缺口，入选片段连同后续彼此不重叠。时间分开也可能处于同一轮行情。多周期历史重合只记录各周期首名的共同历史时段。</p>
<p>图表默认显示最近 120 根的位置。匹配根数由周期决定。期末涨跌按观察期末收盘价相对匹配末根收盘价计算。持平计入总数，不计入上涨。实时预览采用历史同进度的分钟快照，不混入闭线验证。</p></section>
<section><h2>三个对照怎么读</h2>
<p>全部历史取同一周期、同一固定回看和观察长度的连续历史窗口，窗口之间可以重叠。同环境要求趋势一致且波动率为查询的 2/3 至 1.5 倍。两者均在查询开始前结束，不按相似度挑选，也不套用用户的形态筛选。</p>
<p>随机对照在合格历史中抽取与入选数量相同的片段，组内连同后续互不重叠，固定种子重复 10,000 组。报告上涨段数与中位涨跌各自达到或超过本次结果的占比。不同组可能重复使用历史，比例不能解释为策略胜率或显著性检验。</p></section>
<section><h2>如何检验相似度有没有帮助</h2>
<p>滚动验证留出末尾 20% 的时间段，在每个时点只用当时可见的历史。比较前 1、5、10 名时，使用三组都有足够样本的相同时点。分数分组描述首名在不同分数段的表现。上涨、下跌、震荡按查询段的涨跌相对波动幅度划分。</p>
<p>Brier 分数为样本上涨比例与实际是否上涨的平方误差均值，越低越好。基准分减去匹配分为正，表示该组历史误差较小。分块重采样的 95% 区间若包含零，尚不能判定有稳定改善。样本过少时不报告区间。</p>
<p>不同周期的观察时长不同，不能把同一市场的多次重合作为多份独立证据。反复筛选参数也会高估效果。</p></section>"""


def install(app, dist: Path):
    # A source checkout can exercise the text routes before Vite is built.
    index = dist/'index.html'
    if not index.exists():
        index = dist.parent/'index.html'
    shell = index.read_text(encoding='utf-8') if index.is_file() else None

    @app.api_route('/',methods=['GET','HEAD'])
    def home(request:Request):
        return document(request,'/','刻舟求剑 · BTC 历史走势',INTRO+WARNING,overview(request),shell)

    @app.get('/method')
    def method(request:Request):
        return document(request,'/method','刻舟求剑 · 算法与验证','BTCUSDT 历史形态匹配、去重、随机对照及时间留出验证。',METHOD)

    @app.get('/history/{iv}')
    def period(request:Request,iv:str):
        if iv not in WINDOWS:
            raise HTTPException(404,'未知周期')
        title = 'BTCUSDT '+NAMES[iv]+' 历史分析 · 刻舟求剑'
        return document(request,'/history/'+iv,title,title+'，含不重叠样本及历史基准。',overview(request,iv))

    @app.get('/sitemap.xml')
    def sitemap(request:Request):
        site = origin(request)
        items = ''.join(f'<url><loc>{site}{path}</loc></url>' for path in PATHS)
        return Response('<?xml version="1.0" encoding="UTF-8"?>'
                        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'+items+'</urlset>',
                        media_type='application/xml')

    @app.get('/robots.txt')
    def robots(request:Request):
        return PlainTextResponse('User-agent: *\nAllow: /\nSitemap: '+origin(request)+'/sitemap.xml\n')
