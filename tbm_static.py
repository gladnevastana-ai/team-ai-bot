"""Conservative numeric checks on generated Python and README examples.

This module interprets a restricted AST data model. It never imports, executes,
compiles to bytecode, invokes subprocesses, or evaluates Python from a project.
Unsupported syntax is skipped; absence of findings is not a test pass.
"""
import ast
import math
import operator
import re
import shlex
from pathlib import PurePosixPath

OPS={ast.Add:operator.add,ast.Sub:operator.sub,ast.Mult:operator.mul,ast.Div:operator.truediv}
CMP={ast.Eq:operator.eq,ast.NotEq:operator.ne,ast.Lt:operator.lt,ast.LtE:operator.le,ast.Gt:operator.gt,ast.GtE:operator.ge}
TYPES={'int':int,'float':float,'str':str,'bool':bool,'dict':dict}
SKIP=(ValueError,TypeError,KeyError,ArithmeticError,OverflowError,RecursionError,IndexError)
class Unsupported(ValueError):pass


def checked_number(v):
    if type(v) not in (int,float) or abs(v)>1e100 or not math.isfinite(v):raise Unsupported()
    return v


class Arithmetic:
    def __init__(self,functions):
        self.functions=functions;self.budget=600;self.calls=0
    def tick(self,depth):
        self.budget-=1
        if self.budget<0 or depth>35:raise Unsupported()
    def value(self,n,env,depth=0):
        self.tick(depth)
        ev=lambda x:self.value(x,env,depth+1)
        if isinstance(n,ast.Constant):
            v=n.value
            if type(v) in (int,float):return checked_number(v)
            if v is None or type(v) is bool or (isinstance(v,str) and len(v)<=300):return v
            raise Unsupported()
        if isinstance(n,ast.Name):return env[n.id]
        if isinstance(n,ast.Dict) and len(n.keys)<=30:
            pairs=[(ev(k),ev(v)) for k,v in zip(n.keys,n.values)]
            if any(type(k) is not str for k,v in pairs):raise Unsupported()
            return dict(pairs)
        if isinstance(n,ast.Attribute) and isinstance(n.value,ast.Name) and n.value.id in ('args','params') and type(env.get(n.value.id)) is dict:
            return env[n.value.id][n.attr]
        if isinstance(n,ast.BinOp) and type(n.op) in OPS:return checked_number(OPS[type(n.op)](checked_number(ev(n.left)),checked_number(ev(n.right))))
        if isinstance(n,ast.UnaryOp):
            if isinstance(n.op,ast.Not):return not ev(n.operand)
            if isinstance(n.op,(ast.UAdd,ast.USub)):return checked_number(checked_number(ev(n.operand))*(-1 if isinstance(n.op,ast.USub) else 1))
        if isinstance(n,ast.Compare) and len(n.ops)==1 and type(n.ops[0]) in CMP:
            a,b=ev(n.left),ev(n.comparators[0])
            if type(a) not in (int,float,str,bool,type(None)) or type(b) not in (int,float,str,bool,type(None)):raise Unsupported()
            return CMP[type(n.ops[0])](a,b)
        if isinstance(n,ast.BoolOp):
            if isinstance(n.op,ast.And):return all(ev(x) for x in n.values)
            if isinstance(n.op,ast.Or):return any(ev(x) for x in n.values)
        if isinstance(n,ast.Call):
            if isinstance(n.func,ast.Name):
                name=n.func.id
                if name in self.functions:
                    f=self.functions[name]
                    if f is None:raise Unsupported()
                    return self.call(f,[ev(x) for x in n.args],{k.arg:ev(k.value) for k in n.keywords},depth+1)
                if name=='float' and len(n.args)==1 and not n.keywords:return checked_number(float(checked_number(ev(n.args[0]))))
                if name=='isinstance' and len(n.args)==2 and not n.keywords:
                    ts=n.args[1].elts if isinstance(n.args[1],ast.Tuple) else [n.args[1]]
                    if any(not isinstance(t,ast.Name) or t.id not in TYPES for t in ts):raise Unsupported()
                    return isinstance(ev(n.args[0]),tuple(TYPES[t.id] for t in ts))
            if isinstance(n.func,ast.Attribute) and n.func.attr=='get' and len(n.args) in (1,2) and not n.keywords:
                d=ev(n.func.value);k=ev(n.args[0])
                if type(d) is not dict or type(k) is not str:raise Unsupported()
                return d.get(k,ev(n.args[1]) if len(n.args)==2 else None)
        raise Unsupported()
    def call(self,f,args,kwargs,depth):
        self.tick(depth);self.calls+=1
        if self.calls>25 or f.decorator_list:raise Unsupported()
        a=f.args
        if a.posonlyargs or a.kwonlyargs or a.vararg or a.kwarg or len(args)>len(a.args) or None in kwargs:raise Unsupported()
        names=[x.arg for x in a.args];provided=set(names[:len(args)])
        if any(k not in names or k in provided for k in kwargs):raise Unsupported()
        env={n:self.value(v,{},depth+1) for n,v in zip(names[-len(a.defaults):],a.defaults)} if a.defaults else {}
        env.update(zip(names,args));env.update(kwargs)
        if set(env)!=set(names):raise Unsupported()
        found,value=self.block(f.body,env,depth+1)
        if not found:raise Unsupported()
        return value
    def block(self,statements,env,depth):
        for s in statements:
            self.tick(depth)
            if isinstance(s,ast.Expr) and isinstance(s.value,ast.Constant) and isinstance(s.value.value,str):continue
            if isinstance(s,ast.Assign) and len(s.targets)==1 and isinstance(s.targets[0],ast.Name):env[s.targets[0].id]=self.value(s.value,env,depth+1)
            elif isinstance(s,ast.AnnAssign) and isinstance(s.target,ast.Name) and s.value is not None:env[s.target.id]=self.value(s.value,env,depth+1)
            elif isinstance(s,ast.If):
                found,value=self.block(s.body if self.value(s.test,env,depth+1) else s.orelse,env,depth+1)
                if found:return found,value
            elif isinstance(s,ast.Return):return True,self.value(s.value,env,depth+1)
            else:raise Unsupported() # includes raise, loops, imports and arbitrary effects
        return False,None


