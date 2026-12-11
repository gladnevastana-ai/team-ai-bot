"""Conservative cross-file Python validation. Never imports or runs generated code."""
import ast
import inspect
import re
from collections import Counter
from pathlib import PurePosixPath

FUNCTIONS=(ast.FunctionDef,ast.AsyncFunctionDef)

def signature(node):
    if node.decorator_list:return None
    a=node.args; pos=a.posonlyargs+a.args; default_at=len(pos)-len(a.defaults)
    params=[]
    for i,p in enumerate(pos):
        params.append(inspect.Parameter(p.arg,inspect.Parameter.POSITIONAL_ONLY if i<len(a.posonlyargs) else inspect.Parameter.POSITIONAL_OR_KEYWORD,default=None if i>=default_at else inspect.Parameter.empty))
    if a.vararg:params.append(inspect.Parameter(a.vararg.arg,inspect.Parameter.VAR_POSITIONAL))
    for p,d in zip(a.kwonlyargs,a.kw_defaults):params.append(inspect.Parameter(p.arg,inspect.Parameter.KEYWORD_ONLY,default=None if d is not None else inspect.Parameter.empty))
    if a.kwarg:params.append(inspect.Parameter(a.kwarg.arg,inspect.Parameter.VAR_KEYWORD))
    return inspect.Signature(params)


def bindings(nodes):
    """Bindings within a scope; skip nested lexical scopes. Conservative for rebinding."""
    found=[]
    def walk(n):
        if isinstance(n,FUNCTIONS+(ast.ClassDef,)):
            found.append(n.name);return
        if isinstance(n,ast.Lambda):return
        if isinstance(n,ast.Name) and isinstance(n.ctx,(ast.Store,ast.Del)):found.append(n.id)
        elif isinstance(n,ast.Import):found.extend(a.asname or a.name.split('.')[0] for a in n.names)
        elif isinstance(n,ast.ImportFrom):found.extend(a.asname or a.name for a in n.names)
        elif isinstance(n,ast.ExceptHandler) and n.name:found.append(n.name)
        elif isinstance(n,(ast.MatchAs,ast.MatchStar)) and n.name:found.append(n.name)
        elif isinstance(n,ast.MatchMapping) and n.rest:found.append(n.rest)
        for c in ast.iter_child_nodes(n):walk(c)
    for n in nodes:walk(n)
    return found


