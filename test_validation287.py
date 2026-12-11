"""2.8.7 cross-module and reviewer regressions. All model calls are simulated.
Generated project source is parsed/compiled only, never executed by these tests.
"""
import asyncio
import json
import os
import unittest
import zipfile
from unittest.mock import patch
from tbm_validate287 import ProjectIndex, project_findings, filter_review
from tbm_core287 import build_project, review_payload, compact_index
from tbm_agents import ProjectIncomplete, parse_object
from test_core285 import manifest, progress
from test_router28 import FakeClient, state
import tbm_router28 as router


def index(**files):
    return ProjectIndex({'files':[{'path':p,'content':s} for p,s in files.items()]})


def findings(**files):return project_findings(index(**files))


class StaticValidation(unittest.TestCase):
    def test_exact_observed_keyword_mismatch(self):
        issues=findings(**{'main.py':'from utils import travel_time_hours\ndef cost(distance,speed):\n    return travel_time_hours(distance_km=distance, average_speed_kmh=speed)\n','utils.py':'def travel_time_hours(distance_km,speed_kmh):\n    return distance_km/speed_kmh\n'})
        self.assertEqual(len(issues),1);self.assertIn('main.py:3:',issues[0]);self.assertIn('average_speed_kmh',issues[0]);self.assertIn('speed_kmh',issues[0])
    def test_correct_imported_signature(self):
        self.assertEqual(findings(**{'main.py':'from utils import travel_time_hours\ndef cost(distance,speed):\n    return travel_time_hours(distance_km=distance, speed_kmh=speed)\n','utils.py':'def travel_time_hours(distance_km,speed_kmh):\n    return distance_km/speed_kmh\n'}),[])
    def test_missing_export(self):
        self.assertIn('импорт missing отсутствует',findings(**{'main.py':'from utils import missing','utils.py':'def actual(): pass'})[0])
    def test_module_alias(self):
        self.assertIn('unexpected',findings(**{'main.py':'import utils as u\nu.f(unexpected=1)','utils.py':'def f(x=0): return x'})[0])
    def test_dotted_module(self):
        self.assertEqual(len(findings(**{'main.py':'import pkg.utils\npkg.utils.f(1,2)','pkg/__init__.py':'','pkg/utils.py':'def f(x): return x'})),1)
    def test_relative_package_import(self):
        self.assertEqual(len(findings(**{'pkg/__init__.py':'','pkg/main.py':'from .utils import f as g\ng(1,2)','pkg/utils.py':'def f(x): return x'})),1)
    def test_src_package(self):
        self.assertEqual(len(findings(**{'src/pkg/__init__.py':'','src/pkg/main.py':'from .utils import f\nf()','src/pkg/utils.py':'def f(x): return x'})),1)
    def test_relative_module_missing(self):
        self.assertEqual(len(findings(**{'pkg/__init__.py':'','pkg/main.py':'from .missing import f'})),1)
    def test_argument_kinds(self):
        self.assertEqual(len(findings(**{'main.py':'from utils import f\nf(x=1,y=2)\nf(1)\nf(1,y=2)\nf(1,2,y=3)','utils.py':'def f(x, /, *, y): pass'})),3)
    def test_valid_defaults_and_kwargs(self):
        self.assertEqual(findings(**{'main.py':'from utils import f\nf(1)\nf(1,extra=2)\nf(*args,**kwargs)','utils.py':'def f(x,y=0,**kw): pass'}),[])
    def test_unknown_external_and_dynamic_exports_not_assumed(self):
        self.assertEqual(findings(**{'main.py':'from thirdparty import f\nfrom utils import dynamic\nf(1)','utils.py':'def __getattr__(name): return object()'}),[])
    def test_shadowed_name_and_rebinding_not_resolved(self):
        self.assertEqual(findings(**{'main.py':'from utils import f\ndef local(f):\n    f(1,2)\ndef other():\n    f=lambda a,b:a+b\n    f(1,2)','utils.py':'def f(a): return a'}),[])
        self.assertEqual(findings(**{'main.py':'from utils import f\nf=lambda a,b:a+b\nf(1,2)','utils.py':'def f(a): return a'}),[])
    def test_decorated_functions_not_assumed(self):
        self.assertEqual(findings(**{'main.py':'from utils import f\nf(1,2)','utils.py':'@decorator\ndef f(x): pass'}),[])
    def test_readme_commands_and_license(self):
        issues=findings(**{'main.py':'pass','README.md':'```bash\npip install -r requirements.txt\npython main.py\npython missing.py\npip install pytest\n```\nСм. файл `LICENSE`.'})
        self.assertEqual(len(issues),3);self.assertTrue(all('README.md:' in x for x in issues));self.assertTrue(any('LICENSE' in x for x in issues))
    def test_readme_existing_paths(self):
        self.assertEqual(findings(**{'main.py':'pass','requirements.txt':'pytest','README.md':'python main.py\npip install -r requirements.txt'}),[])
    def test_decimal_finite_guard_missing(self):
        self.assertEqual(len(findings(**{'utils.py':'from decimal import Decimal\ndef positive_float(value):\n    dec=Decimal(str(value))\n    if dec<=0: raise ValueError()\n    return dec'})),1)
    def test_decimal_finite_guard_present(self):
        self.assertEqual(findings(**{'utils.py':'from decimal import Decimal\ndef positive_float(value):\n    dec=Decimal(str(value))\n    if not dec.is_finite() or dec<=0: raise ValueError()\n    return dec'}),[])
    def test_false_absence_claims_and_real_findings(self):
        i=index(**{'main.py':'pass','utils.py':'def travel_time_hours(distance_km,speed_kmh): pass','README.md':'readme'})
        kept,ignored=filter_review(['utils.py is missing','File main.py not found','Missing required file README.md as described in the manifest','README.md: file \'main.py\' is missing','Function travel_time_hours not defined in utils.py','Function missing not defined in utils.py','utils.py is missing; arithmetic is incorrect','utils.py has an import error','missing.py is missing'],i)
        self.assertEqual(len(ignored),6);self.assertEqual(len(kept),4);self.assertTrue(any('arithmetic' in x for x in kept));self.assertTrue(any('import error' in x for x in kept))
    def test_review_payload_inventory_and_bounded_index(self):
        i=index(**{'main.py':'from utils import f\nf(1)','utils.py':'def f(a): pass','README.md':'A'*21000})
        payload=review_payload('Python',i,{'path':'main.py','content':i.files['main.py']})
        self.assertEqual(set(payload['actual_files']),set(i.files));self.assertIn('f(a)',str(payload['project_index']))
        self.assertEqual(payload['file']['content'],i.files['main.py']);self.assertFalse(review_payload('Python',i)['source_complete'])
        self.assertEqual(set(x['path'] for x in compact_index(i)),set(i.files))
    def test_module_attribute_missing_and_mutation(self):
        self.assertIn('атрибут missing',findings(**{'main.py':'import utils as u\nu.missing(1)','utils.py':'def f(x): pass'})[0])
        self.assertEqual(findings(**{'main.py':'import utils as u\nu.f=lambda a,b:a+b\nu.f(1,2)','utils.py':'def f(x): pass'}),[])
    def test_missing_path_case_is_not_disproved(self):
        kept,ignored=filter_review(['Main.py is missing','main.py is missing'],index(**{'main.py':'pass'}))
        self.assertEqual(kept,['Main.py is missing']);self.assertEqual(ignored,['main.py is missing'])
    def test_quantize_overflow_risk_and_protected_variant(self):
        files={'utils.py':'from decimal import Decimal\ndef positive_float(v):\n    d=Decimal(str(v))\n    if not d.is_finite(): raise ValueError()\n    if d<=0: raise ValueError()\n    return d', 'main.py':'from decimal import Decimal, DecimalException\nfrom utils import positive_float\ndef cost(value):\n    d=positive_float(value)\n    return d.quantize(Decimal("0.01"))'}
        self.assertTrue(any('переполнения' in x for x in project_findings(index(**files),'транспортные расходы')))
        files['main.py']=files['main.py'].replace('    return d.quantize(Decimal("0.01"))','    try:\n        return d.quantize(Decimal("0.01"))\n    except DecimalException as exc:\n        raise ValueError() from exc')
        self.assertFalse(any('переполнения' in x for x in project_findings(index(**files),'транспортные расходы')))
    def test_model_claim_with_real_problem_is_not_erased(self):
        i=index(**{'main.py':'pass'})
        kept,ignored=filter_review(['main.py is missing and a function raises TypeError','File main.py is missing, causing a failed import'],i)
        self.assertEqual(len(kept),2);self.assertEqual(ignored,[])


