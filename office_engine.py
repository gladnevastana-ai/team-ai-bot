"""Bounded Office processing, no execution of model-generated code."""
import csv, io, json, zipfile, re
from pathlib import Path
MAX_FILE=5*1024*1024
EXTS={'.xlsx','.csv','.docx','.pptx','.pdf','.txt'}
def validate(path):
    p=Path(path); ext=p.suffix.lower()
    if ext not in EXTS or p.stat().st_size>MAX_FILE: raise ValueError('Неподдерживаемый формат или файл больше 5 МБ')
    if ext in {'.xlsx','.docx','.pptx'}:
        with zipfile.ZipFile(p) as z:
            entries=z.infolist()
            if len(entries)>1500 or sum(x.file_size for x in entries)>30*1024*1024: raise ValueError('Слишком большой распакованный документ')
            if any('vbaproject' in x.filename.lower() or x.flag_bits&1 for x in entries): raise ValueError('Макросы и зашифрованные файлы запрещены')
            if any('externallinks/' in x.filename.lower() or '/embeddings/' in x.filename.lower() for x in entries): raise ValueError('Внешние связи и встроенные объекты не поддерживаются')
    return ext

def extract(path):
    ext=validate(path); out=[]
    if ext=='.xlsx':
        from openpyxl import load_workbook
        w=load_workbook(path,read_only=True,data_only=False,keep_links=False)
        try:
            for s in w.worksheets[:20]:
                s.reset_dimensions()
                out.append('Лист: '+s.title)
                from tbm_agents import formula_values
                cells={}
                for row in s.iter_rows(max_row=2000,max_col=80):
                    for c in row:
                        if c.value is not None: cells[c.coordinate]=(c.value,c.data_type)
                calculated=formula_values(cells)
                from openpyxl.utils import get_column_letter
                for i in sorted({int(re.search(r"[0-9]+$",a).group()) for a in cells}):
                    vals=[]
                    for j in range(1,81):
                        addr=f"{get_column_letter(j)}{i}"
                        v,kind=cells.get(addr,(None,None))
                        if kind=="f":
                            r=calculated[addr]
                            v=f"{v} [формула Excel; расчёт TBM: {r if r is not None else 'не поддерживается'}]"
                        vals.append(v)
                    while vals and vals[-1] is None: vals.pop()
                    if not vals or all(v is None for v in vals): continue
                    out.append(str(i)+': '+ ' | '.join('' if v is None else str(v)[:300] for v in vals))
                    if sum(map(len,out))>144000: break
                if sum(map(len,out))>144000: break
            out.append('Ограничение выборки: до 20 листов, 2000 строк и 80 столбцов на лист; до 144000 символов. Формулы Excel отмечены отдельно; поддерживаемые вычислены TBM, не кэш Excel.')
        finally:w.close()
    elif ext=='.docx':
        from docx import Document
        d=Document(path); out=[p.text for p in d.paragraphs[:500]]
        for t in d.tables[:20]:
            out.extend(' | '.join(c.text for c in r.cells) for r in t.rows[:100])
    elif ext=='.pptx':
        from pptx import Presentation
        for i,s in enumerate(Presentation(path).slides):
            if i>=40:break
            out.append(f'Слайд {i+1}')
            out.extend(sh.text for sh in s.shapes if sh.has_text_frame)
    elif ext=='.pdf':
        from pypdf import PdfReader
        r=PdfReader(path)
        if r.is_encrypted:raise ValueError('PDF защищён паролем')
        out=[f'Страница {i+1}: '+(p.extract_text() or '[Нет текстового слоя; нужен OCR]') for i,p in enumerate(r.pages[:60])]
        out.append(f'Прочитано не более 60 из {len(r.pages)} страниц.')
    else:
        return Path(path).read_bytes()[:144000].decode('utf-8-sig',errors='replace')[:18000]
    text='\n'.join(out)
    return (text[:143500]+'\n[Выборка ограничена 144000 символами; непрочитанные данные не проверены.]' if len(text)>143500 else text) or 'Текст не извлечён; OCR не поддерживается.'

def scalar(v, formulas=False):
    if v is None or type(v) in (bool,int,float):return v
    if not isinstance(v,str) or len(v)>4000:raise ValueError('Некорректное значение ячейки')
    if v.startswith(('=','+','-','@')):
        if formulas and v.startswith('='):
            if not re.fullmatch(r'=[A-Za-z0-9_.$,:()+*/%^<>= -]{1,250}',v) or re.search(r'\b(WEBSERVICE|HYPERLINK|RTD|DDE|INDIRECT|CALL|REGISTER|IMAGE|IMPORT\w*)\s*\(',v,re.I):raise ValueError('Недопустимая формула')
            funcs=re.findall(r'([A-Za-z_][A-Za-z0-9_.]*)\s*\(',v)
            if any(f.upper() not in {'SUM','AVERAGE','MIN','MAX','COUNT','COUNTA','IF','ROUND','SUMIF','COUNTIF','ABS','AND','OR','IFERROR','ROUNDUP','ROUNDDOWN'} for f in funcs):raise ValueError('Функция Excel не поддерживается')
            return v
        return "'"+v
    return v

