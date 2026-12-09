"""Bounded retries for tool calls; no user content or secrets in diagnostics."""
import asyncio, json, logging, re, time, os
from contextvars import ContextVar
log=logging.getLogger('tbm.retry')
# A job-local circuit breaker: never keep trying a timed-out/rate-limited
# provider during the same multi-stage task. Other jobs are not affected.
JOB_STATE=ContextVar('tbm_retry_job',default=None)
PRIMARY='tbm-tool-quality'
RESERVE='openrouter-reserve'


def begin_job():
    return JOB_STATE.set({'blocked':set(),'bad_outputs':{},'attempts':0,'prompt_tokens':0,'completion_tokens':0})


def end_job(token):
    state=JOB_STATE.get()
    if state is not None:
        log.info('TBM job API attempts=%d prompt_tokens_known=%d completion_tokens_known=%d blocked_routes=%s',state['attempts'],state['prompt_tokens'],state['completion_tokens'],','.join(sorted(state['blocked'])) or 'none')
    JOB_STATE.reset(token)


async def tool_completion(make_client,text,system,structured,parse_object,profile='standard'):
    reserve=bool(os.getenv('OPENROUTER_API_KEY'))
    # Compact extraction has a tighter per-batch budget than code/document generation.
    extraction=profile=='extract'
    max_attempts=(2 if reserve else 1) if extraction else (3 if reserve else 2)
    per_attempt=18 if extraction else 30
    deadline=time.monotonic()+(35 if extraction else 70)
    state=JOB_STATE.get()
    if state is None:state={'blocked':set(),'bad_outputs':{},'attempts':0,'prompt_tokens':0,'completion_tokens':0}
    blocked=state['blocked']; route=PRIMARY; last_error=None; increased=False
    for i in range(max_attempts):
        if route in blocked:
            route=RESERVE if route==PRIMARY else PRIMARY
        if route in blocked or (route==RESERVE and not reserve):break
        reason='unknown'; content=''; usage=None; received=False; started=time.monotonic()
        try:
            async with make_client() as client:
                params={'model':route,'messages':[{'role':'system','content':system+(' Ответ только JSON.' if structured else '')},{'role':'user','content':text}]}
                params['max_tokens']=(3000 if increased or i else 2200) if extraction else ((6500 if structured else 4000) if increased or i else (4500 if structured else 3000))
                if route==PRIMARY:params['reasoning_effort']='low'
                # Explicit tool aliases have no configured proxy fallback. This override also
                # protects against future default-fallback configuration changes.
                params['extra_body']={'disable_fallbacks':True,'num_retries':0}
                if structured:params['response_format']={'type':'json_object'}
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
            # Authentication/quota/timeout failures are unlikely to resolve in this job.
            if status in (401,402,403,404,429) or kind in timeouts:
                blocked.add(route)
            elif received and isinstance(e,(ValueError,IndexError)):
                state['bad_outputs'][route]=state['bad_outputs'].get(route,0)+1
                if state['bad_outputs'][route]>=2:blocked.add(route)
            transient=status in (400,401,402,403,404,408,429,500,502,503,504) or kind in timeouts
            if not (transient or isinstance(e,(ValueError,IndexError))):raise
            # A quick but truncated nonempty response usually needs more output tokens,
            # not a slow second provider. Retry once with a larger budget.
            if reason=='length' and content.strip() and route==PRIMARY and route not in blocked and not increased and elapsed<8 and not extraction:
                increased=True
            else:
                other=RESERVE if route==PRIMARY else PRIMARY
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
