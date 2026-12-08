"""Bounded Cloudflare image generation/editing; never substitutes generation for editing."""
import asyncio, base64, io, logging, os, re, warnings
from collections import Counter
from datetime import datetime, timezone
import httpx
from PIL import Image, ImageOps

log = logging.getLogger('tbm.image')
MODELS = ('flux-2-klein-9b', 'flux-2-klein-4b', 'flux-1-schnell')
MAX_BYTES = 8*1024*1024
_lock = asyncio.Lock()
_counts = Counter()
_day = None


def prepare_reference(data):
    if len(data)>MAX_BYTES: raise ValueError('Фото больше 8 МБ')
    with warnings.catch_warnings():
        warnings.simplefilter('error', Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(data)) as im:
            if im.format not in ('JPEG','PNG','WEBP') or im.width*im.height>16_000_000:
                raise ValueError('Допустимы JPEG, PNG, WebP до 16 мегапикселей')
            im=ImageOps.exif_transpose(im).convert('RGB')
            im.thumbnail((512,512))
            b=io.BytesIO(); im.save(b,format='PNG'); return b.getvalue()


def decode_image(response):
    if len(response.content)>12*1024*1024: raise ValueError('Слишком большой ответ генератора')
    data=base64.b64decode(response.json()['result']['image'],validate=True)
    if len(data)>MAX_BYTES: raise ValueError('Слишком большой результат')
    with warnings.catch_warnings():
        warnings.simplefilter('error', Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(data)) as im:
            if im.format not in ('JPEG','PNG','WEBP') or im.width*im.height>4_000_000: raise ValueError('Неверное изображение')
            im.verify()
    return data


def model_chain(edit=False):
    return MODELS[:2] if edit else MODELS


async def reserve_attempt():
    global _day
    async with _lock:
        day=datetime.now(timezone.utc).date()
        if _day!=day: _counts.clear(); _day=day
        limit=max(1,min(30,int(os.getenv('TBM_IMAGE_DAILY_ATTEMPTS','8'))))
        if _counts['attempts']>=limit: raise ValueError('Локальный дневной лимит попыток изображений исчерпан (UTC)')
        _counts['attempts']+=1


def usage():
    return _counts['attempts'] if _day==datetime.now(timezone.utc).date() else 0


async def render_image(prompt, reference=None, transport=None):
    key=os.getenv('CLOUDFLARE_API_TOKEN'); account=os.getenv('CLOUDFLARE_ACCOUNT_ID','')
    if not key or not re.fullmatch(r'[a-fA-F0-9]{32}',account): raise ValueError('Настройте Cloudflare в Render')
    if not prompt.strip(): raise ValueError('Пустое описание')
    if reference is not None: reference=await asyncio.to_thread(prepare_reference,reference)
    async with httpx.AsyncClient(timeout=httpx.Timeout(70,connect=5),transport=transport) as c:
        for model in model_chain(reference is not None):
            await reserve_attempt()
            url=f'https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/@cf/black-forest-labs/{model}'
            headers={'Authorization':'Bearer '+key}
            if model=='flux-1-schnell': kwargs={'json':{'prompt':prompt[:2000],'steps':8}}
            else:
                parts={'prompt':(None,prompt[:2000]),'width':(None,'1024'),'height':(None,'768')}
                if reference is not None: parts['input_image_0']=('reference.png',reference,'image/png')
                kwargs={'files':parts}
            try:
                r=await c.post(url,headers=headers,**kwargs)
            except httpx.RequestError as e:
                log.warning('image model=%s transport=%s',model,type(e).__name__); continue
            log.info('image model=%s status=%s',model,r.status_code)
            if r.status_code in (401,403,429): raise ValueError('Cloudflare отказал в доступе или исчерпал лимит. Проверьте аккаунт и квоту.')
            if r.status_code in (400,404,408,422,500,502,503,504): continue
            r.raise_for_status()
            try: return await asyncio.to_thread(decode_image,r),model
            except (ValueError,KeyError,TypeError,OSError): continue
    raise ValueError('Модели Cloudflare не вернули корректное изображение')