class ProjectIndex:
    def __init__(self,plan):
        self.files={f['path']:f['content'] for f in plan['files']}
        self.trees={p:ast.parse(s,feature_version=(3,12)) for p,s in self.files.items() if p.endswith('.py')}
        self.modules={};self.names={};self.dynamic={};self.module_names={};self.declared={}
        for p,t in self.trees.items():
            parts=list(PurePosixPath(p).parts)
            if parts[0]=='src':parts=parts[1:]
            parts[-1]=parts[-1][:-3]
            if parts[-1]=='__init__':parts.pop()
            name='.'.join(parts)
            self.module_names[p]=name
            self.modules.setdefault(name,[]).append(p)
            self.names[p]={}
            count=Counter(bindings(t.body));self.declared[p]=set(count)
            for n in t.body:
                if isinstance(n,FUNCTIONS) and count[n.name]==1:self.names[p][n.name]=signature(n)
            self.dynamic[p]=any(isinstance(n,(ast.If,ast.Try,ast.For,ast.While,ast.With,ast.Match)) or (isinstance(n,ast.ImportFrom) and any(a.name=='*' for a in n.names)) or (isinstance(n,FUNCTIONS) and n.name=='__getattr__') for n in t.body) or any(isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id in ('exec','globals','locals','setattr') for n in ast.walk(t))
    def module(self,name):
        matches=self.modules.get(name,[])
        return matches[0] if len(matches)==1 else None
    def from_module(self,path,n):
        if not n.level:return n.module or ''
        parts=self.module_names[path].split('.') if self.module_names[path] else []
        if not path.endswith('/__init__.py') and path!='__init__.py':parts=parts[:-1]
        if n.level>len(parts):return None
        return '.'.join(parts[:len(parts)-n.level+1]+([n.module] if n.module else []))
    def describe(self):
        # Every path is represented. Limit signatures per file, never claim absent symbols from this summary.
        out=[]
        for p in self.files:
            item={'path':p}
            if p in self.trees:
                funcs=[]
                for name,sig in self.names[p].items():
                    if sig is not None:funcs.append(name+str(sig))
                item['functions']=funcs[:20];item['functions_truncated']=len(funcs)>20
                item['classes']=[n.name for n in self.trees[p].body if isinstance(n,ast.ClassDef)][:20]
                item['imports']=[ast.unparse(n)[:180] for n in self.trees[p].body if isinstance(n,(ast.Import,ast.ImportFrom))][:8]
            out.append(item)
        return out
    def issues(self):
        for path,t in self.trees.items():
            bound=Counter(bindings(t.body)); known={}; modules={}
            mutated_bases={x.value.id for x in ast.walk(t) if isinstance(x,ast.Attribute) and isinstance(x.ctx,(ast.Store,ast.Del)) and isinstance(x.value,ast.Name)}
            for name,sig in self.names[path].items():
                if sig is not None:known[name]=(path,name,sig)
            for n in t.body:
                if isinstance(n,ast.ImportFrom):
                    name=self.from_module(path,n);target=self.module(name)
                    if target is None:
                        # Only explicit relative imports in a known local package. Do not guess missing third-party modules.
                        root=(name or '').split('.')[0]
                        if n.level and root and name not in self.modules and self.module(root) and not self.dynamic[self.module(root)]:
                            yield f'{path}:{n.lineno}: относительный импорт {name} не найден в проекте.'
                        continue
                    declared=self.declared[target]
                    for a in n.names:
                        if a.name=='*':continue
                        local=a.asname or a.name
                        sub=self.module(name+'.'+a.name)
                        if a.name not in declared and sub is None and not self.dynamic[target]:
                            yield f'{path}:{n.lineno}: импорт {a.name} отсутствует в {target}.'
                        sig=self.names[target].get(a.name)
                        if bound[local]==1:
                            if sig is not None:known[local]=(target,a.name,sig)
                            elif sub:modules[local]=name+'.'+a.name
                elif isinstance(n,ast.Import):
                    for a in n.names:
                        local=a.asname or a.name.split('.')[0]
                        if bound[local]==1 and self.module(a.name):modules[local]=a.name if a.asname else local
            def visit(n,shadow):
                if isinstance(n,FUNCTIONS):
                    a=n.args
                    local=set(bindings(n.body))|{p.arg for p in a.posonlyargs+a.args+a.kwonlyargs}
                    local.update(p.arg for p in (a.vararg,a.kwarg) if p)
                    for c in n.body:yield from visit(c,shadow|local)
                    return
                if isinstance(n,(ast.Lambda,ast.ListComp,ast.SetComp,ast.DictComp,ast.GeneratorExp)):return
                if isinstance(n,ast.ClassDef):
                    for c in n.body:
                        if isinstance(c,FUNCTIONS):yield from visit(c,shadow)
                    return
                if isinstance(n,ast.Call):
                    f=n.func;resolved=None
                    if isinstance(f,ast.Name) and f.id not in shadow:resolved=known.get(f.id)
                    elif isinstance(f,ast.Attribute):
                        attrs=[];base=f
                        while isinstance(base,ast.Attribute):attrs.insert(0,base.attr);base=base.value
                        if isinstance(base,ast.Name) and base.id not in shadow and base.id in modules:
                            module_name='.'.join([modules[base.id],*attrs[:-1]])
                            target=self.module(module_name);sig=self.names.get(target,{}).get(attrs[-1])
                            mutated=base.id in mutated_bases
                            if not mutated and sig is not None:resolved=(target,attrs[-1],sig)
                            elif not mutated and target and not self.dynamic[target] and attrs[-1] not in self.declared[target] and not self.module(module_name+'.'+attrs[-1]):
                                yield f'{path}:{n.lineno}: атрибут {attrs[-1]} не определён в локальном модуле {target}.'
                    if resolved and not any(isinstance(a,ast.Starred) for a in n.args) and all(k.arg is not None for k in n.keywords):
                        target,name,sig=resolved
                        try:
                            unknown=[k.arg for k in n.keywords if k.arg not in sig.parameters and not any(p.kind==inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())]
                            if unknown:raise TypeError('недопустимые именованные аргументы: '+', '.join(unknown))
                            sig.bind(*([None]*len(n.args)),**{k.arg:None for k in n.keywords})
                        except TypeError as exc:yield f'{path}:{n.lineno}: вызов {name} не соответствует сигнатуре {name}{sig} в {target}: {exc}.'
                for c in ast.iter_child_nodes(n):yield from visit(c,shadow)
            for n in t.body:yield from visit(n,set())


