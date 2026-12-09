"""Bounded retries for tool calls; no user content or secrets in diagnostics."""
import asyncio, json, logging, re
log=logging.getLogger('tbm.retry')

async def tool_completion(make_client,text,system,structured,parse_object):
    routes=['tbm-quality','openrouter-reserve','tbm-quality'] if __import__('os').getenv('OPENROUTER_API_KEY') else ['tbm-quality','tbm-quality']
    for i,route in enumerate(routes):
        reason='unknown'; content=''; usage=None
        try:
            async with make_client() as client:
                params={'model':route,'messages':[{'role':'system','content':system+(' Ответ только JSON.' if structured else '')},{'role':'user','content':text}], 'max_tokens':(3600 if structured else 1800) if i==0 else (6500 if structured else 4000)}
                if route=='tbm-quality':params['reasoning_effort']='low'
                if structured:params['response_format']={'type':'json_object'}
                response=await client.chat.completions.create(**params)
            choice=response.choices[0]; content=choice.message.content or ''; reason=choice.finish_reason; usage=getattr(response,'usage',None)
            log.info('TBM completion route=%s finish=%s output_chars=%s prompt_tokens=%s completion_tokens=%s',route,reason,len(content),getattr(usage,'prompt_tokens',None),getattr(usage,'completion_tokens',None))
            if reason=='length' or not content.strip():raise ValueError('Ответ модели пуст или обрезан')
            if structured:return json.dumps(parse_object(content),ensure_ascii=False)
            return content
        except Exception as e:
            status=getattr(e,'status_code',None)
            log.warning('TBM completion attempt=%s route=%s status=%s type=%s finish=%s input_chars=%s structured=%s',i+1,route,status,type(e).__name__,reason,len(text),structured)
            transient=status in (400,403,404,408,429,500,502,503,504) or type(e).__name__ in {'APIConnectionError','APITimeoutError','ReadTimeout','ConnectError'}
            if i==len(routes)-1 or not (transient or isinstance(e,(ValueError,IndexError))):raise
            await asyncio.sleep(2)
    raise AssertionError('unreachable')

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