def assignment(s):
    if isinstance(s,ast.Assign) and len(s.targets)==1 and isinstance(s.targets[0],ast.Name):return s.targets[0].id,s.value
    if isinstance(s,ast.AnnAssign) and isinstance(s.target,ast.Name) and s.value is not None:return s.target.id,s.value
    return None


def check_assertions(path,tree,functions):
    def inspect_body(body):
        env={}
        for n in body:
            a=assignment(n)
            if a:
                try:env[a[0]]=Arithmetic(functions).value(a[1],env)
                except SKIP:env.pop(a[0],None)
                continue
            pair=None
            if isinstance(n,ast.Expr) and isinstance(n.value,ast.Call):
                c=n.value
                if isinstance(c.func,ast.Attribute) and c.func.attr in ('assertEqual','assertAlmostEqual') and len(c.args)==2 and not c.keywords:pair=c.args
            if isinstance(n,ast.Assert) and isinstance(n.test,ast.Compare) and len(n.test.ops)==1 and isinstance(n.test.ops[0],ast.Eq):pair=[n.test.left,n.test.comparators[0]]
            if pair and any(isinstance(c,ast.Call) and isinstance(c.func,ast.Name) and c.func.id in functions for c in ast.walk(pair[0])):
                try:
                    actual=checked_number(Arithmetic(functions).value(pair[0],env));expected=checked_number(Arithmetic(functions).value(pair[1],env))
                    if not math.isclose(actual,expected,rel_tol=0,abs_tol=1e-7):yield f'{path}:{n.lineno}: статический расчёт {actual}, ожидается {expected}'
                except SKIP:pass
            # Unsupported statements may alter variables; do not carry them forward.
            if isinstance(n,(ast.If,ast.For,ast.While,ast.Try,ast.With)):env.clear()
    yield from inspect_body(tree.body)
    for node in ast.walk(tree):
        if isinstance(node,ast.FunctionDef) and node.name.startswith('test'):
            yield from inspect_body(node.body)


