"""Bounded, literal evidence recovery. No direct requests to untrusted hosts."""
import re, os, asyncio, logging, ipaddress
from urllib.parse import urlsplit
import httpx
log=logging.getLogger('tbm.deep')
BY_PHONE=re.compile(r'(?<![\d+])(?:\+375[ \t-]*|8[ \t-]*0[ \t-]*)(?:\([0-9]{2}\)|[0-9]{2})[ \t.-]*[0-9]{3}[ \t.-]*[0-9]{2}[ \t.-]*[0-9]{2}(?![\d])')
PRICE=re.compile(r'(?<![\d.,-])(?:от[ \t]+|до[ \t]+)?\d+(?:[ \t\u00a0\u202f]\d{3})*(?:[.,]\d+)?[ \t]*(?:BYN|руб(?:лей|ля|ль)?\.?|р\.?|USD|EUR|RUB|₽|белорусских рублей)(?![A-Za-zА-Яа-яЁё])[ \t]*(?:/\s*(?:км|час|ч|шт\.?|лист|упаковка|кв\.\s*м|м²|м2|кг|т)(?!\w))?',re.I)
CAP=re.compile(r'грузоподъ[её]мност\w*\s*[:—–-]?\s*(?:до|от|не менее)?\s*\d+(?:[.,]\d+)?\s*(?:тонн\w*|т\b)',re.I)
SPEC=re.compile(r'\b(?:гофрокартон\w*|гофроящик\w*|гофротар\w*|упаковк\w*|картон(?:а|ом|е|у|ный|ная|ные|ных|ной|ную|ными|ном|ного|ному)?)\b[^\n.!?;]{0,170}',re.I)
COND=re.compile(r'кузов[^\n.;]{0,100}|(?:оплата|доставка|минимальный заказ|работаем|режим работы|в наличии|под заказ|самовывоз|гидроборт|флексопечать)[^\n.;]{0,90}',re.I)

def by_phone(value):
    m=BY_PHONE.fullmatch(value.strip())
    if not m:return False
    digits=re.sub(r'\D','',value)
    return (digits.startswith('375') and len(digits)==12) or (digits.startswith('80') and len(digits)==11)

RELATED=re.compile(r'(?im)(?:^|\n)\s*(?:#{1,6}\s*)?(?:похожие компании|другие компании|рекомендуемые компании|другие поставщики|похожие товары|другие объявления|также рекомендуем|similar companies|related products)\b')

def main_section(content):
    m=RELATED.search(content)
    return content[:m.start()].rstrip() if m else content


def facts(content,generic=False,belarus=False):
    content=main_section(content)
    def one(pattern):
        matches=list(dict.fromkeys(m[0].strip() for m in pattern.finditer(content) if m[0].strip()))
        return matches[0] if len(matches)==1 else ''
    specs=one(SPEC) if generic else one(CAP)
    if not generic and not specs:
        # Preserve offer wording without turning it into confirmed payload.
        m=re.search(r'(?:перевозк[а-яё]*\s+(?:грузов\s+)?|грузоперевозк[а-яё]*\s+)(?:до|от)\s*\d+(?:[.,]\d+)?\s*тонн\w*',content,re.I)
        if not m:m=re.search(r'(?:грузовик|автомобил[ья]|фура|грузоперевозк[а-яё]*|перевозк[а-яё]*\s+грузов)\s+(?:до\s+|от\s+)?\d+(?:[.,]\d+)?\s*(?:тонн(?:а|ы)?\b|т\b)',content,re.I)
        if m:specs=m[0]
    # Product descriptions may repeat with minor differences; use only first explicit descriptive line.
    if generic and not specs:
        matches=list(SPEC.finditer(content)); m=max(matches,key=lambda m:(bool(re.search(r'\b[ТTПP]\s*-?\s*\d{2}\b|\d+\s*[xх×]\s*\d+',m[0],re.I)),len(m[0])),default=None);specs=m[0].strip() if m else ''
    if generic and not specs:
        m=re.search(r'(?:характеристики|размеры?|мощность|площадь|объ[её]м|материал|модель)\s*[:—–]\s*[^\n.!?;]{2,120}',content,re.I)
        if m:specs=m[0]
    def eligible_price(m):
        prefix=content[max(0,m.start()-65):m.start()]
        return not re.search(r'(?:минимальн\w*\s+(?:сумм\w*\s+)?заказ\w*|сумма\s+заказа|мин\.\s*заказ)\s*[:—–-]?\s*(?:от\s+)?$',prefix,re.I)
    price_matches=[m for m in PRICE.finditer(content) if eligible_price(m)]
    variants={re.sub(r'\s+','',m[0].casefold()):m[0].strip() for m in price_matches}
    prices=next(iter(variants.values())) if len(variants)==1 else ''
    if not generic:
        km={re.sub(r'\s+','',m[0].casefold()):m[0].strip() for m in price_matches if re.search(r'/\s*км\b',m[0],re.I)}
        if len(km)==1:prices=next(iter(km.values()))
    if not prices:
        # A repeated identical price is harmless; differing prices remain ambiguous.
        variants={re.sub(r'\s+','',m[0].casefold()):m[0].strip() for m in price_matches}
        if len(variants)==1:prices=next(iter(variants.values()))
    phones=list(dict.fromkeys(m[0] for m in BY_PHONE.finditer(content) if by_phone(m[0])))
    phone=phones[0] if phones else ''
    conditions=COND.search(content)
    return [specs,prices,phone,conditions[0].strip() if conditions else '']

