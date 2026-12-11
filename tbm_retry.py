"""Bounded retries for tool calls; no user content or secrets in diagnostics."""
import asyncio, json, logging, re, time, os
from contextvars import ContextVar
log=logging.getLogger('tbm.retry')
# A job-local circuit breaker: never keep trying a timed-out/rate-limited
# provider during the same multi-stage task. Other jobs are not affected.
JOB_STATE=ContextVar('tbm_retry_job',default=None)
PRIMARY='tbm-tool-quality'
RESERVE='openrouter-reserve'
FAST='tbm-tool-fast'

def retry_delay(exc):
    headers=getattr(getattr(exc,'response',None),'headers',{}) or {}
    try:
        v=float(headers.get('retry-after',headers.get('Retry-After','')))
        if 0<=v<=3600:return v
    except (ValueError,TypeError):pass
    m=re.search(r'try again in\s+([0-9.]+)s',str(exc),re.I)
    return float(m[1]) if m else None

def schema_for(system):
    def obj(props):return {'type':'object','properties':props,'required':list(props),'additionalProperties':False}
    string={'type':'string'}
    if '"rows":[{"id"' in system or 'Извлеки данные только' in system or system=='extract':
        return obj({'rows':{'type':'array','items':obj({'id':{'type':'integer'},**{k:string for k in ('name','capacity','tariff','phone','conditions','quote')}})}})
    if '"checks"' in system:return obj({'checks':{'type':'array','items':obj({'id':{'type':'integer'},'verdict':{'type':'string','enum':['relevant','uncertain','irrelevant']},'quote':string})}})
    if '"files"' in system:return obj({'files':{'type':'array','items':obj({'path':string,'content':string})}})
    if '"ok"' in system and '"issues"' in system:return obj({'ok':{'type':'boolean'},'issues':{'type':'array','items':string}})
    return None



def begin_job():
    return JOB_STATE.set({'blocked':set(),'bad_outputs':{},'attempts':0,'prompt_tokens':0,'completion_tokens':0})


def end_job(token):
    state=JOB_STATE.get()
    if state is not None:
        log.info('TBM job API attempts=%d prompt_tokens_known=%d completion_tokens_known=%d blocked_routes=%s',state['attempts'],state['prompt_tokens'],state['completion_tokens'],','.join(sorted(state['blocked'])) or 'none')
    JOB_STATE.reset(token)