def cli_flags(tree,tokens):
    """Literal numeric argparse flags and positionals only."""
    options={};positionals=[];specs={};receivers=set()
    for n in ast.walk(tree):
        if not (isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and n.func.attr=='add_argument'):continue
        if not isinstance(n.func.value,ast.Name):raise Unsupported()
        receivers.add(n.func.value.id)
        if len(receivers)>1:raise Unsupported()
        if not n.args or any(not isinstance(x,ast.Constant) or type(x.value) is not str for x in n.args):raise Unsupported()
        flags=[x.value for x in n.args];kw={x.arg:x.value for x in n.keywords}
        if any(k in kw for k in ('action','nargs','const')):raise Unsupported()
        typ=kw.get('type')
        if not isinstance(typ,ast.Name) or typ.id not in ('float','int'):raise Unsupported()
        optional=flags[0].startswith('-')
        dest=next((x for x in flags if x.startswith('--')),flags[0]).lstrip('-').replace('-','_')
        if 'dest' in kw:
            if not isinstance(kw['dest'],ast.Constant) or type(kw['dest'].value) is not str:raise Unsupported()
            dest=kw['dest'].value
        if dest in specs:raise Unsupported()
        required=not optional or (isinstance(kw.get('required'),ast.Constant) and kw['required'].value is True)
        default=None
        if 'default' in kw:default=Arithmetic({}).value(kw['default'],{})
        specs[dest]=(typ.id,required,default)
        if optional:
            for f in flags:
                if f in options:raise Unsupported()
                options[f]=dest
        else:positionals.append(dest)
    if not specs:raise Unsupported()
    args={};p=0;i=0
    while i<len(tokens):
        v=tokens[i];flag,sep,val=v.partition('=')
        if flag in options:
            dest=options[flag]
            if not sep:
                i+=1
                if i>=len(tokens):raise Unsupported()
                val=tokens[i]
        else:
            if p>=len(positionals):raise Unsupported()
            dest=positionals[p];p+=1;val=v
        if dest in args:raise Unsupported()
        args[dest]=checked_number((int if specs[dest][0]=='int' else float)(val));i+=1
    for dest,(_,required,default) in specs.items():
        if dest not in args:
            if required:raise Unsupported()
            args[dest]=default
    return args


def cli_result(tree,args,functions):
    main=next((n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='main' and not n.decorator_list),None)
    body=main.body if main is not None else tree.body
    env={};initialized=False
    def scan(stmts):
        nonlocal initialized
        for s in stmts:
            a=assignment(s)
            if a:
                name,expr=a
                if name=='args' and isinstance(expr,ast.Call) and ((isinstance(expr.func,ast.Name) and expr.func.id=='parse_args') or (isinstance(expr.func,ast.Attribute) and expr.func.attr=='parse_args')):
                    env['args']=args;initialized=True;continue
                if not initialized:continue
                env[name]=Arithmetic(functions).value(expr,env);continue
            if not initialized:continue
            if isinstance(s,ast.Try):
                if s.finalbody or s.orelse:raise Unsupported()
                result=scan(s.body)
                if result is not None:return result
                continue
            if isinstance(s,ast.Expr) and isinstance(s.value,ast.Call):
                c=s.value
                if isinstance(c.func,ast.Name) and c.func.id=='print' and len(c.args)==1 and not c.keywords and isinstance(c.args[0],ast.JoinedStr):
                    parts=c.args[0].values;values=[v for v in parts if isinstance(v,ast.FormattedValue)]
                    prefix=''.join(v.value for v in parts if isinstance(v,ast.Constant) and isinstance(v.value,str))
                    if len(values)!=1 or not re.search(r'Итого|Итог|Total|Стоимость',prefix,re.I):raise Unsupported()
                    v=values[0];actual=checked_number(Arithmetic(functions).value(v.value,env))
                    if v.conversion!=-1:raise Unsupported()
                    if v.format_spec is None:return float(actual)
                    fmt=v.format_spec.values
                    if len(fmt)==1 and isinstance(fmt[0],ast.Constant) and re.fullmatch(r'\.[0-8]f',str(fmt[0].value)):return float(format(actual,fmt[0].value))
                    raise Unsupported()
            if isinstance(s,ast.Expr) and isinstance(s.value,ast.Constant) and isinstance(s.value.value,str):continue
            raise Unsupported()
        return None
    result=scan(body)
    if result is None:raise Unsupported()
    return result


