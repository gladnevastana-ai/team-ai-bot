"""Bounded tool-only routing. Optional providers are off unless explicitly enabled.
No paid model fallback; account-level billing controls remain the administrator's responsibility.
"""
import asyncio, json, os, re, time, logging
from collections import defaultdict, deque
from datetime import datetime, timezone
from dataclasses import dataclass
def AsyncOpenAI(**kwargs):
    from openai import AsyncOpenAI as Client
    return Client(**kwargs)
log=logging.getLogger('tbm.router28')
@dataclass(frozen=True)
class Route:
    alias:str; model:str; key:str; base:str=''; tpm:int=0; flag:str=''

def enabled(flag):return os.getenv(flag,'').lower()=='true'

def routes():
    out=[Route('tbm-tool-quality','openai/gpt-oss-120b','GROQ_KEY',tpm=8000),Route('tbm-tool-fast','openai/gpt-oss-20b','GROQ_KEY',tpm=8000)]
    if os.getenv('OPENROUTER_API_KEY'):out.append(Route('openrouter-reserve','openrouter/free','OPENROUTER_API_KEY'))
    cf=os.getenv('CLOUDFLARE_ACCOUNT_ID','')
    if enabled('TBM_CF_FREE_CONFIRMED') and os.getenv('CLOUDFLARE_API_TOKEN') and re.fullmatch(r'[a-fA-F0-9]{32}',cf):
        out.append(Route('cloudflare-text','@cf/mistralai/mistral-small-3.1-24b-instruct','CLOUDFLARE_API_TOKEN',f'https://api.cloudflare.com/client/v4/accounts/{cf}/ai/v1'))
    if enabled('TBM_HF_CREDITS_ONLY') and os.getenv('HF_TOKEN') and re.fullmatch(r'[A-Za-z0-9._-]+/[A-Za-z0-9._-]+(?::[A-Za-z0-9._-]+)?',os.getenv('TBM_HF_MODEL','')):
        out.append(Route('huggingface-text',os.environ['TBM_HF_MODEL'],'HF_TOKEN','https://router.huggingface.co/v1'))
    if enabled('TBM_POLLINATIONS_CREDITS_ONLY') and os.getenv('POLLINATIONS_API_KEY'):
        out.append(Route('pollinations-text','openai/gpt-oss-20b','POLLINATIONS_API_KEY','https://gen.pollinations.ai/v1'))
    if enabled('TBM_GEMINI_FREE_CONFIRMED') and (os.getenv('GEMINI_KEY_1') or os.getenv('GEMINI_API_TOKEN')):
        out.append(Route('gemini-text',os.getenv('TBM_GEMINI_MODEL','gemini-2.5-flash'),'GEMINI_KEY_1' if os.getenv('GEMINI_KEY_1') else 'GEMINI_API_TOKEN','https://generativelanguage.googleapis.com/v1beta/openai/'))
    return out

