import unittest, tempfile, zipfile, json, asyncio
from pathlib import Path
from tbm_tools import audit_zip,project_zip,summarize_chunks
from tbm_ultimate import route
from office_engine import build,extract
from openpyxl import load_workbook
class ToolsTests(unittest.TestCase):
    def test_project(self):
        b=project_zip({'files':[{'path':'src/main.py','content':'print(2+2)'},{'path':'README.md','content':'Run Python'}]})
        with zipfile.ZipFile(b) as z:self.assertEqual(len(z.namelist()),2)
    def test_bad_code(self):
        with self.assertRaises(SyntaxError):project_zip({'files':[{'path':'main.py','content':'def x('}]})
    def test_bad_path(self):
        with self.assertRaises(ValueError):project_zip({'files':[{'path':'../main.py','content':'pass'}]})
    def test_audit(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'a.zip'
            with zipfile.ZipFile(p,'w') as z:z.writestr('main.py','def x(');z.writestr('.env','SECRET=hidden')
            r=audit_zip(p);self.assertIn('SyntaxError',r);self.assertNotIn('hidden',r)
    def test_zip_traversal(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'a.zip'
            with zipfile.ZipFile(p,'w') as z:z.writestr('../main.py','pass')
            with self.assertRaises(ValueError):audit_zip(p)
    def test_routes(self):
        self.assertEqual(route('Найди перевозчиков и создай Excel'),'researchxlsx')
        self.assertEqual(route('Создай проект Python в ZIP'),'project')
    def test_chunks(self):
        calls=[]
        async def ask(t,s):calls.append(t);return 'вывод'
        self.assertEqual(asyncio.run(summarize_chunks('анализ','x'*25000,ask)),'вывод');self.assertEqual(len(calls),4)
    def test_style(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'a.xlsx';build('.xlsx',{'sheets':[{'name':'Тест','rows':[['Тариф','Стоимость'],[1.2,'=A2*10']]}]},p)
            w=load_workbook(p);s=w.active;self.assertEqual(s.freeze_panes,'A2');self.assertEqual(s['B2'].number_format,'#,##0.00');self.assertFalse(s.sheet_view.showGridLines);w.close()
    def test_larger_extract(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'a.xlsx';from openpyxl import Workbook
            w=Workbook();w.active['A1500']='Контроль';w.save(p);w.close();self.assertIn('1500: Контроль',extract(p))