def readme_checks(path,text,trees,functions):
    normalized=re.sub(r'\\\r?\n\s*',' ',text)
    cmd_re=r'(?m)^\s*(python(?:3(?:\.\d+)?)?|py)\s+([^\n`]+)\s*$'
    for m in list(re.finditer(cmd_re,normalized))[:10]:
        try:
            tokens=shlex.split(m[2]);
            if len(tokens)<2:continue
            if tokens[0]=='-m':
                if not re.fullmatch(r'[A-Za-z0-9_.]+',tokens[1]):continue
                module=tokens[1].replace('.','/')+'.py';args=tokens[2:]
            else:module=str(PurePosixPath(tokens[0]));args=tokens[1:]
            if module not in trees or not args:continue
            following=normalized[m.end():m.end()+300]
            output=re.search(r'(?:Итого|Итог|Стоимость|Total(?: transportation)? cost)\s*:\s*([+-]?\d+(?:[.,]\d+)?)',following,re.I)
            if not output:continue
            expected=float(output[1].replace(',','.'))
            actual=cli_result(trees[module],cli_flags(trees[module],args),functions)
            if not math.isclose(actual,expected,rel_tol=0,abs_tol=1e-7):yield f'{path}: статический расчёт примера CLI {actual}, в ожидаемом выводе {expected}'
        except SKIP:continue


def transport_rate_checks(task,functions):
    # Narrow default for the recognised transportation-cost calculator interface.
    # Discounts/subsidies and explicit allowance of negative tariffs are excluded.
    if not re.search(r'транспортн\w*\s+(?:расход|затрат)|стоимост\w*\s+перевоз',task,re.I):return []
    if re.search(r'скидк|субсид|отрицательн\w*\s+тариф',task,re.I):return []
    f=functions.get('calculate_cost')
    if f is None or [a.arg for a in f.args.args]!=['distance','weight','rate']:return []
    if not {'per_km','per_kg'}.issubset({n.value for n in ast.walk(f) if isinstance(n,ast.Constant) and isinstance(n.value,str)}):return []
    findings=[]
    for key in ('per_km','per_kg','base'):
        rates={'per_km':0.0,'per_kg':0.0,'base':0.0};rates[key]=-1.0
        try:
            value=checked_number(Arithmetic(functions).call(f,[100.0,10.0,rates],{},0))
            if value<0:findings.append(f'calculate_cost: отрицательный тариф {key} принят и дал {value}. Для калькулятора расходов без скидок требуется отклонять отрицательные тарифы.')
        except SKIP:pass
    return findings


def dataclass_cost_checks(task,functions,trees):
    """Probe a small known calculator interface through the restricted arithmetic interpreter."""
    if not re.search(r'транспортн\w*\s+(?:расход|затрат)|стоимост\w*\s+перевоз',task,re.I):return []
    if re.search(r'скидк|субсид|отрицательн\w*\s+тариф',task,re.I):return []
    names=('distance','fuel_price','fuel_consumption','driver_wage','loading_time','unloading_time')
    if not any(isinstance(c,ast.ClassDef) and c.name=='TransportCostParams' and set(names).issubset({n.target.id for n in c.body if isinstance(n,ast.AnnAssign) and isinstance(n.target,ast.Name)}) for t in trees.values() for c in t.body):return []
    f=functions.get('calculate_total_cost')
    if f is None or [a.arg for a in f.args.args]!=['params']:return []
    # Constructor validation cannot be simulated by this interpreter; do not falsely reject it.
    if any(isinstance(c,ast.ClassDef) and c.name=='TransportCostParams' and any(isinstance(n,ast.FunctionDef) and n.name in ('__init__','__post_init__','__setattr__') for n in c.body) for t in trees.values() for c in t.body):return []
    baseline=dict(distance=150.,fuel_price=48.5,fuel_consumption=8.5,driver_wage=15.,loading_time=.5,unloading_time=.5)
    out=[]
    for key in names:
        params=dict(baseline);params[key]=-1.0
        try:
            value=checked_number(Arithmetic(functions).call(f,[params],{},0))
            out.append(f'calculate_total_cost: параметр {key}=-1 не отклонён в поддерживаемом статическом расчёте ({value:.2f}); добавь проверку входных данных.')
        except SKIP:pass
    return out