# Process-local rolling reservation, not the provider's authoritative accounting.
# Retain reservations after timeouts because the upstream may still have billed tokens.
class Budget:
    def __init__(self):self.history=defaultdict(deque);self.cooldown={};self.stats=defaultdict(lambda:{'ok':0,'fail':0});self.lock=asyncio.Lock();self.daily=defaultdict(int);self.day=None
    def daily_limit(self,r):
        # Optional local request ceiling, NOT a provider credit/billing limit.
        key='TBM_DAILY_'+r.alias.upper().replace('-','_')
        try:return max(0,int(os.getenv(key,'0')))
        except ValueError:return 0
    def rollover(self):
        day=datetime.now(timezone.utc).date()
        if self.day!=day:self.daily.clear();self.day=day
    def delay(self,r,amount,now):
        self.rollover()
        limit=self.daily_limit(r)
        if limit and self.daily[r.alias]>=limit:return float('inf')
        q=self.history[r.alias]
        while q and q[0][0]+60<=now:q.popleft()
        wait=max(0,self.cooldown.get(r.alias,0)-now)
        if r.tpm and sum(x[1] for x in q)+amount>r.tpm:
            if amount>r.tpm:return float('inf')
            total=sum(x[1] for x in q)+amount
            for ts,n in q:
                total-=n
                if total<=r.tpm:wait=max(wait,ts+60-now);break
        return wait
    async def acquire(self, candidates, amount, deadline):
        while True:
            async with self.lock:
                now=time.monotonic()
                if now>=deadline:raise TimeoutError('Бюджет времени исчерпан')
                waits=[(self.delay(r,amount,now),r) for r in candidates]
                for delay,r in waits:
                    if delay<=0:
                        self.daily[r.alias]+=1
                        reservation=[now,amount] if r.tpm else None
                        if reservation is not None:self.history[r.alias].append(reservation)
                        return r,reservation
                delay=min((x[0] for x in waits),default=float('inf'))
            if delay+0.2>=deadline-time.monotonic():raise TimeoutError('Нет маршрута с доступной квотой')
            await asyncio.sleep(max(0.05,delay+0.05))
    async def outcome(self,r,ok,delay=0,reservation=None,actual=None,rejected=False):
        async with self.lock:
            if reservation is not None:
                if rejected:reservation[1]=0
                elif actual is not None:reservation[1]=max(0,actual)
            self.stats[r.alias]['ok' if ok else 'fail']+=1
            if delay:self.cooldown[r.alias]=max(self.cooldown.get(r.alias,0),time.monotonic()+delay)
BUDGET=Budget()

def status_text():
    BUDGET.rollover();now=time.monotonic(); lines=['TBM 2.8.1 — текстовые маршруты инструментов','Статистика с запуска; наличие ключа не подтверждает доступность или остаток квоты.']
    for r in routes():
        s=BUDGET.stats[r.alias]; pause=max(0,int(BUDGET.cooldown.get(r.alias,0)-now))
        lines.append(f'{r.alias}: {r.model}; OK {s["ok"]}, ошибок {s["fail"]}, пауза {pause} с; запросов сегодня (процесс) {BUDGET.daily[r.alias]}')
    active={r.alias for r in routes()}
    for alias in ('cloudflare-text','huggingface-text','pollinations-text','gemini-text'):
        if alias not in active:lines.append(alias+': выключен (проверьте ключ и разрешающий флаг)')
    lines.append('G4F не подключён. TBM_ROUTER_V2='+os.getenv('TBM_ROUTER_V2','false'))
    return '\n'.join(lines)

