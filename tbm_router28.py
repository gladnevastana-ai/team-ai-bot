"""Bounded tool-only routing. Optional providers are off unless explicitly enabled.
No paid model fallback; account-level billing controls remain the administrator's responsibility.
"""
import asyncio, json, os, re, time, logging
from dataclasses import replace
from tbm_provider282 import object_reply, pollinations, gemini_models, choose_gemini, ProviderReplyError, failed_generation
from tbm_quota282 import DailyStore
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
def cf_units(tokens):
    # Conservative estimate: charge every token at Mistral Small's published output
    # rate (50,488 neurons / 1M tokens; Cloudflare pricing, 2026-12-09).
    # This is NOT a provider balance, does not include other apps or image traffic.
    return (max(0,int(tokens))*50488+999999)//1000000

class QuotaUnavailable(TimeoutError):
    """No eligible route within admission budget; no upstream request implied."""

class Budget:
    def __init__(self,store=None):
        self.history=defaultdict(deque);self.cooldown={};self.stats=defaultdict(lambda:{'ok':0,'fail':0});self.lock=asyncio.Lock();self.daily=defaultdict(int);self.day=None
        self.cf_429=0;self.latency={};self.store=store;self.today_stats={};self.units=defaultdict(int);self.last_error={};self.plain_until={};self.storage_ok=store is None;self.loaded=False
    def refresh(self):
        if self.store is None:return
        try:
            self.today_stats=self.store.load(self.day)
            self.daily.update({r:s['attempts'] for r,s in self.today_stats.items()});self.units.update({r:s['units'] for r,s in self.today_stats.items()});self.storage_ok=True;self.loaded=True
        except Exception as e:
            self.storage_ok=False;log.warning('TBM282 quota storage error kind=%s',type(e).__name__)
    def unit_limit(self,r):
        if r.alias!='cloudflare-text':return 0
        try:return min(10000,max(1,int(os.getenv('TBM_CF_DAILY_NEURONS','8000'))))
        except ValueError:return 8000
    def reserve_daily(self,r,amount):
        units=cf_units(amount) if self.unit_limit(r) else 0
        if self.store is None:
            self.daily[r.alias]+=1;self.units[r.alias]+=units;return True
        try:
            n=self.store.reserve(self.day,r.alias,self.daily_limit(r),units,self.unit_limit(r));self.storage_ok=True
            if n is None:self.refresh();return False
            self.daily[r.alias],self.units[r.alias]=n;return True
        except Exception as e:
            self.storage_ok=False;log.warning('TBM282 quota reservation error kind=%s',type(e).__name__)
            # Fail closed when durable accounting is configured; no uncounted requests.
            raise RuntimeError('Локальный учёт квот недоступен') from None
    def daily_limit(self,r):
        # Optional local request ceiling, NOT a provider credit/billing limit.
        key='TBM_DAILY_'+r.alias.upper().replace('-','_')
        default={'cloudflare-text':100,'openrouter-reserve':50,'pollinations-text':30,'huggingface-text':10,'gemini-text':50}.get(r.alias,0)
        try:return max(0,int(os.getenv(key,str(default))))
        except ValueError:return default
    def rollover(self):
        day=datetime.now(timezone.utc).date()
        if self.day!=day:
            self.daily.clear();self.units.clear();self.today_stats={};self.day=day;self.loaded=False
        if self.store is not None and not self.loaded:self.refresh()
    def delay(self,r,amount,now):
        self.rollover()
        if self.store is not None:
            from tbm_memory import conflicted
            if conflicted():return float('inf')
        hold=os.getenv('TBM_TOOL_QUOTA_HOLD_DAY','').strip()
        if hold and hold==self.day.isoformat():return float('inf')
        limit=self.daily_limit(r)
        if limit and self.daily[r.alias]>=limit:return float('inf')
        unit_limit=self.unit_limit(r)
        if unit_limit and self.units[r.alias]+cf_units(amount)>unit_limit:return float('inf')
        q=self.history[r.alias]
        while q and q[0][0]+60<=now:q.popleft()
        wait=max(0,self.cooldown.get(r.alias,0)-now)
        if r.tpm and sum(x[1] for x in q)+amount>r.tpm:
            if amount>r.tpm:return float('inf')
            total=sum(x[1] for x in q)+amount
            for ts,n,*_ in q:
                total-=n
                if total<=r.tpm:wait=max(wait,ts+60-now);break
        return wait
    async def acquire(self, candidates, amount, deadline, headroom=None):
        while True:
            async with self.lock:
                now=time.monotonic()
                if now>=deadline:raise QuotaUnavailable('Бюджет допуска квоты исчерпан')
                waits=[(self.delay(r,amount+(headroom or {}).get(r.alias,0),now),r) for r in candidates]
                for delay,r in waits:
                    if delay<=0:
                        if not self.reserve_daily(r,amount):continue
                        reservation=[now,amount,cf_units(amount) if self.unit_limit(r) else 0] if r.tpm or self.unit_limit(r) else None
                        if r.tpm:self.history[r.alias].append(reservation)
                        return r,reservation
                delay=min((x[0] for x in waits),default=float('inf'))
            if delay+0.2>=deadline-time.monotonic():raise QuotaUnavailable('Нет маршрута с доступной квотой')
            await asyncio.sleep(max(0.05,delay+0.05))
    async def outcome(self,r,ok,delay=0,reservation=None,actual=None,rejected=False,reason=None,day=None):
        async with self.lock:
            units_delta=0
            if reservation is not None:
                if self.unit_limit(r) and len(reservation)>2:
                    reserved=reservation[2]
                    measured=0 if rejected else cf_units(actual) if type(actual) is int and actual>=0 else reserved
                    units_delta=measured-reserved
                    if day is None or day==self.day:self.units[r.alias]=max(0,self.units[r.alias]+units_delta)
                if rejected:reservation[1]=0
                elif actual is not None:reservation[1]=max(0,actual)
            self.stats[r.alias]['ok' if ok else 'fail']+=1
            if not ok and reason:self.last_error[r.alias]=reason
            if self.store is not None:
                try:self.store.outcome(day or self.day,r.alias,ok,actual if type(actual) is int and actual>=0 else 0,units_delta)
                except Exception as e:self.storage_ok=False;log.warning('TBM282 quota outcome storage kind=%s',type(e).__name__)
            if delay:self.cooldown[r.alias]=max(self.cooldown.get(r.alias,0),time.monotonic()+delay)