def decimal_calculator_checks(task,trees):
    """Narrow checks for the observed calculator interface; never execute project code."""
    if not re.search(r'транспортн\w*\s+(?:расход|затрат)|стоимост\w*\s+перевоз',task,re.I):return []
    if re.search(r'скидк|субсид|отрицательн\w*\s+тариф',task,re.I):return []
    out=[]
    for path,t in trees.items():
        for cls in t.body:
            if not isinstance(cls,ast.ClassDef) or cls.name!='TransportCostCalculator':continue
            methods={n.name:n for n in cls.body if isinstance(n,ast.FunctionDef)}
            init=methods.get('__init__');total=methods.get('total_cost')
            if not init or not total:continue
            fields={a.attr for a in ast.walk(init) if isinstance(a,ast.Attribute) and isinstance(a.value,ast.Name) and a.value.id=='self' and isinstance(a.ctx,ast.Store) and not a.attr.startswith('_')}
            # Specific known calculator fields, assigned publicly by __init__.
            fields=fields & {'distance','fuel_consumption','fuel_price','driver_rate','driver_hours','depreciation_per_km','tolls'}
            decorated=any(m.decorator_list for m in methods.values()) or bool(cls.decorator_list)
            if len(fields)>=4 and '__setattr__' not in methods and not decorated:
                # Only flag clear absence of a pre-calculation guard. Method calls to
                # _validate_* / validate_* / _check_* may perform the check indirectly.
                called={n.func.attr if isinstance(n.func,ast.Attribute) else n.func.id for n in ast.walk(total) if isinstance(n,ast.Call) and isinstance(n.func,(ast.Attribute,ast.Name))}
                if not any(re.search(r'validat|check|guard',n,re.I) and not re.search(r'error|exception',n,re.I) for n in called):
                    out.append(f'{path}: TransportCostCalculator хранит публично изменяемые параметры без видимой повторной валидации в total_cost(). Защити прямое изменение или проверь все параметры при каждом расчёте; добавь тест прямого присваивания отрицательного значения.')
            # Decimal.quantize(0.01) requires two fractional digits within precision.
            precision=None
            for n in ast.walk(t):
                if isinstance(n,ast.Assign) and isinstance(n.value,ast.Constant) and type(n.value.value) is int:
                    if any(isinstance(a,ast.Attribute) and a.attr=='prec' and isinstance(a.value,ast.Call) and isinstance(a.value.func,ast.Name) and a.value.func.id=='getcontext' for a in n.targets):precision=n.value.value
            if not precision or not 4<=precision<=100:continue
            from decimal import Decimal,InvalidOperation
            quantized=any(isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and n.func.attr=='quantize' and len(n.args)==1 and isinstance(n.args[0],ast.Call) and isinstance(n.args[0].func,ast.Name) and n.args[0].func.id=='Decimal' and n.args[0].args and isinstance(n.args[0].args[0],ast.Constant) and n.args[0].args[0].value=='0.01' for n in ast.walk(total))
            if not quantized or any(isinstance(n,(ast.Try,ast.With)) for n in ast.walk(total)):continue
            for n in ast.walk(total):
                if not isinstance(n,ast.Compare) or len(n.ops)!=1 or not isinstance(n.ops[0],(ast.Gt,ast.GtE)) or not isinstance(n.left,ast.Name) or n.left.id not in ('total','result'):continue
                a=n.comparators[0]
                if not isinstance(a,ast.Call) or not isinstance(a.func,ast.Name) or a.func.id!='Decimal' or len(a.args)!=1 or not isinstance(a.args[0],ast.Constant):continue
                value=a.args[0].value
                if not isinstance(value,(str,int,float)) or len(str(value))>80:continue
                try:v=Decimal(str(value))
                except InvalidOperation:continue
                if v.is_finite() and v>=Decimal(10)**(precision-2):
                    out.append(f'{path}: предел перед Decimal.quantize(0.01) слишком велик для precision={precision}; округление больших допустимых сумм может дать InvalidOperation. Используй достаточный localcontext или корректно ограничь и обработай DecimalException.')
                    break
    return out

