"""Conservative deterministic tool dispatch; no additional LLM call for ordinary chat."""
import re

FORMATS = {
    'xlsx': r'\b(?:xlsx|excel|эксель|таблиц\w*)\b',
    'docx': r'\b(?:docx|word|ворд)\b',
    'pptx': r'\b(?:pptx|powerpoint|презентаци\w*)\b',
    'pdf': r'\bpdf\b',
    'csv': r'\bcsv\b',
}
CREATE = r'\b(?:создай|сделай|подготовь|сформируй|сгенерируй|выгрузи|оформи|составь|сохрани)\b'
EDIT = r'^(?:пожалуйста[, ]+)?(?:измени|исправь|отредактируй|замени|добавь|удали|увеличь|уменьши|обнови|пересчитай|заполни)\b'

def route(text):
    t=text.strip().casefold()
    if not t or t.startswith('/') or re.match(r'^(?:как|почему|что|можно ли|объясни|расскажи)\b',t):return None
    if re.match(r'^(?:отредактируй|измени|улучши)\s+(?:фото|изображение|картинку)\b',t):return 'photo_edit'
    if re.search(r'\b(?:найди|поищи|поиск)\b',t) and re.search(CREATE,t):
        outputs=[k for k in ('xlsx','docx','pdf') if re.search(FORMATS[k],t)]
        if len(outputs)==1:return 'research'+outputs[0]
    if re.search(CREATE,t) and re.search(r'\b(?:zip|зип)\b',t) and re.search(r'\b(?:проект\w*|приложени\w*|программу)\b',t):return 'project'
    if re.search(r'\b(?:код|скрипт|макрос|программу)\b',t) and not re.search(r'\b(?:файл|таблицу|презентацию|документ)\b',t):return None
    if re.search(CREATE,t):
        formats=[k for k,p in FORMATS.items() if re.search(p,t)]
        # Multiple output formats need an explicit command rather than a silent guess.
        if len(formats)>1:return 'clarify'
        if formats:return formats[0]
        if re.search(r'\b(?:фото\w*|изображени\w*|картинк\w*|иллюстраци\w*)\b',t):return 'image'
    if re.match(r'^(?:нарисуй|сгенерируй изображение)\b',t):return 'image'
    if re.match(r'^(?:найди|поищи|проверь в интернете|выполни поиск|подбери актуальн\w*)\b',t):return 'search'
    return None

def edit_caption(text):
    return bool(re.search(EDIT,text.strip(),re.I)) and not re.search(r'\b(?:ошибки|ошибок)\b',text,re.I) if not re.match(r'^\s*(?:исправь|отредактируй)\b',text,re.I) else True