async def complete(make_client,text,system,structured,parse_object,profile,state):
    from tbm_retry import retry_delay,schema_for
    extract=profile in ('analytics','extract'); deadline=time.monotonic()+(29 if extract else 70)
    configured=routes(); priorities=('cloudflare-text','tbm-tool-fast','gemini-text','huggingface-text','pollinations-text','tbm-tool-quality','openrouter-reserve') if extract else ('tbm-tool-quality','openrouter-reserve','gemini-text','tbm-tool-fast','cloudflare-text','huggingface-text','pollinations-text')
    if profile=='verify':
        priorities=('tbm-tool-quality','pollinations-text','tbm-tool-fast','openrouter-reserve','gemini-text','huggingface-text','cloudflare-text')
        # Never use the primary extraction provider as the independent reviewer.
        configured=[r for r in configured if r.alias!='cloudflare-text']
    configured.sort(key=lambda r:priorities.index(r.alias))
    tried=set();last=None;plain=set();short_retry=set()
    cap=900 if profile=="verify" else 1400 if extract else (4500 if structured else 3000)
    if 'Верни JSON {"ok"' in system:cap=900
    # Conservative estimate for Cyrillic and JSON; avoid logging content.
    estimate=max(1,(len((text+system).encode('utf-8'))+2)//3)+cap+100
    for _ in range(5):
        available=[r for r in configured if r.alias not in tried]
        if not available:break
        try:r,reservation=await BUDGET.acquire(available,estimate,deadline)
        except TimeoutError as e:last=e;break
        tried.add(r.alias);state['attempts']+=1
        try:
            params={'model':r.model if r.base else r.alias,'messages':[{'role':'system','content':system+(' Ответ только JSON.' if structured else '')},{'role':'user','content':text}], 'max_tokens':cap}
            if not r.base:params['extra_body']={'disable_fallbacks':True,'num_retries':0}
            if r.tpm:
                params['reasoning_effort']='low'
                schema=schema_for(system) if structured and r.alias not in plain else None
                if schema:params['response_format']={'type':'json_schema','json_schema':{'name':'tbm_result','strict':True,'schema':schema}}
                elif structured and r.alias not in plain:params['response_format']={'type':'json_object'}
            # External providers may not support JSON mode. Parse and validate locally instead.
            timeout=min(20 if extract else 30,deadline-time.monotonic())
            if timeout<=0:raise TimeoutError('deadline')
            client=AsyncOpenAI(api_key=os.environ[r.key],base_url=r.base,max_retries=0,timeout=timeout) if r.base else make_client()
            async with client:
                response=await asyncio.wait_for(client.chat.completions.create(**params),timeout=timeout)
            choice=response.choices[0]; content=choice.message.content or ''; usage=getattr(response,'usage',None)
            for k in ('prompt_tokens','completion_tokens'):
                n=getattr(usage,k,None)
                if type(n) is int and n>=0:state[k]+=n
            if choice.finish_reason not in ('stop',None) or not content.strip():raise ValueError('incomplete')
            if structured:
                obj=parse_object(content)
                if extract and not isinstance(obj.get('rows'),list):raise ValueError('rows')
                content=json.dumps(obj,ensure_ascii=False)
            total=getattr(usage,'total_tokens',None)
            await BUDGET.outcome(r,True,reservation=reservation,actual=total if type(total) is int and total>=0 else None);log.info('TBM28 success route=%s',r.alias);return content
        except Exception as e:
            last=e; status=getattr(e,'status_code',None); delay=retry_delay(e) if status==429 else None
            cooldown=max(1,delay+0.6) if delay is not None else (60 if status==429 else 300 if status in (401,402,403,404) else 15 if isinstance(e,TimeoutError) or type(e).__name__ in ('APITimeoutError','APIConnectionError','ReadTimeout','ConnectError') or status in (500,502,503,504) else 0)
            await BUDGET.outcome(r,False,cooldown,reservation=reservation,rejected=status in (400,429));log.warning('TBM28 failure route=%s status=%s kind=%s',r.alias,status,type(e).__name__)
            if status==400 and structured and r.tpm and r.alias not in plain:
                plain.add(r.alias);tried.discard(r.alias)
            if status==429 and delay is not None and delay<=10 and not r.base and r.alias not in short_retry:
                short_retry.add(r.alias)
                # Give other providers priority, but allow a short recovery if all else is unavailable.
                tried.discard(r.alias)
    if last:raise last
    raise ValueError('Нет доступного маршрута ИИ')

async def probe(make_client):
    lines=['TBM 2.8.1 — проверка настроенных маршрутов (синтетический запрос, расходует квоту).']
    for r in routes():
        reservation=None; attempted=False
        try:
            _,reservation=await BUDGET.acquire([r],100,time.monotonic()+1)
            client=AsyncOpenAI(api_key=os.environ[r.key],base_url=r.base,max_retries=0,timeout=12) if r.base else make_client()
            params={'model':r.model if r.base else r.alias,'messages':[{'role':'user','content':'Reply with OK only.'}],'max_tokens':64}
            if not r.base:params['extra_body']={'disable_fallbacks':True,'num_retries':0}
            if r.tpm:params['reasoning_effort']='low'
            attempted=True
            async with client:
                response=await asyncio.wait_for(client.chat.completions.create(**params),timeout=12)
            if not response.choices[0].message.content:raise ValueError('empty')
            await BUDGET.outcome(r,True,reservation=reservation)
            lines.append(r.alias+': ответ получен')
        except Exception as e:
            status=getattr(e,'status_code',None)
            if attempted:await BUDGET.outcome(r,False,60 if status==429 else 0,reservation=reservation,rejected=status in (400,429))
            lines.append(r.alias+': '+(str(status) if status else type(e).__name__))
    return '\n'.join(lines)