def public_api_checks(files,trees):
    """Inspect explicit README imports from local modules. No imports or execution."""
    def exports(tree):
        names=set();dynamic=False
        for n in tree.body:
            if isinstance(n,(ast.ClassDef,ast.FunctionDef,ast.AsyncFunctionDef)):names.add(n.name);dynamic |= n.name=='__getattr__'
            elif isinstance(n,ast.ImportFrom):
                dynamic |= any(a.name=='*' for a in n.names)
                names.update(a.asname or a.name for a in n.names)
            elif isinstance(n,ast.Import):names.update(a.asname or a.name.split('.')[0] for a in n.names)
            elif isinstance(n,(ast.Assign,ast.AnnAssign)):
                for t in (n.targets if isinstance(n,ast.Assign) else [n.target]):
                    if isinstance(t,ast.Name):names.add(t.id)
            elif isinstance(n,(ast.If,ast.Try,ast.With,ast.For)):dynamic=True
        return names,dynamic
    for path,readme in files.items():
        if PurePosixPath(path).name.casefold()!='readme.md':continue
        for match in list(re.finditer(r'(?m)^from\s+([A-Za-z_][\w.]*)\s+import\s+([A-Za-z_][\w]*)\b',readme))[:20]:
            module,symbol=match.groups();prefix=module.replace('.','/')
            paths=[x for x in (prefix+'.py',prefix+'/__init__.py','src/'+prefix+'.py','src/'+prefix+'/__init__.py') if x in trees]
            if len(paths)!=1:continue
            names,dynamic=exports(trees[paths[0]])
            if not dynamic and symbol not in names and not any(x in trees for x in (prefix+'/'+symbol+'.py',prefix+'/'+symbol+'/__init__.py','src/'+prefix+'/'+symbol+'.py','src/'+prefix+'/'+symbol+'/__init__.py')):
                yield f'{path}: пример from {module} import {symbol} не экспортируется модулем {paths[0]}; исправь публичный импорт или README.'

def version_checks(files,trees):
    # Only explicit Python-minimum declarations. Check syntax AND known dataclass keyword availability.
    claims=[]
    for path,s in files.items():
        if PurePosixPath(path).name.casefold()=='readme.md':
            matches=re.findall(r'(?i)Python\s*(?:>=|≥|от|не ниже)\s*3\.(\d+)|Python\s+3\.(\d+)\+',s)
            claims.extend((path,int(a or b)) for a,b in matches)
        elif PurePosixPath(path).name=='pyproject.toml':
            m=re.search(r'''(?m)^requires-python\s*=\s*["']\s*>=\s*3\.(\d+)''',s)
            if m:claims.append((path,int(m[1])))
    for path,minor in set(claims):
        if not 7<=minor<=12:continue
        for py,t in trees.items():
            try:ast.parse(files[py],feature_version=(3,minor))
            except SyntaxError:
                yield f'{path}: заявлен Python 3.{minor}, но {py} содержит более новый синтаксис.';break
            if minor<10 and any(isinstance(n,ast.Call) and ((isinstance(n.func,ast.Name) and n.func.id=='dataclass') or (isinstance(n.func,ast.Attribute) and n.func.attr=='dataclass')) and any(k.arg in ('slots','kw_only') and isinstance(k.value,ast.Constant) and k.value.value is True for k in n.keywords) for n in ast.walk(t)):
                yield f'{path}: заявлен Python 3.{minor}, но {py} использует dataclass(slots/kw_only=True), требуется Python 3.10+.';break