def readme_issues(files):
    for path,text in files.items():
        if PurePosixPath(path).name.lower()!='readme.md':continue
        base=PurePosixPath(path).parent
        for i,line in enumerate(text.splitlines(),1):
            # Concrete commands only; don't treat prose, URLs or package names as local paths.
            line=line.strip().lstrip('$ ').strip().split(' #',1)[0].strip()
            names=[]
            # Explicit references to a license file; never invent license terms.
            if re.search(r'(?i)(?:см\.\s*файл|see\s+(?:the\s+)?file)\s+[`"\']?LICENSE(?:\.txt|\.md)?\b',line):
                m=re.search(r'(?i)\bLICENSE(?:\.txt|\.md)?\b',line)
                if m:names.append(m[0])
            if re.match(r'^(?:(?:python3?|py)\s+-m\s+)?pip\s+install\b',line):
                names+=re.findall(r'(?:^|\s)(?:-r\s*|--requirement(?:=|\s+))["\']?([\w./-]+\.txt)\b',line)
            m=re.match(r'^(?:python3?|py)\s+(?:-u\s+)?["\']?([\w./-]+\.py)\b',line)
            if m:names.append(m[1])
            for name in names:
                if name.startswith('/') or '..' in PurePosixPath(name).parts:continue
                if str(base/PurePosixPath(name)) not in files and str(PurePosixPath(name)) not in files:
                    yield f'{path}:{i}: документация ссылается на отсутствующий файл {name}; исправь ссылку или команду без выдуманных файлов и лицензий.'


def decimal_issues(index):
    """High-confidence pattern: direct Decimal-converted value, inequality, no finite guard."""
    for path,t in index.trees.items():
        for f in ast.walk(t):
            if not isinstance(f,FUNCTIONS):continue
            # Only validators explicitly named for numeric sign, not arbitrary business logic.
            if not re.search(r'(?:positive|negative|validate|decimal)',f.name,re.I):continue
            if not any(isinstance(n,ast.Raise) for n in ast.walk(f)):continue
            for i,n in enumerate(f.body):
                if not isinstance(n,ast.Assign) or len(n.targets)!=1 or not isinstance(n.targets[0],ast.Name) or not isinstance(n.value,ast.Call):continue
                name=n.targets[0].id;func=n.value.func
                if not isinstance(func,ast.Name) or func.id not in ('Decimal','_to_decimal','to_decimal'):continue
                if func.id!='Decimal':
                    converter=next((x for x in t.body if isinstance(x,FUNCTIONS) and x.name==func.id),None)
                    if converter is None or not any(isinstance(x,ast.Call) and isinstance(x.func,ast.Name) and x.func.id=='Decimal' for x in ast.walk(converter)):continue
                    if any(isinstance(x,ast.Attribute) and x.attr in ('is_finite','is_nan','is_infinite','isfinite') for x in ast.walk(converter)):continue
                # A guard may be indirect; skip functions containing other call-based validation before compare.
                rest=f.body[i+1:]
                for s in rest:
                    if not isinstance(s,ast.If):break
                    test=s.test
                    if isinstance(test,ast.Compare) and isinstance(test.left,ast.Name) and test.left.id==name and len(test.ops)==1 and isinstance(test.ops[0],(ast.Lt,ast.LtE,ast.Gt,ast.GtE)) and isinstance(test.comparators[0],ast.Constant) and test.comparators[0].value==0:
                        yield f'{path}:{s.lineno}: {f.name} сравнивает Decimal с нулём до проверки конечности; NaN может вызвать InvalidOperation, Infinity пройти. Проверь is_finite() перед сравнением.'
                    break