def rows(value):
    if not isinstance(value,list) or len(value)>500:raise ValueError('Максимум 500 строк')
    if any(not isinstance(r,list) or len(r)>40 for r in value):raise ValueError('Максимум 40 столбцов')
    return value

def check_xlsx_result(path,task):
    from openpyxl import load_workbook
    w=load_workbook(path,data_only=False)
    try:
        count=0; formulas=0; charts=0
        for sheet in w:
            count+=sum(any(c.value is not None and str(c.value).strip() for c in row) for row in sheet.iter_rows(min_row=2))
            formulas+=sum(c.data_type=='f' for row in sheet for c in row)
            charts+=len(sheet._charts)
        t=task.casefold()
        minimum=1
        m=re.search(r'(?:из\s+)?(\d{1,3}|двух|тр[её]х|четыр[её]х|пяти|шести|семи|восьми|девяти|десяти)\s+(?:грузоперевозчик\w*|перевозчик\w*|строк\w*|запис\w*|товар\w*|компани\w*)',t)
        if m:
            v=m.group(1); minimum=int(v) if v.isdigit() else {'двух':2,'трех':3,'трёх':3,'четырех':4,'четырёх':4,'пяти':5,'шести':6,'семи':7,'восьми':8,'девяти':9,'десяти':10}[v]
        if count<minimum:raise ValueError(f'Нужно минимум {minimum} заполненных строк данных, получено {count}; заголовки не считаются')
        if re.search(r'формул',t) and not re.search(r'без\s+формул',t) and not formulas:raise ValueError('В результате отсутствуют запрошенные формулы Excel')
        if re.search(r'диаграмм|график',t) and not re.search(r'без\s+(?:диаграмм|график)',t) and not charts:raise ValueError('В результате отсутствует запрошенная диаграмма')
        return count,formulas,charts
    finally:w.close()

