"""Bounded provider response parsing and explicit, secret-free diagnostics."""
import json, re, logging, os, time
from types import SimpleNamespace
import httpx
log=logging.getLogger('tbm.provider282')
MAX_RESPONSE=2_000_000

class ProviderReplyError(ValueError):
    def __init__(self,phase,status=None,headers=None):
        super().__init__(phase);self.phase=phase;self.status_code=status
        self.response=SimpleNamespace(headers=headers or {})

def object_reply(raw,parser,system='',profile='standard'):
    """Repair only bounded JSON encoding/Markdown wrappers, never fabricate facts.

    Invalid rows still go through existing field/evidence validators. No arbitrary
    substring extraction, eval, or loose JSON repair.
    """
    if not isinstance(raw,str) or len(raw)>MAX_RESPONSE:raise ValueError('response_size_or_type')
    value=raw.strip()
    if value.startswith('\ufeff'):value=value[1:].strip()
    if value.startswith('<think>'):
        m=re.fullmatch(r'<think>.*?</think>\s*(.+)',value,re.S)
        if m:value=m[1].strip()
    if value.startswith('```'):
        m=re.fullmatch(r'```(?:json)?\s*\n?(.*?)\s*```',value,re.I|re.S)
        if m:value=m[1].strip()
    if value.startswith('"'):
        decoded=json.loads(value)
        if not isinstance(decoded,str):raise ValueError('response_encoding')
        value=decoded.strip()
    obj=parser(value)
    if not isinstance(obj,dict):raise ValueError('response_object')
    key='checks' if profile=='verify' and ('"checks"' in system or 'checks' in obj) else 'rows' if profile in ('analytics','extract') else None
    if key is not None:
        items=obj.get(key)
        if not isinstance(items,list) or len(items)>128:raise ValueError('response_'+key)
        repaired=[];valid_count=0
        for item in items:
            if isinstance(item,str) and len(item)<=16_000:
                try:item=json.loads(item)
                except (ValueError,TypeError):pass
            if isinstance(item,dict) and isinstance(item.get('id'),str) and re.fullmatch(r'[1-9][0-9]{0,2}',item['id']):
                item={**item,'id':int(item['id'])}
            repaired.append(item)
            if not isinstance(item,dict):continue
            # Extraction may recover a missing ID only against actual batch evidence.
            # Do not repair boolean IDs or weaken the verifier's required integer ID.
            if type(item.get('id')) is not int or item['id']<1:
                if key=='rows' and item.get('id') is None and isinstance(item.get('name'),str) and item['name'].strip() and isinstance(item.get('quote'),str) and item['quote'].strip():valid_count+=1
                continue
            if key=='checks' and (item.get('verdict') not in ('relevant','uncertain','irrelevant') or not isinstance(item.get('quote'),str)):continue
            if key=='rows' and not isinstance(item.get('name'),str):continue
            valid_count+=1
        if items and not valid_count:raise ValueError('response_items')
        obj=dict(obj);obj[key]=repaired
    return obj

def envelope(raw,status,content_type,headers=None):
    if not 200<=status<300:raise ProviderReplyError('http_status',status,headers)
    if len(raw)>MAX_RESPONSE:raise ProviderReplyError('http_body_too_large',status)
    try:obj=json.loads(raw)
    except (ValueError,UnicodeError):raise ProviderReplyError('http_body_not_json',status) from None
    if not isinstance(obj,dict) or obj.get('error'):raise ProviderReplyError('http_error_envelope',status)
    choices=obj.get('choices')
    if not isinstance(choices,list) or not choices or not isinstance(choices[0],dict):raise ProviderReplyError('http_missing_choices',status)
    choice=choices[0]; message=choice.get('message')
    if not isinstance(message,dict) or not isinstance(message.get('content'),str):raise ProviderReplyError('http_missing_text',status)
    usage=obj.get('usage');usage=usage if isinstance(usage,dict) else {}
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=message['content']),finish_reason=choice.get('finish_reason'))],usage=SimpleNamespace(**{k:usage.get(k) for k in ('prompt_tokens','completion_tokens','total_tokens')}))