# A narrowly defined directory format: named legal entity followed by its Belarus address.
# Only extract inside its own entry; never attach a neighbouring company's phone/price.
CATALOG_ENTRY=re.compile(r'(?m)(?:^|\n|\[\.\.\.\]\s*)(?P<name>[А-ЯЁA-Z][^\n]{1,90}?[ \t]+(?:ООО|ОАО|ЗАО|ЧУП|УП|ИП|ОДО|ПУП|РУП|КУП))[ \t]+Республика Беларусь(?=[, \t])')

def catalog_blocks(content):
    content=main_section(content)
    matches=list(CATALOG_ENTRY.finditer(content)); out=[]
    for i,m in enumerate(matches):
        end=matches[i+1].start() if i+1<len(matches) else len(content)
        # If a search excerpt is truncated, do not cross the marker.
        block=content[m.start('name'):end].split('[...]',1)[0].strip()
        if block:out.append((m['name'],m.start('name'),m.end('name'),block))
    return out

def useful_excerpt(page,generic=False,limit=1800):
    # Choose one contiguous literal excerpt; do not splice unrelated offers.
    page=main_section(page)
    if len(page)<=limit:return page
    patterns=(SPEC,PRICE,BY_PHONE,COND) if generic else (CAP,PRICE,BY_PHONE,COND)
    offsets=list(range(0,max(1,len(page)-limit+1),max(200,limit//3)))+[max(0,len(page)-limit)]
    candidates=[page[i:i+limit] for i in offsets]
    return max(candidates,key=lambda x:sum(bool(p.search(x)) for p in patterns))

def public_url(value):
    if not isinstance(value,str) or len(value)>1800 or any(c.isspace() or ord(c)<32 for c in value):return False
    try:
        u=urlsplit(value);host=u.hostname or ''
        if u.scheme not in ('http','https') or u.username or u.password or '.' not in host or host.endswith(('.local','.internal','.localhost')):return False
        # No IP-literal destinations; only public-looking DNS names returned by search.
        try:ipaddress.ip_address(host);return False
        except ValueError:pass
        return bool(re.fullmatch(r'[A-Za-z0-9.-]+',host)) and not host.endswith('.')
    except ValueError:return False

async def contact_search(sources, candidates, *, max_candidates=2, generic=False):
    """Bounded official-site searches for missing contacts; never replace original links."""
    key=os.getenv('TAVILY_API_KEY')
    if not key or os.getenv('TBM_DEEP_CONTACT_SEARCH','true').lower()!='true':return sources
    selected=[];domains=set()
    for name,url in candidates:
        if not public_url(url):continue
        host=urlsplit(url).hostname.removeprefix('www.')
        if host in domains:continue
        name=' '.join(name.split())[:100]
        if not name:continue
        selected.append((name,host));domains.add(host)
        if len(selected)>=max(1,min(4,max_candidates)):break
    if not selected:return sources
    async def get(c,name,host):
        try:
            r=await c.post('https://api.tavily.com/search',headers={'Authorization':'Bearer '+key},json={'query':name+(' контакты телефон цены характеристики' if generic else ' контакты телефон грузоподъёмность тарифы'),'search_depth':'basic','max_results':2,'auto_parameters':False,'include_domains':[host]});r.raise_for_status()
            out=[]
            for x in r.json().get('results',[])[:2]:
                url=x.get('url','')
                if not public_url(url) or urlsplit(url).hostname.removeprefix('www.')!=host:continue
                out.append({'title':str(x.get('title',''))[:200],'url':url,'content':str(x.get('content',''))[:1800]})
            return out
        except (httpx.HTTPError,ValueError,TypeError,AttributeError):return []
    async with httpx.AsyncClient(timeout=httpx.Timeout(10,connect=4)) as c:
        try:groups=await asyncio.wait_for(asyncio.gather(*(get(c,*item) for item in selected)),timeout=12)
        except TimeoutError:return sources
    extra=[x for g in groups for x in g]
    log.info('TBM contact search queries=%d results=%d',len(selected),len(extra))
    return sources+extra

async def enrich_sources(sources):
    """Optional Tavily Extract, 10 URLs maximum, two basic requests. Preserve excerpts on failures."""
    key=os.getenv('TAVILY_API_KEY'); enabled=os.getenv('TBM_DEEP_EXTRACT','true').lower()=='true'
    if not key or not enabled:return sources
    selected=[];domains=set()
    for s in sources:
        if not public_url(s['url']):continue
        u=urlsplit(s['url']); host=u.hostname
        if not host or host in domains or u.scheme not in ('http','https'):continue
        domains.add(host);selected.append(s['url'])
        if len(selected)==10:break
    if not selected:return sources
    async def get(c,urls):
        try:
            r=await c.post('https://api.tavily.com/extract',headers={'Authorization':'Bearer '+key},json={'urls':urls,'extract_depth':'basic','include_images':False});r.raise_for_status()
            return {x['url']:x['raw_content'][:16000] for x in r.json().get('results',[]) if isinstance(x,dict) and x.get('url') in urls and isinstance(x.get('raw_content'),str)}
        except (httpx.HTTPError,ValueError,TypeError,AttributeError):return {}
    async with httpx.AsyncClient(timeout=httpx.Timeout(15,connect=4)) as c:
        try: groups=await asyncio.wait_for(asyncio.gather(*(get(c,selected[i:i+5]) for i in range(0,len(selected),5))),timeout=20)
        except TimeoutError:return sources
    extracted={k:v for g in groups for k,v in g.items()}
    log.info('TBM deep pages requested=%d extracted=%d',len(selected),len(extracted))
    return [dict(s,page_content=extracted[s['url']]) if s['url'] in extracted else s for s in sources]