BUDGET=Budget(DailyStore())

def status_text():
    BUDGET.rollover();BUDGET.refresh();now=time.monotonic(); lines=['TBM 2.8.6 — текстовые маршруты инструментов','OK/ошибки — за процесс; суточный учёт UTC в SQLite, входит в снимок памяти. Не баланс API.', 'Хранилище квот: '+('OK' if BUDGET.storage_ok else 'ошибка')]
    from tbm_memory import conflicted
    if conflicted():lines.append('Текстовые инструменты приостановлены: конфликт снимка памяти. /backup status')
    if os.getenv('TBM_TOOL_QUOTA_HOLD_DAY','').strip()==BUDGET.day.isoformat():lines.append('Инструменты приостановлены до следующего UTC-дня (защита после потери счётчиков).')
    for r in routes():
        s=BUDGET.stats[r.alias]; pause=max(0,int(BUDGET.cooldown.get(r.alias,0)-now))
        lines.append(f'{r.alias}: {r.model}; OK {s["ok"]}, ошибок {s["fail"]}, пауза {pause} с; запросов сегодня {BUDGET.daily[r.alias]}; лимит {BUDGET.daily_limit(r) or 'не задан'}')
        today=BUDGET.today_stats.get(r.alias,{})
        if today:lines.append(f'  Сегодня: OK {today.get("ok",0)}, ошибок {today.get("fail",0)}, известных токенов {today.get("tokens",0)}')
        if BUDGET.unit_limit(r):lines.append(f'  Neurons: локальная оценка {BUDGET.units[r.alias]} / {BUDGET.unit_limit(r)} (только текст TBM)')
        if r.alias in BUDGET.last_error:lines.append('  Последняя ошибка: '+BUDGET.last_error[r.alias])
    active={r.alias for r in routes()}
    for alias in ('cloudflare-text','huggingface-text','pollinations-text','gemini-text'):
        if alias not in active:lines.append(alias+': выключен (проверьте ключ и разрешающий флаг)')
    lines.append('G4F не подключён. TBM_ROUTER_V2='+os.getenv('TBM_ROUTER_V2','false'))
    return '\n'.join(lines)

