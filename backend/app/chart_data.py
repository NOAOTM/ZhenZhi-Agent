"""CSV/XLSX 表格读取与安全公式求值（纯标准库）。"""
import ast, csv, io, math, re, zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

NS={'m':'http://schemas.openxmlformats.org/spreadsheetml/2006/main','r':'http://schemas.openxmlformats.org/officeDocument/2006/relationships'}
REL='{http://schemas.openxmlformats.org/package/2006/relationships}'

def _col(ref):
    n=0
    for c in re.match(r'[A-Z]+',ref).group(): n=n*26+ord(c)-64
    return n-1

def read_table(path, ext):
    if ext=='csv':
        text=Path(path).read_text(encoding='utf-8-sig',errors='replace')
        return [dict(r) for r in csv.DictReader(io.StringIO(text))]
    if ext!='xlsx': raise ValueError('数据图表仅支持 CSV/XLSX 文件')
    with zipfile.ZipFile(path) as z:
        shared=[]
        if 'xl/sharedStrings.xml' in z.namelist():
            root=ET.fromstring(z.read('xl/sharedStrings.xml'))
            shared=[''.join(t.text or '' for t in si.iter('{%s}t'%NS['m'])) for si in root]
        wb=ET.fromstring(z.read('xl/workbook.xml')); rels=ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))
        targets={x.get('Id'):x.get('Target') for x in rels}
        sheets=[]
        for s in wb.find('m:sheets',NS):
            target=targets[s.get('{%s}id'%NS['r'])].lstrip('/')
            sheets.append(target if target.startswith('xl/') else 'xl/'+target)
        best=[]
        for sheet in sheets:
            root=ET.fromstring(z.read(sheet)); grid=[]
            for row in root.iter('{%s}row'%NS['m']):
                vals=[]
                for c in row.findall('m:c',NS):
                    i=_col(c.get('r','A1')); vals += ['']*(i-len(vals)+1)
                    v=c.find('m:v',NS); inline=c.find('m:is',NS)
                    if c.get('t')=='s' and v is not None: val=shared[int(v.text)]
                    elif inline is not None: val=''.join(t.text or '' for t in inline.iter('{%s}t'%NS['m']))
                    elif v is not None: val=v.text or ''
                    else:
                        f=c.find('m:f',NS); val=('='+f.text) if f is not None and f.text else ''
                    vals[i]=val
                if any(str(x).strip() for x in vals): grid.append(vals)
            # 找最像表头的一行：其后数据行最多且至少两列非空
            for i,row in enumerate(grid[:-1]):
                headers=[str(x).strip() or f'列{j+1}' for j,x in enumerate(row)]
                if sum(bool(x) for x in headers)<2: continue
                rows=[]
                for vals in grid[i+1:]:
                    vals += ['']*(len(headers)-len(vals))
                    rec=dict(zip(headers,vals[:len(headers)]))
                    if any(str(x).strip() for x in rec.values()): rows.append(rec)
                score=sum(sum(_is_num(v) for v in r.values()) for r in rows)
                if score>sum(sum(_is_num(v) for v in r.values()) for r in best): best=rows
        if not best: raise ValueError('XLSX 未找到可绘图的数据表')
        return best

def _is_num(v):
    try: float(v); return True
    except Exception: return False

FUNCS={k:getattr(math,k) for k in ('sin','cos','tan','exp','log','sqrt','sinh','cosh','tanh')}
FUNCS.update(pi=math.pi,e=math.e,abs=abs)
def eval_formula(expr,x=0.0,y=0.0):
    expr=expr.strip().lstrip('=').replace('^','**')
    tree=ast.parse(expr,mode='eval')
    def ev(n):
        if isinstance(n,ast.Expression): return ev(n.body)
        if isinstance(n,ast.Constant) and isinstance(n.value,(int,float)): return float(n.value)
        if isinstance(n,ast.Name):
            if n.id=='x': return x
            if n.id=='y': return y
            if n.id in FUNCS and isinstance(FUNCS[n.id],float): return FUNCS[n.id]
        if isinstance(n,ast.BinOp) and type(n.op) in (ast.Add,ast.Sub,ast.Mult,ast.Div,ast.Pow,ast.Mod):
            a,b=ev(n.left),ev(n.right)
            return {ast.Add:a+b,ast.Sub:a-b,ast.Mult:a*b,ast.Div:a/b,ast.Pow:a**b,ast.Mod:a%b}[type(n.op)]
        if isinstance(n,ast.UnaryOp) and type(n.op) in (ast.UAdd,ast.USub): return ev(n.operand)*(1 if isinstance(n.op,ast.UAdd) else -1)
        if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id in FUNCS and callable(FUNCS[n.func.id]):
            return FUNCS[n.func.id](*[ev(a) for a in n.args])
        raise ValueError(f'公式不支持的语法：{expr}')
    return float(ev(tree))

def formula_rows(expr,x_min=-5,x_max=5,points=300):
    rows=[]
    for i in range(points):
        x=x_min+(x_max-x_min)*i/(points-1)
        try: y=eval_formula(expr,x)
        except Exception: continue
        if math.isfinite(y): rows.append({'x':str(x),'y':str(y),'z':str(y)})
    if len(rows)<2: raise ValueError('公式在给定区间无有效数值')
    return rows

def formula_surface_rows(expr,x_min=-5,x_max=5,y_min=-5,y_max=5,points=36):
    """二元公式 z=f(x,y) 网格采样（3D 曲面用），跳过无定义点。"""
    rows=[]
    for i in range(points):
        x=x_min+(x_max-x_min)*i/(points-1)
        for j in range(points):
            y=y_min+(y_max-y_min)*j/(points-1)
            try: z=eval_formula(expr,x,y)
            except Exception: continue
            if math.isfinite(z): rows.append({'x':str(x),'y':str(y),'z':str(z)})
    if len(rows)<9: raise ValueError('公式在给定区域无足够有效数值')
    return rows

def numeric_columns(rows):
    """返回全部数值列名（至少 80% 行可转数值），供自动选轴/多序列。"""
    if not rows: return []
    cols=[]
    for c in rows[0]:
        vals=[r.get(c) for r in rows]
        ok=sum(1 for v in vals if _is_num(v))
        if ok>=max(2,int(len(vals)*0.8)): cols.append(c)
    return cols