def build(ext,plan,target,source=None):
    if not isinstance(plan,dict):raise ValueError('Некорректный план')
    if source and validate(source)!=ext:raise ValueError('Формат исходника не совпадает')
    if ext=='.xlsx':
        from openpyxl import Workbook,load_workbook
        from openpyxl.styles import Font,PatternFill,Alignment,Border,Side
        from openpyxl.chart import BarChart,LineChart,Reference
        w=load_workbook(source,keep_links=False) if source else Workbook()
        if source and (len(w.worksheets)>20 or sum(s.max_row*s.max_column for s in w.worksheets)>100000):raise ValueError('Таблица слишком велика для редактирования')
        if not source:
            sheets=plan.get('sheets',[])
            if not isinstance(sheets,list) or not 1<=len(sheets)<=(11 if plan.get("research_report") is True else 10):raise ValueError('Нужно от 1 до 10 листов')
            w.remove(w.active)
            for item in sheets:
                s=w.create_sheet(str(item['name'])[:31]); rr=rows(item['rows'])
                for row in rr:s.append([scalar(v,True) for v in row])
                if rr:
                    for c in s[1]:c.font=Font(bold=True,color='FFFFFF');c.fill=PatternFill('solid',fgColor='24476A')
                    s.freeze_panes='A2';s.auto_filter.ref=s.dimensions
                    s.sheet_view.showGridLines=False
                    s.row_dimensions[1].height=32
                    for c in s[1]:c.alignment=Alignment(wrap_text=True,vertical='center')
                    for row in s.iter_rows(min_row=2):
                        for c in row:
                            c.alignment=Alignment(vertical='center')
                            if c.row%2==0:c.fill=PatternFill('solid',fgColor='EEF4FA')
                            if c.data_type=='f' or isinstance(c.value,float):c.number_format='#,##0.00'
                    s.print_title_rows='1:1'
                    for col in s.columns:s.column_dimensions[col[0].column_letter].width=min(45,max(12,max(len(str(c.value or '')) for c in col)+2))
        edits=plan.get('edits',[])
        if not isinstance(edits,list) or len(edits)>500:raise ValueError('Максимум 500 изменений')
        for e in edits:
            s=w[e['sheet']]; cell=e['cell'].upper()
            if not re.fullmatch(r'[A-Z]{1,2}[1-9][0-9]{0,3}',cell):raise ValueError('Адрес вне диапазона')
            s[cell]=scalar(e['value'],True)
        charts=plan.get('charts',[])
        if not isinstance(charts,list) or len(charts)>5:raise ValueError('Максимум 5 диаграмм')
        for c in charts:
            s=w[c['sheet']]; end=int(c['end_row']); col=int(c.get('value_col',2))
            if not 2<=end<=500 or not 2<=col<=40 or c.get('type') not in ('bar','line'):raise ValueError('Некорректная диаграмма')
            ch=BarChart() if c['type']=='bar' else LineChart();ch.title=str(c.get('title','Диаграмма'))[:100];ch.add_data(Reference(s,min_col=col,min_row=1,max_row=end),titles_from_data=True);ch.set_categories(Reference(s,min_col=1,min_row=2,max_row=end));ch.width=20;ch.height=11;ch.style=10; s.add_chart(ch, __import__('openpyxl').utils.get_column_letter(max(8,s.max_column+2))+str(2+24*len(s._charts)))
        if plan.get('research_report') is True and not source:
            from urllib.parse import urlsplit
            from openpyxl.utils import get_column_letter
            for sh in w.worksheets:
                for rr in sh.iter_rows():
                    for c in rr:
                        if isinstance(c.value,str) and c.value.startswith(('http://','https://')):
                            try:
                                u=urlsplit(c.value)
                                if u.hostname and not u.username and not u.password and not any(x.isspace() or ord(x)<32 for x in c.value):
                                    c.hyperlink=c.value;c.font=Font(color='0563C1',underline='single')
                            except ValueError:pass
                        if isinstance(c.value,str) and len(c.value)>35:
                            c.alignment=Alignment(wrap_text=True,vertical='top')
                    if rr[0].row>1:
                        # Keep evidence readable without creating enormous rows.
                        longest=max((len(str(c.value or '')) for c in rr),default=0)
                        sh.row_dimensions[rr[0].row].height=min(105,max(20,15*((longest+44)//45)))
                if sh.title=='Сводный анализ':
                    sh.auto_filter.ref=None;sh.freeze_panes='A2'
                    for chart in sh._charts:chart.anchor='D2';chart.width=16;chart.height=8
                    for col,width in {'A':58,'B':70,'C':15,'D':15,'E':15,'F':15,'G':15}.items():sh.column_dimensions[col].width=width
                    for r in sh.iter_rows():
                        if r[0].value in ('Показатель','Характеристика'):
                            for c in r:c.fill=PatternFill('solid',fgColor='24476A');c.font=Font(bold=True,color='FFFFFF')
                elif sh.title=='Рекомендации':
                    for col,width in {'A':26,'B':36,'C':45,'D':48,'E':42}.items():sh.column_dimensions[col].width=width
                elif sh.title in ('Сравнительная таблица','Подходящие предложения','Требуется уточнение','Не соответствует','Повторные сведения'):
                    for i,width in enumerate([32,36,22,22,34,32,12,42,55,34,45],1):sh.column_dimensions[get_column_letter(i)].width=width
                    for row in sh.iter_rows(min_row=2):
                        if len(row)<6:continue
                        c=row[5];v=str(c.value or '')
                        if v.startswith('Совпадение'):c.fill=PatternFill('solid',fgColor='E2F0D9');c.font=Font(color='285A32',bold=True)
                        elif v.startswith('Не соответствует'):c.fill=PatternFill('solid',fgColor='FCE4D6');c.font=Font(color='9C2828',bold=True)
                        elif v.startswith('Требуется'):c.fill=PatternFill('solid',fgColor='FFF2CC');c.font=Font(color='805B16',bold=True)
                elif sh.title in ('Источники','Карточки источников'):
                    for i,width in enumerate([10,42,48,70,38,70,70],1):sh.column_dimensions[get_column_letter(i)].width=width
                elif sh.title=='Качество исследования':
                    sh.column_dimensions['A'].width=52;sh.column_dimensions['B'].width=85
        w.save(target);w.close()
    elif ext=='.docx':
        from docx import Document
        d=Document(source) if source else Document()
        if not source:d.add_heading(str(plan.get('title','Документ'))[:200],0)
        for e in plan.get('replacements',[])[:100]:
            i=int(e['index']); d.paragraphs[i].text=str(e['text'])[:4000]
        for p in plan.get('paragraphs',[])[:200]:d.add_paragraph(str(p)[:4000])
        d.save(target)
    elif ext=='.pptx':
        from pptx import Presentation
        p=Presentation(source) if source else Presentation()
        for s in plan.get('slides',[])[:20]:
            slide=p.slides.add_slide(p.slide_layouts[1]);slide.shapes.title.text=str(s['title'])[:200];slide.placeholders[1].text='\n'.join(str(x)[:500] for x in s.get('bullets',[])[:8])
        p.save(target)
    elif ext=='.csv':
        with open(target,'w',encoding='utf-8-sig',newline='') as f:csv.writer(f,delimiter=';').writerows([[scalar(v) for v in r] for r in rows(plan['rows'])])
    elif ext=='.pdf':
        from reportlab.platypus import SimpleDocTemplate,Paragraph,Spacer
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from xml.sax.saxutils import escape
        pdfmetrics.registerFont(TTFont('TBMDejaVu','/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'))
        st=getSampleStyleSheet()['Normal'];st.fontName='TBMDejaVu';st.fontSize=11;st.leading=15
        SimpleDocTemplate(str(target)).build([Paragraph(escape(str(x)[:4000]),st) for x in [plan.get('title','Отчёт'),*plan.get('paragraphs',[])[:200]]])
    else:raise ValueError('Формат создания не поддерживается')
    if Path(target).stat().st_size>8*1024*1024:raise ValueError('Результат больше 8 МБ')