FILES={'main.py':'from utils import travel_time_hours\ndef cost(distance,speed):\n    return travel_time_hours(distance_km=distance,speed_kmh=speed)\n','utils.py':'def travel_time_hours(distance_km,speed_kmh):\n    return distance_km/speed_kmh\n','tests/test_main.py':'from main import cost\ndef test_cost():\n    assert cost(10,2)==5\n','README.md':'Python 3.12. Run the tests after installation.\n'}
BAD_MAIN=FILES['main.py'].replace('speed_kmh=speed','average_speed_kmh=speed')

class Integration(unittest.IsolatedAsyncioTestCase):
    async def test_real_router_and_static_repair(self):
        # Production router, synthetic responses. The observed keyword mismatch
        # must be repaired in main.py, before a model is asked to approve anything.
        replies=[json.dumps(manifest(*FILES)),BAD_MAIN,FILES['utils.py'],FILES['tests/test_main.py'],FILES['README.md'],FILES['main.py'],*(['{"ok":true,"issues":[]}']*5)]
        seen=[];st=state();targets=[]
        async def ask(t,s,structured,profile):
            if profile=='code_repair':targets.append(json.loads(t)['target_path']);self.assertFalse(structured);self.assertIn('speed_kmh',t)
            if profile=='code_review':self.assertEqual(set(json.loads(t)['actual_files']),set(FILES))
            return await router.complete(lambda:FakeClient(replies,seen),t,s,structured,parse_object,profile,st)
        # The fake clock is not required: actual token usage in FakeClient is small.
        with patch.dict(os.environ,{'GROQ_KEY':'fake'},clear=True),patch.object(router,'BUDGET',router.Budget()):
            data=await build_project('Python с тестами',ask,progress)
        self.assertEqual(targets,['main.py']);self.assertFalse(replies)
        with zipfile.ZipFile(data) as z:self.assertEqual(z.read('main.py').decode(),FILES['main.py']);self.assertEqual(set(z.namelist()),set(FILES))
    async def test_false_review_claims_do_not_trigger_file_regeneration(self):
        reviews=[];repairs=[]
        async def ask(t,s,structured,profile):
            obj=json.loads(t)
            if 'Спланируй' in s:return json.dumps(manifest(*FILES))
            if profile=='code_review':
                path=obj.get('file',{}).get('path','all');reviews.append(path)
                self.assertEqual(set(obj['actual_files']),set(FILES))
                return json.dumps({'ok':False,'issues':['utils.py is missing']}) if path=='main.py' else '{"ok":true,"issues":[]}'
            path=obj['target_path']
            if profile=='code_repair':repairs.append(path)
            return FILES[path]
        with zipfile.ZipFile(await build_project('Python с тестами',ask,progress)) as z:self.assertEqual(set(z.namelist()),set(FILES))
        self.assertEqual(repairs,[]);self.assertIn('all',reviews)
    async def test_real_static_error_cannot_be_approved_by_model(self):
        async def ask(t,s,structured,profile):
            obj=json.loads(t)
            if 'Спланируй' in s:return json.dumps(manifest(*FILES))
            if profile=='code_review':self.fail('Do not ask model to override proven static defect')
            path=obj['target_path'];return BAD_MAIN if path=='main.py' else FILES[path]
        with self.assertRaises(ProjectIncomplete) as cm:await build_project('Python с тестами',ask,progress)
        with zipfile.ZipFile(cm.exception.data) as z:self.assertIn('average_speed_kmh',z.read('TBM_DRAFT_WARNING.txt').decode())
    async def test_changed_dependency_invalidates_cached_verdict(self):
        # A reviewer may find a semantic issue that changes a function's interface.
        # The deterministic check re-runs, and previous file reviews are not reused
        # against a different interface index.
        calls=[];fixed=False
        initial=dict(FILES);initial['utils.py']='def travel_time_hours(distance_km,speed_kmh,extra=0):\n    return distance_km/speed_kmh\n'
        async def ask(t,s,structured,profile):
            nonlocal fixed
            obj=json.loads(t)
            if 'Спланируй' in s:return json.dumps(manifest(*FILES))
            if profile=='code_review':
                p=obj.get('file',{}).get('path','all');calls.append(p)
                if p=='utils.py' and not fixed:return '{"ok":false,"issues":["utils.py: unnecessary incorrect interface extra"]}'
                return '{"ok":true,"issues":[]}'
            p=obj['target_path']
            if profile=='code_repair':self.assertEqual(p,'utils.py');fixed=True;return FILES[p]
            return initial[p]
        await build_project('Python с тестами',ask,progress)
        self.assertEqual(calls.count('main.py'),2);self.assertEqual(calls.count('all'),1)