def quantize_risks(index,task):
    # Deliberately narrow: monetary calculator, sign-only Decimal validator,
    # an unprotected quantize in a public calculation function, no visible bound.
    if not re.search(r'транспортн\w*\s+(?:расход|затрат)|стоимост\w*\s+перевоз|transport cost',task,re.I):return
    sign_validators=set()
    for t in index.trees.values():
        for f in t.body:
            if not isinstance(f,FUNCTIONS) or not re.search(r'positive|negative',f.name,re.I):continue
            compares=[n for n in ast.walk(f) if isinstance(n,ast.Compare)]
            if compares and all(len(n.ops)==1 and isinstance(n.comparators[0],ast.Constant) and n.comparators[0].value==0 for n in compares):sign_validators.add(f.name)
    if not sign_validators:return
    for path,t in index.trees.items():
        for f in t.body:
            if not isinstance(f,FUNCTIONS) or f.name.startswith('_'):continue
            calls=[n for n in ast.walk(f) if isinstance(n,ast.Call)]
            if not any(isinstance(n.func,ast.Name) and n.func.id in sign_validators for n in calls):continue
            if any(isinstance(n,ast.Compare) and any(isinstance(op,(ast.Lt,ast.LtE,ast.Gt,ast.GtE)) for op in n.ops) for n in ast.walk(f)):continue
            if any(isinstance(n,ast.Try) for n in ast.walk(f)):continue
            for n in calls:
                if isinstance(n.func,ast.Attribute) and n.func.attr=='quantize':
                    yield f'{path}:{n.lineno}: риск переполнения Decimal.quantize при больших входах: видна только проверка знака, без ограничения величины или обработки DecimalException. Проверь пределы и обработку ошибки.'
                    break


def project_findings(index,task=''):
    return list(dict.fromkeys([*index.issues(),*readme_issues(index.files),*decimal_issues(index),*quantize_risks(index,task)]))[:30]


def filter_review(issues,index):
    """Discard ONLY simple existence claims contradicted by the actual archive.
    Mixed claims, runtime/import failures and semantic concerns are retained.
    """
    paths=sorted(index.files,key=len,reverse=True);kept=[];ignored=[]
    for original in issues:
        for clause in re.split(r';\s*',original):
            s=clause.strip()
            if not s:continue
            clean=s.strip().rstrip('.').strip()
            # Some models prefix the finding with the reviewed file. Strip only a known path and optional line number.
            for owner in paths:
                prefix=re.match(re.escape(owner)+r':(?:\d+:)?\s*',clean,re.I)
                if prefix:clean=clean[prefix.end():];break
            false=False
            for path in paths:
                p=r'["\'`]?(?-i:'+re.escape(path)+r')["\'`]?'  
                prefix=r'(?:File\s+|Файл\s+)?'
                # Anchor the whole claim; no generic ignoring of genuine ImportError.
                patterns=[prefix+p+r'\s+(?:is\s+)?(?:missing|not found|does not exist|absent|отсутствует|не найден)(?:\s+in the (?:project|archive))?',r'(?:Missing(?: required)? file|Отсутствует(?: файл)?)\s+'+p+r'(?:\s+as described in the manifest)?']
                if any(re.fullmatch(x,clean,re.I) for x in patterns):false=True;break
                # Pure definition claims can also be disproved, but never dismiss a runtime error or a mixed claim.
                match=re.fullmatch(r'(?:Function|Функция)\s+[`"\']?([A-Za-z_]\w*)[`"\']?\s+(?:is\s+)?(?:not defined|missing|не определена|отсутствует)\s+(?:in|в)\s+'+p,clean,re.I)
                if match and any(isinstance(n,FUNCTIONS) and n.name==match[1] for n in getattr(index.trees.get(path),'body',[])):
                    false=True;break
            (ignored if false else kept).append(s)
    return kept,ignored