async def pollinations(params,key,timeout,transport=None):
    # Fixed trusted endpoint, no redirects and no response bodies in logs.
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout,connect=min(timeout,5)),follow_redirects=False,transport=transport) as c:
        async with c.stream('POST','https://gen.pollinations.ai/v1/chat/completions',headers={'Authorization':'Bearer '+key,'Accept':'application/json'},json={**params,'stream':False}) as r:
            ct=r.headers.get('content-type','').split(';',1)[0].lower()
            ct=ct if re.fullmatch(r'[a-z0-9.+/-]{1,80}',ct) else 'unknown'
            if not 200<=r.status_code<300:
                log.warning('TBM282 HTTP route=pollinations-text status=%d type=%s',r.status_code,ct)
                raise ProviderReplyError('http_status',r.status_code,r.headers)
            data=bytearray()
            async for chunk in r.aiter_bytes():
                if len(data)+len(chunk)>MAX_RESPONSE:raise ProviderReplyError('http_body_too_large',r.status_code)
                data.extend(chunk)
            log.info('TBM282 HTTP route=pollinations-text status=%d type=%s bytes=%d',r.status_code,ct,len(data))
            return envelope(data,r.status_code,ct,r.headers)

async def gemini_models(key,transport=None):
    """Read-only discovery, no inference. List availability is not a free-tier guarantee."""
    out=set();token=None
    async with httpx.AsyncClient(timeout=httpx.Timeout(8,connect=4),follow_redirects=False,transport=transport) as c:
        for _ in range(3):
            params={'pageSize':100}
            if token:params['pageToken']=token
            r=await c.get('https://generativelanguage.googleapis.com/v1beta/models',headers={'x-goog-api-key':key},params=params)
            if r.status_code!=200:raise ProviderReplyError('model_discovery',r.status_code,r.headers)
            obj=r.json()
            if not isinstance(obj,dict):raise ValueError('model_list')
            for model in obj.get('models',[])[:100]:
                if not isinstance(model,dict):continue
                name=model.get('name','').removeprefix('models/') if isinstance(model.get('name'),str) else ''
                if re.fullmatch(r'gemini-[a-zA-Z0-9.-]{1,90}',name) and 'generateContent' in model.get('supportedGenerationMethods',[]):out.add(name)
            token=obj.get('nextPageToken')
            if not isinstance(token,str) or not token:break
    return sorted(out)

_GEMINI_CACHE={}
async def choose_gemini(key,configured,allowed):
    """Only administrator-confirmed model IDs are eligible for auto-selection."""
    if not allowed:return configured
    # Cache contains model IDs only; never credentials. The process has one configured key.
    now=time.monotonic();cached=_GEMINI_CACHE.get('models')
    if not cached or now-cached[0]>900:
        available=await gemini_models(key);_GEMINI_CACHE['models']=(now,available)
    else:available=cached[1]
    return next((x for x in allowed if x in available),None)


def failed_generation(exc):
    """Recover explicitly identified Groq schema failures only; never log their contents."""
    if getattr(exc,'status_code',None)!=400:return None
    body=getattr(exc,'body',None)
    if not isinstance(body,dict):return None
    candidates=[body]
    if isinstance(body.get('error'),dict):candidates.append(body['error'])
    for item in list(candidates):
        msg=item.get('message')
        if not isinstance(msg,str) or len(msg)>MAX_RESPONSE:continue
        marker='GroqException - '
        pos=msg.find(marker)
        if pos>=0:
            try:nested,_=json.JSONDecoder().raw_decode(msg[pos+len(marker):].lstrip())
            except (ValueError,TypeError):continue
            if isinstance(nested,dict) and isinstance(nested.get('error'),dict):candidates.append(nested['error'])
    for item in candidates:
        value=item.get('failed_generation')
        if item.get('code')=='json_validate_failed' and isinstance(value,str) and 0<len(value)<=MAX_RESPONSE:return value
    return None
