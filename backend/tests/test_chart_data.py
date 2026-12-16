import sys, zipfile
sys.path.insert(0,'backend')
from app.chart_data import eval_formula, formula_rows, read_table

def test_formula():
    assert eval_formula('x^2+sin(pi/2)',2)==5
    assert len(formula_rows('sin(x)/x'))>250

def test_xlsx(tmp_path=None):
    # 最小 xlsx：共享字符串表头 + 数值行
    import tempfile, os
    path=os.path.join(tempfile.mkdtemp(),'t.xlsx')
    with zipfile.ZipFile(path,'w') as z:
        z.writestr('xl/workbook.xml','<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="S" r:id="rId1"/></sheets></workbook>')
        z.writestr('xl/_rels/workbook.xml.rels','<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr('xl/sharedStrings.xml','<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>x</t></si><si><t>y</t></si></sst>')
        z.writestr('xl/worksheets/sheet1.xml','<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row><row><c r="A2"><v>1</v></c><c r="B2"><v>2</v></c></row></sheetData></worksheet>')
    assert read_table(path,'xlsx')==[{'x':'1','y':'2'}]
if __name__=='__main__': test_formula();test_xlsx();print('PASS')