async def tool_completion(make_client,text,system,structured,parse_object,profile='standard'):
    if profile in ('code_generate','code_repair','code_review') or os.getenv('TBM_ROUTER_V2','false').lower()=='true':
        from tbm_router28 import complete
        state=JOB_STATE.get() or {'attempts':0,'prompt_tokens':0,'completion_tokens':0}
        return await complete(make_client,text,system,structured,parse_object,profile,state)
    reserve=bool(os.getenv('OPENROUTER_API_KEY'))
    # Compact extraction has a tighter per-batch budget than code/document generation.
    analytics=profile=='analytics'
    extraction=profile in ('extract','analytics')
    max_attempts=3 if analytics else (2 if extraction else (4 if reserve else 3))
    per_attempt=12 if analytics else (18 if extraction else 30)
    deadline=time.monotonic()+(30 if analytics else (35 if extraction else 70))
    state=JOB_STATE.get()
    if state is None:state={'blocked':set(),'bad_outputs':{},'attempts':0,'prompt_tokens':0,'completion_tokens':0}
    blocked=state['blocked']; route=FAST if extraction else PRIMARY; last_error=None; increased=False; plain=False; waited=False
    retry_at=state.setdefault('analytics_retry_at',{}) if analytics else {}
    def reopen_routes():
        now=time.monotonic()
        for r,until in list(retry_at.items()):
            if until<=now:
                blocked.discard(r);retry_at.pop(r,None)
    def analytics_route(exclude=None):
        reopen_routes()
        return next((r for r in (FAST,PRIMARY,RESERVE) if r!=exclude and r not in blocked and (r!=RESERVE or reserve)),None)
    if analytics:
        reopen_routes()
        route=analytics_route() or route
    if route in blocked and not analytics:
        route=state.get('preferred',RESERVE if reserve else FAST)
        if route in blocked:route=next((r for r in (FAST,PRIMARY,RESERVE) if r not in blocked and (r!=RESERVE or reserve)),route)
    for i in range(max_attempts):
        if analytics:
            reopen_routes()
            if route in blocked or (route==RESERVE and not reserve):
                new=analytics_route()
                if new is None:
                    future=[t for r,t in retry_at.items() if r!=RESERVE or reserve]
                    delay=max(0,min(future)-time.monotonic()) if future else float('inf')
                    if delay<=20 and deadline-time.monotonic()>delay+1:
                        await asyncio.sleep(delay+0.1);new=analytics_route()
                    if new is None:break
                if new!=route:plain=False
                route=new
        if route in blocked:
            route=next((r for r in (FAST,PRIMARY,RESERVE) if r not in blocked and (r!=RESERVE or reserve)),route)
        if route in blocked or (route==RESERVE and not reserve):break
        reason='unknown'; content=''; usage=None; received=False; started=time.monotonic()
        try:
            async with make_client() as client:
                params={'model':route,'messages':[{'role':'system','content':system+(' Ответ только JSON.' if structured else '')},{'role':'user','content':text}]}
                params['max_tokens']=(2400 if increased else 1800) if analytics else ((3000 if increased else 2200) if extraction else ((6500 if structured else 4000) if increased else (4500 if structured else 3000)))
                if route in (PRIMARY,FAST):params['reasoning_effort']='low'
                if 'Верни JSON {"ok"' in system:params['max_tokens']=900
                # Explicit tool aliases have no configured proxy fallback. This override also
                # protects against future default-fallback configuration changes.
                params['extra_body']={'disable_fallbacks':True,'num_retries':0}
                if structured and not plain:
                    schema=schema_for(system) if route in (PRIMARY,FAST) else None
                    params['response_format']={'type':'json_schema','json_schema':{'name':'tbm_result','strict':True,'schema':schema}} if schema else {'type':'json_object'}
                remaining=min(per_attempt,deadline-time.monotonic())
                if remaining<=0:raise TimeoutError('Исчерпан бюджет времени модели')
                state['attempts']+=1
                response=await asyncio.wait_for(client.chat.completions.create(**params),timeout=remaining)
            received=True
            choice=response.choices[0]; content=choice.message.content or ''; reason=choice.finish_reason; usage=getattr(response,'usage',None)
            pt=getattr(usage,'prompt_tokens',None);ct=getattr(usage,'completion_tokens',None)
            if type(pt) is int and pt>=0:state['prompt_tokens']+=pt
            if type(ct) is int and ct>=0:state['completion_tokens']+=ct
            model=re.sub(r'[^A-Za-z0-9._:/-]','?',str(getattr(response,'model','unknown')))[:160]
            log.info('TBM completion route=%s model=%s finish=%s output_chars=%s prompt_tokens=%s completion_tokens=%s elapsed=%.2fs',route,model,reason,len(content),pt,ct,time.monotonic()-started)
            if reason not in ('stop',None) or not content.strip():raise ValueError('Ответ модели пуст или не завершён')
            if structured:content=json.dumps(parse_object(content),ensure_ascii=False)
            state['bad_outputs'].pop(route,None)
            return content
        except Exception as e:
            last_error=e;status=getattr(e,'status_code',None);kind=type(e).__name__
            elapsed=time.monotonic()-started
            log.warning('TBM completion attempt=%s route=%s status=%s type=%s finish=%s input_chars=%s structured=%s elapsed=%.2fs',i+1,route,status,kind,reason,len(text),structured,elapsed)
            timeouts={'APIConnectionError','APITimeoutError','ReadTimeout','ConnectError','TimeoutError'}
            # Respect short upstream retry windows before using another route.
            if status==429:
                delay=retry_delay(e)
                if delay is not None and delay<=20 and not waited and i+1<max_attempts and deadline-time.monotonic()>delay+1:
                    waited=True;await asyncio.sleep(delay+0.6);continue
                blocked.add(route)
                if analytics:
                    retry_at[route]=time.monotonic()+max(1.0,delay+0.6 if delay is not None else 60.0)
                    other=analytics_route()
                    if other is not None:route=other;plain=False;state['preferred']=other
                    # No available route: next attempt may reopen a short cooldown.
                    continue
                other=next((r for r in (FAST,PRIMARY,RESERVE) if r not in blocked and (r!=RESERVE or reserve)),None)
                if other is None:break
                route=other;state['preferred']=other;continue
            if status==400 and structured and not plain and i+1<max_attempts:
                plain=True;continue
            # Authentication/quota/timeout failures are unlikely to resolve in this job.
            if status in (401,402,403,404,429) or kind in timeouts:
                blocked.add(route)
                if analytics:retry_at.pop(route,None)
            elif received and isinstance(e,(ValueError,IndexError)):
                state['bad_outputs'][route]=state['bad_outputs'].get(route,0)+1
                if state['bad_outputs'][route]>=2:blocked.add(route)
            transient=status in (400,401,402,403,404,408,429,500,502,503,504) or kind in timeouts
            if not (transient or isinstance(e,(ValueError,IndexError))):raise
            # A quick but truncated nonempty response usually needs more output tokens,
            # not a slow second provider. Retry once with a larger budget.
            if reason=='length' and content.strip() and route==PRIMARY and route not in blocked and not increased and elapsed<8 and not extraction:
                increased=True
            elif analytics:
                if reason=='length' and route not in blocked and not increased:
                    increased=True
                else:
                    other=analytics_route(exclude=route)
                    if other is not None:route=other;plain=False
                    elif route in blocked:break
                    increased=True
            else:
                other=RESERVE if route in (PRIMARY,FAST) and reserve else (PRIMARY if route==FAST else FAST if route==RESERVE else RESERVE)
                if other not in blocked and (other!=RESERVE or reserve):route=other
                elif route in blocked:break
                increased=True
            if i+1<max_attempts:await asyncio.sleep(0.25)
    if last_error is not None:raise last_error
    raise ValueError('В этом задании все настроенные маршруты ИИ временно недоступны')

def readable_text(text):
    # Render Markdown tables as labeled lists instead of broken pipe columns.
    text=re.sub(r'(?m)^#{1,6}\s+','',text).replace('**','').replace('```','').replace('<br>','\n').replace('<br/>','\n')
    lines=text.splitlines(); out=[]; headers=None
    for line in lines:
        if line.strip().startswith('|') and line.strip().endswith('|'):
            vals=[x.strip() for x in line.strip().strip('|').split('|')]
            if all(re.fullmatch(r'[:\- ]+',x) for x in vals):continue
            if headers is None:headers=vals;continue
            if len(vals)==len(headers):out.append(' • '.join(f'{k}: {v}' for k,v in zip(headers,vals)));continue
        if headers is not None:headers=None
        out.append(line)
    if headers and not out:out.append(' • '.join(headers))
    return '\n'.join(out)