async def resolved_routes(configured,deadline):
    configured=list(configured)
    # Optional auto-discovery selects only explicitly confirmed models, never arbitrary paid ones.
    allowed=[x.strip() for x in os.getenv('TBM_GEMINI_ALLOWED_MODELS','').split(',') if re.fullmatch(r'gemini-[a-zA-Z0-9.-]{1,90}',x.strip())][:10]
    if allowed:
        for r in list(configured):
            if r.alias!='gemini-text':continue
            try:
                selected=await asyncio.wait_for(choose_gemini(os.environ[r.key],r.model,allowed),timeout=min(5,max(0.1,deadline-time.monotonic())))
                configured.remove(r)
                if selected:configured.append(replace(r,model=selected))
            except Exception as e:
                configured.remove(r);log.warning('TBM282 gemini discovery failed kind=%s status=%s',type(e).__name__,getattr(e,'status_code',None))
    return configured

async def complete(make_client,text,system,structured,parse_object,profile,state):
    from tbm_retry import retry_delay,schema_for
    coding=profile in ('code_generate','code_repair','code_review')
    extract=profile in ('analytics','extract'); deadline=time.monotonic()+(110 if coding else 86 if extract else 68 if profile=='verify' else 70)
    configured=routes(); priorities=('cloudflare-text','tbm-tool-fast','tbm-tool-quality','gemini-text','huggingface-text','pollinations-text','openrouter-reserve') if extract else ('tbm-tool-quality','tbm-tool-fast','gemini-text','cloudflare-text','huggingface-text','pollinations-text','openrouter-reserve')
    if profile=='verify':
        priorities=('tbm-tool-quality','tbm-tool-fast','gemini-text','huggingface-text','openrouter-reserve','pollinations-text','cloudflare-text')
        # Prefer models not used for extraction in this job. A second opinion over
        # the same sources is not independent external verification.
        used=state.get('extraction_routes',set()) or {'cloudflare-text'}
        # Never exclude healthy Groq merely because extraction used it. Prefer
        # a different healthy model, but repeated review is better than no review.
        configured=[r for r in configured if r.alias in ('tbm-tool-quality','tbm-tool-fast','gemini-text')]
        priorities=tuple(sorted(priorities,key=lambda a:(a in used,priorities.index(a))))
    if coding:
        # Do not let slow generic reserves consume the repair budget.
        configured=[r for r in configured if r.alias in ('tbm-tool-quality','tbm-tool-fast')]
    configured=await resolved_routes(configured,deadline)
    configured.sort(key=lambda r:priorities.index(r.alias))
    tried=set();last=None;plain=set();short_retry=set()
    cap=650 if profile=="verify" else 1400 if extract else (4500 if structured else 3000)
    if coding and not structured:cap=3800
    if profile=='code_review' or 'Верни JSON {"ok"' in system:cap=900
    if profile=='code_generate' and '"manifest"' in system:cap=1400
    elif profile=='code_generate' and structured and 'ровно один файл' in system:cap=2400
    if profile=='code_repair':
        # Single-file patches need less output reservation than full project generation.
        try:repair=json.loads(text)
        except (ValueError,TypeError):repair=None
        if isinstance(repair,dict) and isinstance(repair.get('file'),dict):
            original=repair['file'].get('content','')
            if isinstance(original,str):cap=min(cap,max(1000 if structured else 1500,(len(original.encode('utf-8'))+2)//3+(650 if structured else 900)))
    # Conservative estimate for Cyrillic and JSON; avoid logging content.
    input_estimate=max(1,(len((text+system).encode('utf-8'))+2)//3)+100
    if coding:
        # Reserve a feasible output allowance, never bypass the TPM limiter.
        cap=min(cap,8000-input_estimate)
        if cap < (400 if profile=='code_review' else 800):
            raise ValueError('Контекст проекта слишком велик для доступной квоты Groq; разделите задачу')
    estimate=input_estimate+cap
    for _ in range(5):
        remaining=deadline-time.monotonic()
        available=[r for r in configured if r.alias not in tried and (r.alias not in ('openrouter-reserve','pollinations-text') or remaining>=5)]
        if extract and BUDGET.latency.get('cloudflare-text',0)>6:
            # Only select fast route when rolling budget allows; acquire still enforces quota.
            available.sort(key=lambda r:0 if r.alias=='tbm-tool-fast' else 1 if r.alias=='cloudflare-text' else 2)
        if not available:break
        if profile=='verify':
            log.info("TBM285 verify candidates=%s", ",".join(r.alias for r in available))
        if coding:
            for candidate in available:
                wait=BUDGET.delay(candidate,estimate,time.monotonic())
                log.info('TBM284 coding route=%s phase=%s reserve=%s wait=%.2fs',candidate.alias,profile,estimate,wait)
        try:
            admission_end=min(deadline-1,time.monotonic()+62) if extract else deadline
            admission_started=time.monotonic()
            r,reservation=await BUDGET.acquire(available,estimate,admission_end,headroom={"tbm-tool-quality":1800} if extract else None)
            if extract:log.info('TBM286 admission route=%s waited=%.2fs',r.alias,time.monotonic()-admission_started)
        except TimeoutError as e:
            log.info('TBM286 quota unavailable profile=%s candidates=%s',profile,','.join(x.alias for x in available))
            last=e;break
        tried.add(r.alias);state['attempts']+=1
        phase='transport';started=time.monotonic();actual=None;response_received=False;reserved_day=BUDGET.day
        try:
            params={'model':r.model if r.base else r.alias,'messages':[{'role':'system','content':system+(' Ответ только JSON.' if structured else '')},{'role':'user','content':text}], 'max_tokens':cap}
            if not r.base:params['extra_body']={'disable_fallbacks':True,'num_retries':0}
            if r.tpm:
                params['reasoning_effort']='low'
                use_schema=structured and r.alias not in plain and BUDGET.plain_until.get(r.alias,0)<=time.monotonic()
                schema=schema_for(system) if use_schema else None
                if schema:params['response_format']={'type':'json_schema','json_schema':{'name':'tbm_result','strict':True,'schema':schema}}
                elif use_schema:params['response_format']={'type':'json_object'}
            # External providers may not support JSON mode. Parse and validate locally instead.
            timeout=min(35 if coding else 20 if extract else 12 if profile=='verify' else 30,deadline-time.monotonic())
            if timeout<=0:raise TimeoutError('deadline')
            if r.alias=='pollinations-text':
                if structured and enabled('TBM_POLLINATIONS_JSON_MODE'):params['response_format']={'type':'json_object'}
                response=await asyncio.wait_for(pollinations(params,os.environ[r.key],timeout),timeout=timeout)
            else:
                client=AsyncOpenAI(api_key=os.environ[r.key],base_url=r.base,max_retries=0,timeout=timeout) if r.base else make_client()
                async with client:response=await asyncio.wait_for(client.chat.completions.create(**params),timeout=timeout)
            phase='model_content'
            response_received=True
            choice=response.choices[0]; content=choice.message.content or ''; usage=getattr(response,'usage',None)
            for k in ('prompt_tokens','completion_tokens'):
                n=getattr(usage,k,None)
                if type(n) is int and n>=0:state[k]+=n
            total=getattr(usage,'total_tokens',None)
            pt,ct=(getattr(usage,k,None) for k in ('prompt_tokens','completion_tokens'))
            actual=total if type(total) is int and total>=0 else pt+ct if type(pt) is int and type(ct) is int and pt>=0 and ct>=0 else None
            if choice.finish_reason not in ('stop',None) or not isinstance(content,str) or not content.strip():raise ValueError('incomplete')
            if structured:
                phase='model_json'
                obj=object_reply(content,parse_object,system,profile)
                content=json.dumps(obj,ensure_ascii=False)
            if extract:state.setdefault('extraction_routes',set()).add(r.alias)
            if r.alias=='cloudflare-text':BUDGET.cf_429=0
            elapsed=time.monotonic()-started;BUDGET.latency[r.alias]=0.7*BUDGET.latency.get(r.alias,elapsed)+0.3*elapsed
            await BUDGET.outcome(r,True,reservation=reservation,actual=actual,day=reserved_day);log.info('TBM282 success route=%s elapsed=%.2fs tokens=%s',r.alias,time.monotonic()-started,actual);return content
        except Exception as e:
            last=e; status=getattr(e,'status_code',None); status=200 if status is None and response_received else status; delay=retry_delay(e) if status==429 else None
            cooldown=max(1,delay+0.6) if delay is not None else (60 if status==429 else 300 if status in (401,402,403,404) else 15 if isinstance(e,TimeoutError) or type(e).__name__ in ('APITimeoutError','APIConnectionError','ReadTimeout','ConnectError') or status in (500,502,503,504) else 0)
            phase=getattr(e,'phase',phase)
            if status==400 and structured and r.tpm and (coding or profile in ('verify','analytics','extract')):
                # Explicit schema failures can contain a complete answer rejected solely for encoding.
                recovered=failed_generation(e)
                if recovered:
                    try:
                        obj=object_reply(recovered,parse_object,system,profile)
                        await BUDGET.outcome(r,False,reservation=reservation,reason='schema_400/recovered_locally',day=reserved_day)
                        if extract:state.setdefault('extraction_routes',set()).add(r.alias)
                        log.warning('TBM282 schema recovery route=%s HTTP=400 (provider failure, locally parsed)',r.alias)
                        return json.dumps(obj,ensure_ascii=False)
                    except (ValueError,TypeError):pass
            # Bad model JSON is a capability failure, not a 429. Prevent repeated attempts per batch.
            if isinstance(e,(ValueError,IndexError,TypeError)) and status not in (400,401,402,403,404,429):cooldown=max(cooldown,300 if r.alias in ('pollinations-text','openrouter-reserve') else 20)
            if r.alias=='cloudflare-text' and status==429:
                count=BUDGET.cf_429+1;BUDGET.cf_429=count
                cooldown=max(cooldown,300 if count==1 else 1800)
            if r.alias=='openrouter-reserve' and isinstance(e,TimeoutError):cooldown=max(cooldown,120)
            reason=f'{phase}/{type(e).__name__}/HTTP {status if status is not None else "unknown"}'
            await BUDGET.outcome(r,False,cooldown,reservation=reservation,actual=actual,rejected=status==429,reason=reason,day=reserved_day)
            log.warning('TBM282 failure route=%s phase=%s status=%s kind=%s elapsed=%.2fs cooldown=%.1fs',r.alias,phase,status,type(e).__name__,time.monotonic()-started,cooldown)
            if status==400 and structured and r.tpm and r.alias not in plain:
                plain.add(r.alias);BUDGET.plain_until[r.alias]=time.monotonic()+300;tried.discard(r.alias)
            if status==429 and delay is not None and delay<=10 and not r.base and r.alias not in short_retry:
                short_retry.add(r.alias)
                # Give other providers priority, but allow a short recovery if all else is unavailable.
                tried.discard(r.alias)
    if last:raise last
    if extract:raise QuotaUnavailable('Нет доступного маршрута извлечения')
    raise ValueError('Нет доступного маршрута ИИ')

async def probe(make_client):
    lines=['TBM 2.8.6 — проверка JSON (синтетический запрос, расходует квоту).']
    configured=routes();resolved=await resolved_routes(configured,time.monotonic()+6)
    for r in configured:
        actual_route=next((x for x in resolved if x.alias==r.alias),None)
        if actual_route is None:lines.append(r.alias+': нет разрешённой доступной модели');continue
        r=actual_route;reservation=None; attempted=False;actual=None;phase='transport';received=False
        try:
            _,reservation=await BUDGET.acquire([r],800,time.monotonic()+1)
            reserved_day=BUDGET.day
            params={'model':r.model if r.base else r.alias,'messages':[{'role':'system','content':'You are a JSON generator. Output only one valid JSON object; no explanation or markdown.'},{'role':'user','content':'Return exactly this JSON object: {"ok":true}'}],'max_tokens':512}
            if not r.base:params['extra_body']={'disable_fallbacks':True,'num_retries':0}
            if r.tpm:params['reasoning_effort']='low'
            attempted=True
            if r.alias=='pollinations-text':
                if enabled('TBM_POLLINATIONS_JSON_MODE'):params['response_format']={'type':'json_object'}
                response=await asyncio.wait_for(pollinations(params,os.environ[r.key],12),timeout=12)
            else:
                client=AsyncOpenAI(api_key=os.environ[r.key],base_url=r.base,max_retries=0,timeout=12) if r.base else make_client()
                async with client:response=await asyncio.wait_for(client.chat.completions.create(**params),timeout=12)
            from tbm_agents import parse_object
            received=True;phase='model_content'
            usage=getattr(response,'usage',None);actual=getattr(usage,'total_tokens',None)
            if type(actual) is not int:
                pt,ct=(getattr(usage,k,None) for k in ('prompt_tokens','completion_tokens'))
                actual=pt+ct if type(pt) is int and type(ct) is int and pt>=0 and ct>=0 else None
            choice=response.choices[0]
            if choice.finish_reason not in ('stop',None):raise ValueError('probe_incomplete')
            phase='model_json'
            if object_reply(choice.message.content,parse_object).get('ok') is not True:raise ValueError('probe_json')
            await BUDGET.outcome(r,True,reservation=reservation,actual=actual,day=reserved_day)
            lines.append(r.alias+': JSON OK')
        except Exception as e:
            status=getattr(e,'status_code',None);status=200 if status is None and received else status
            phase=getattr(e,'phase',phase);reason=f'probe/{phase}/{type(e).__name__}/HTTP {status}'
            cooldown=60 if status==429 else 300 if isinstance(e,ValueError) and r.alias in ('pollinations-text','openrouter-reserve') else 120 if isinstance(e,TimeoutError) and r.alias=='openrouter-reserve' else 20 if isinstance(e,ValueError) else 0
            if attempted:await BUDGET.outcome(r,False,cooldown,reservation=reservation,actual=actual,rejected=status==429,reason=reason,day=reserved_day)
            lines.append(r.alias+': '+phase+'/'+type(e).__name__+(' / HTTP '+str(status) if status else ''))
    return '\n'.join(lines)

async def discover_gemini_text():
    key=os.getenv('GEMINI_KEY_1') or os.getenv('GEMINI_API_TOKEN')
    if not key:return 'Gemini: ключ не настроен.'
    try:
        models=await asyncio.wait_for(gemini_models(key),timeout=18)
        return 'Gemini: доступные модели generateContent (доступ не подтверждает бесплатность):\n'+'\n'.join(models[:60])+('\n' if models else 'Нет моделей.')
    except Exception as e:return 'Gemini: ошибка списка моделей '+str(getattr(e,'status_code',None) or type(e).__name__)