def calculator283_checks(task,trees):
    if not re.search(r'транспортн\w*\s+(?:расход|затрат)|стоимост\w*\s+перевоз',task,re.I):return []
    if re.search(r'скидк|субсид|отрицательн\w*\s+тариф',task,re.I):return []
    out=[]
    for path,t in trees.items():
        for n in t.body:
            if isinstance(n,(ast.Assign,ast.AnnAssign)):
                targets=n.targets if isinstance(n,ast.Assign) else [n.target]
                if any(isinstance(x,ast.Attribute) and isinstance(x.value,ast.Call) and isinstance(x.value.func,ast.Name) and x.value.func.id=='getcontext' for x in targets):
                    out.append(f'{path}: импорт модуля изменяет общий контекст Decimal; используй localcontext внутри расчётов.');break
        for cls in t.body:
            if not isinstance(cls,ast.ClassDef) or cls.name!='TransportCostCalculator':continue
            methods={n.name:n for n in cls.body if isinstance(n,ast.FunctionDef)};total=methods.get('total_cost');init=methods.get('__init__')
            if not total or not init:continue
            # Explicit object.__setattr__ calls are used by the observed generated dataclass.
            fields=set()
            for node in ast.walk(init):
                if isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute) and node.func.attr=='__setattr__' and isinstance(node.func.value,ast.Name) and node.func.value.id=='object' and len(node.args)>=2 and isinstance(node.args[0],ast.Name) and node.args[0].id=='self' and isinstance(node.args[1],ast.Constant) and isinstance(node.args[1].value,str) and not node.args[1].value.startswith('_'):fields.add(node.args[1].value)
            frozen=any(isinstance(d,ast.Call) and any(k.arg=='frozen' and isinstance(k.value,ast.Constant) and k.value.value is True for k in d.keywords) for d in cls.decorator_list)
            called={n.func.attr if isinstance(n.func,ast.Attribute) else n.func.id for n in ast.walk(total) if isinstance(n,ast.Call) and isinstance(n.func,(ast.Attribute,ast.Name))}
            if len(fields)>=4 and not frozen and '__setattr__' not in methods and not any(re.search('validat|guard|check|to_decimal',n,re.I) for n in called):
                out.append(f'{path}: TransportCostCalculator допускает прямое изменение публичных полей; slots не защищает от отрицательного присваивания. Сделай объект неизменяемым либо валидируй каждый расчёт.')
            if fields and any(isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and n.func.attr=='quantize' for n in ast.walk(cls)) and not any(isinstance(n,ast.Try) and any(h.type is not None and re.search(r'DecimalException|InvalidOperation|ArithmeticError',ast.unparse(h.type)) for h in n.handlers) for n in ast.walk(cls)) and not any(isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id=='localcontext' for n in ast.walk(cls)):
                out.append(f'{path}: Decimal.quantize в расчётах без видимой обработки переполнения; проверь предел суммы и тест больших входных данных.')
    return out

def static_issues(plan,task=''):

    files={f['path']:f['content'] for f in plan['files']};functions={};trees={};issues=[]
    for path,text in files.items():
        if not path.endswith('.py'):continue
        tree=ast.parse(text,feature_version=(3,12));trees[path]=tree
        for f in tree.body:
            if isinstance(f,ast.FunctionDef):functions[f.name]=None if f.name in functions else f
    for path,tree in trees.items():issues.extend(check_assertions(path,tree,functions))
    for path,text in files.items():
        if PurePosixPath(path).name.casefold()=='readme.md':issues.extend(readme_checks(path,text,trees,functions))
    uses_pytest=any(any((isinstance(n,ast.Import) and any(a.name=='pytest' for a in n.names)) or (isinstance(n,ast.ImportFrom) and n.module=='pytest') for n in ast.walk(t)) for t in trees.values())
    readmes=[s for p,s in files.items() if PurePosixPath(p).name.casefold()=='readme.md']
    uses_pytest=uses_pytest or any(re.search(r'(?m)^\s*(?:python\s+-m\s+)?pytest\b',s) for s in readmes)
    declared=any(re.search(r'\bpytest\b',s,re.I) for p,s in files.items() if PurePosixPath(p).name.lower() in {'pyproject.toml','setup.py','setup.cfg','pipfile'} or re.fullmatch(r'requirements[^/]*\.txt',PurePosixPath(p).name,re.I))
    install_help=any(re.search(r'(?im)^\s*(?:python\s+-m\s+)?pip\s+install\s+[^\n]*\bpytest\b',s) for s in readmes)
    if uses_pytest and not (declared or install_help):issues.append('pytest используется, но не указан в зависимостях или команде установки в README')
    issues.extend(transport_rate_checks(task,functions))
    issues.extend(dataclass_cost_checks(task,functions,trees))
    issues.extend(decimal_calculator_checks(task,trees))
    issues.extend(public_api_checks(files,trees))
    issues.extend(version_checks(files,trees))
    issues.extend(calculator283_checks(task,trees))
    return issues[:15]
