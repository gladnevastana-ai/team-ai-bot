import tempfile, unittest
from pathlib import Path
from tbm_ultimate import route,edit_caption
from office_engine import build,extract,check_xlsx_result
from openpyxl import load_workbook
class Tests(unittest.TestCase):
    def test_routes(self):
        cases={'Привет':None,'Сколько будет 2+2?':None,'Создай Excel из пяти перевозчиков':'xlsx','Подготовь презентацию на 5 слайдов':'pptx','Сделай отчёт PDF':'pdf','Создай документ Word':'docx','Сформируй CSV':'csv','Найди перевозчиков Беларуси':'search','Нарисуй склад':'image','Создай фото склада':'image','Объясни как создать Excel':None,'Создай Excel и PDF':'clarify','/xlsx тест':None,'Отредактируй фото':'photo_edit','Создай код для Excel':None}
        for text,expected in cases.items():
            with self.subTest(text=text):self.assertEqual(route(text),expected)
    def test_caption(self):
        self.assertTrue(edit_caption('Увеличь километраж на 10%'))
        self.assertFalse(edit_caption('Проанализируй таблицу и найди ошибки'))
    def test_excel(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'input.xlsx'; q=Path(d)/'edited.xlsx'
            build('.xlsx',{'sheets':[{'name':'Данные','rows':[['Перевозчик','Км','Цена','Итого']]+[[str(i),100*i,1.5,f'=B{i+1}*C{i+1}'] for i in range(1,6)]}], 'charts':[{'sheet':'Данные','type':'bar','end_row':6,'value_col':4}]},p)
            self.assertEqual(check_xlsx_result(p,'пять перевозчиков, формулы и диаграмма'),(5,5,1))
            self.assertIn('=B2*C2',extract(p));build('.xlsx',{'edits':[{'sheet':'Данные','cell':'B2','value':110}]},q,p)
            w=load_workbook(q); self.assertEqual(w.active['B2'].value,110);self.assertEqual(w.active['D2'].value,'=B2*C2');self.assertEqual(len(w.active._charts),1);w.close()
    def test_empty(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'empty.xlsx';build('.xlsx',{'sheets':[{'name':'Данные','rows':[['Заголовок']]}]},p)
            with self.assertRaises(ValueError):check_xlsx_result(p,'создай таблицу')
if __name__=='__main__':unittest.main(verbosity=2)
