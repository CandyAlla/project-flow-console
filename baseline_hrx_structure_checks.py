"""Observe the HRX legacy p12 applicability without passing its failed suite."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile

import approved_plan
import baseline_log_checks as logs
from blocker_recovery import latest_user_inputs
import task_rules
import verification_results

KIND = "unrelated_hrx_legacy_structure"
CHECK_ID = "HRX-LEGACY-STRUCTURE"
SCOPE = "历史p12结构迁移映射、冻结范围、meta及反例前置。"
SCANNER = "Tools/verify_level_structure_refactor.py"
TASK_START = "5325ccf7be1a55d35e3553e864d58a0496565434"
TRUSTED_INPUTS = {
    "Doc/Skills/pawdoku-abtest-audit/scripts/audience_label_groups.py": "a602dcacae4991532bd2afc77108ee2606ac101e1035a41779fb301780ee9609",
    "Doc/Skills/pawdoku-abtest-audit/scripts/historical_label_periods.py": "7fddcb052216c2ef12f65d0ce3c5383cc730715ed0de8660e9fc88de2da15fd7",
    "Doc/Skills/pawdoku-abtest-audit/scripts/label_order_map.py": "2b417a5d2807f59a2cdfd81db0d108a8e4c57a1fa8fe7a3ad67c505826724f31",
    "Doc/Skills/pawdoku-abtest-audit/scripts/platform_exclusions.py": "334c937030e9571cfd3f5f1c0ee0bdef5cb83d8b26f3baa2b930897ada6c621f",
    "Doc/Skills/pawdoku-abtest-audit/scripts/source_label_order.py": "88813d98032a3ebcab479047064fd75c098ecedaf48caf5e1b41c3a0f10d3630",
    "Doc/Skills/pawdoku-abtest-audit/scripts/validate_inventory.py": "56ffd2b59dd8ec4bb333a66d2a5b4a47aad7680100e3b81a73de6d0afc26d40a",
    "Doc/Skills/pawdoku-abtest-audit/scripts/validate_label_order.py": "cbc0e7f065a0f405de22760413648e33fe9095f907fac7545829edd375f90595",
    "Tools/HardReturnX/verify_legacy_adaptations.py": "cecb2c01cae43fd0b09d672923446e78b13f3429e3968894754de5e5d3606285",
    "Tools/HardReturnX/verify_task_seams.py": "b52ebc8d256f6ba3d7e451e8fa83841fea26aeb9ba022b63add503f2ba0855bf",
    "Tools/LevelSelection/check_report.py": "18ebb9a31fb80a3e14bb7957ff4e17504ed36652a219fa18ac0baff0db8a86ed",
    "Tools/LevelSelection/dda_source_overlay.py": "caee75c17e1df4db4e05f8e9319d1558612ecc0cedacecedcb48a77dd8cd5193",
    "Tools/LevelSelection/debug_source.py": "4bd266315b6e46c884ba63ecc0d97f673457334e34c3988129909f98442222fb",
    "Tools/LevelSelection/difficulty_source.py": "beb96ebf745ab4572846bf5e8e621412f83529127ed22121e04ca566f648915a",
    "Tools/LevelSelection/fixtures/level_structure_contracts.json": "48fb61d33be61107b42cd0221c80c4f132f7f7557d4b879b6b08b3a519e99b09",
    "Tools/LevelSelection/historical_contracts.py": "8527c45e5ff9efc8875e2e38fb5213c8e932e514924fbccd87c0d8040a5a847d",
    "Tools/LevelSelection/merged_baseline.py": "2b9726f6435f8511d38bb703ae358606b31cb582d6e93cf85d047fe1d4e59b3a",
    "Tools/LevelSelection/pipeline_source.py": "9fc667351eda86939f2bb5b619a76bc97e4a4fb4670b8f095e67ad7f683c2fbf",
    "Tools/LevelSelection/reviewed_integration.py": "029d2500f173223f870e5070bfe0143383c2ada2fd53e26215e1d686bb801d21",
    "Tools/LevelSelection/structure_source.py": "407a8bc6bb3ffdf0645d464025376c178b4ab7ee87bc2cf324c0fdf1516f4f37",
    "Tools/LevelSelection/verify_difficulty_coordinator.py": "c6947079811ca0aad67d4af9c114e36d41b530553e6cecd987496e1a94149737",
    "Tools/LevelSelection/verify_size_coordinator.py": "fdf6ffa16197bf44b5cf4ea39956ce75c0e1595a602f96751283a628f3d04a97",
    "Tools/LevelSelection/verify_size_module.py": "f8e744dbd905014bc632d117196b2fca05e320dbdc8f8ac4c5179d1dd2f1a43d",
    "Tools/LevelSelection/verify_structure_tool_locations.py": "e1eb35383450dada3c95941546347c2191f1725f07670e1a6e9e1ebc594ccf7b",
    "Tools/LevelSimilarity/build_catalog.py": "4815efeb2a7736677602eb7851f5b2149ab698b8e42f00f72b798d2813b41974",
    "Tools/LevelSimilarity/verify_contract.py": "81fb9796967a48973b2f8f9aa53081be864ccc656daffd6565255b44a831fcdb",
    "Tools/LinearExhaustion/verify_v61_contract.py": "1da4c50459fc1e273bc0f273666486b00606825b50565515cefb10d7aeeffe6a",
    "Tools/LinearExhaustion/verify_v6_contract.py": "962897d6ddf60d8daae4d15664d568d14c7c0dcec658cbcceb113034318f2fb9",
    "Tools/abtest_source.py": "3d36b8b0d75ca2cd5d78c51b78c1a05f32aaa54cabed9527534c8c570ba76a36",
    "Tools/linear_supplement_resources.py": "58e9ded9de99403433260673f750de6167f563ac2b2f43258f7e1dced7ab3790",
    "Tools/verify_abtest_partial_split.py": "beeab0d07e548d8ce6da3b0f4f62b5a9b2b74e18fc3dd5a6757bfc91f93e27dd",
    "Tools/verify_board_size_v5_analytics.py": "d9c2fd12043ef9f5ec4d0ab9b0b32f86ab558a55a46c87d6b0228f0f51388eae",
    "Tools/verify_ftue_v1170.py": "3f9d8310508736f6905a9e1cb9cf94bb67e95c793ab2f1f59212a8cf3cb19638",
    "Tools/verify_ios_dynamic_floor_variants.py": "780bf8bbbbf765640c6f071fe9f315f06c6c0103aa623b27cf9d7e408f614ee0",
    "Tools/verify_ios_max3_sdk.py": "b654c706d88216da7fb632acbb7747f354d2f5edcdf198bf8ffdc11d48f4ff1e",
    "Tools/verify_level_bank_opening_ab.py": "0d4332d0ca98f4aac648183ad1f6004d4f65f3df7a2e10963971905c3d462860",
    "Tools/verify_level_range_exclusion.py": "42f6c0bad99877c21c20333f160b92130928a224cb24c112b2b9a76a6fbf0f31",
    "Tools/verify_level_selection_parent.py": "af35cbe0472860efaadd68001e8ae8b89457815a877f0f9bd3aa528927d726d1",
    "Tools/verify_level_structure_refactor.py": "4b4278a80f63288d112f1479e075ddefec134dd8fc01b382848f9cf6f198bda7",
    "Tools/verify_linear_level_bank_transition.py": "3fd478d9abb0df5f85b21ac244b78adf7fded81cf72e991f3239589d705821ae",
    "Tools/verify_linear_v7.py": "a4ab61c5a2b430bd58bfff504c73ea167a50f458db08dcb53e12a2a00d9d5db4",
    "Tools/verify_normal_rank_v4.py": "2fa553096bcbcc2e4bf3f4b0cb5f1198155df4b48b242c9b74eb2e2adfa02c11",
    "Tools/verify_normal_rank_v5.py": "5ae12e6f1556c6a49b6bd68f5bec300e05ce84465190ab18b5032319d5bceca3",
    "Tools/verify_normal_rank_v6.py": "0ab587a32fcc84d5dd75e37cac7d2b3319cc33a2bd57b4c0c6a8bfe0cd073bce",
    "Tools/verify_opening_runtime_contract.py": "6ada09f8675fc39e893940ea9f85f07f532c2e5296764df4dfbc5716391969cf",
    "Tools/verify_r4_chain_deferral.py": "2e06c6320aef65b93ccbbef64d9a724d5b8ea18fc58189571ba8a0bcd6ee33f6",
    "Tools/verify_reordered_rules.py": "25e8b8611e4afdcb9625a845f1ab1ab6f73487fa63fa1e7fae72933209c365fc",
    "Tools/verify_shape_level_bank.py": "f31ae6c85613dc981b88422acf88071d1105b1ca47b669624996d7042b6ff4b9"
}


_RUNNER = r'''
import builtins, contextlib, hashlib, importlib.abc, importlib.util, io, json, os, re, subprocess, sys, sysconfig, tempfile
from pathlib import Path
# The controller also runs under Xcode Python 3.9, before stdlib_module_names.
# Bound the fallback to interpreter-owned stdlib paths; never site packages or
# the current checkout. Extension modules live in a separate stdlib directory.
stdlib_paths = {Path(value).resolve() for value in (
    sysconfig.get_path('stdlib'), sysconfig.get_path('platstdlib'),
    sysconfig.get_config_var('DESTSHARED')) if value and Path(value).is_dir()}
stdlib_names = set(sys.builtin_module_names)
for directory in stdlib_paths:
    stdlib_names.update(path.name.split('.')[0] for path in directory.iterdir()
                        if path.name not in {'site-packages', 'dist-packages'})
sys.path = [str(path) for path in sorted(stdlib_paths)]
payload = json.load(sys.stdin)
root = Path(payload['root']).resolve()
temporary = Path(payload['temporary']).resolve()
tempfile.tempdir = str(temporary)
sources = payload['tools']
modules, packages = {}, set()
for relative in sources:
    if not relative.endswith('.py'):
        continue
    if relative.startswith('Tools/'):
        name = relative[len('Tools/'): -3].replace('/', '.')
        modules[name] = relative
        if '/' in relative[len('Tools/'):]:
            packages.update(name.rsplit('.', 1)[:1])
        if relative.startswith(('Tools/LinearExhaustion/', 'Tools/LevelSimilarity/', 'Tools/HardReturnX/')):
            modules[Path(relative).stem] = relative
    else:
        modules[Path(relative).stem] = relative
class Pinned(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, fullname, path=None, target=None):
        if fullname in modules or fullname in packages:
            return importlib.util.spec_from_loader(fullname, self, is_package=fullname in packages)
        if fullname.split('.')[0] not in stdlib_names:
            raise ImportError('Unpinned module: ' + fullname)
        return None
    def create_module(self, spec):
        return None
    def exec_module(self, module):
        if module.__name__ in packages:
            module.__path__ = []
            return
        relative = modules[module.__name__]
        module.__file__ = str(root / relative)
        exec(compile(sources[relative], module.__file__, 'exec'), module.__dict__)
sys.meta_path.insert(0, Pinned())
# The pinned import graph is complete. Disable filesystem import search paths
# added by historical scripts so an unpinned worktree module cannot execute.
class Paths(list):
    def insert(self, *_):
        return None
sys.path = Paths(sys.path)
reads, git_reads = {}, {}
process_allowed = False
original_open = io.open
original_builtin_open = builtins.open
original_check_output = subprocess.check_output

def inside(path, directory):
    try:
        Path(path).resolve().relative_to(directory)
        return True
    except (ValueError, TypeError, OSError):
        return False

def tracked_open(file, mode='r', *args, **kwargs):
    if not isinstance(file, int) and inside(file, root):
        if any(flag in mode for flag in 'wax+'):
            raise ValueError('Read-only repository observation')
        path = Path(file)
        relative = str(path.resolve().relative_to(root))
        if path.is_symlink() or not path.is_file():
            raise ValueError('Unsafe observed source: ' + relative)
        for parent in path.parents:
            if parent == root:
                break
            if parent.is_symlink():
                raise ValueError('Symlink source parent')
        with original_open(path, 'rb') as stream:
            data = stream.read()
        state = [hashlib.sha256(data).hexdigest(), bool(path.stat().st_mode & 0o111)]
        if relative in reads and reads[relative] != state:
            raise ValueError('Source changed during observation')
        reads[relative] = state
        if 'b' in mode:
            return io.BytesIO(data)
        encoding = kwargs.get('encoding') or (args[1] if len(args) > 1 else None) or 'utf-8'
        errors = kwargs.get('errors') or 'strict'
        newline = kwargs.get('newline')
        return io.TextIOWrapper(io.BytesIO(data), encoding=encoding, errors=errors, newline=newline)
    return original_open(file, mode, *args, **kwargs)
io.open = tracked_open
builtins.open = tracked_open

def safe_output(args, **kwargs):
    global process_allowed
    if not isinstance(args, (list, tuple)) or kwargs.get('shell') or Path(kwargs.get('cwd', '/')).resolve() != root:
        raise ValueError('Unexpected scanner command')
    if args[0] == 'git' and args[1] in {'show', 'diff', 'ls-files', 'ls-tree', 'rev-list', 'merge-base'}:
        args = ['git', '--no-replace-objects', '--no-optional-locks', '-c', 'core.fsmonitor=false', '-c', 'core.fileMode=true',
                '-c', 'core.symlinks=true', '-c', 'diff.external=', *args[1:]]
        if 'diff' in args:
            at = args.index('diff') + 1
            args[at:at] = ['--no-ext-diff', '--no-textconv']
    elif args[0] == 'rg' and set(args[1:3]) & {'-l'}:
        args = [args[0], '--no-config', *args[1:]]
    else:
        raise ValueError('Unsupported scanner command')
    process_allowed = True
    try:
        value = original_check_output(args, timeout=30, **kwargs)
    finally:
        process_allowed = False
    key = json.dumps(args)
    digest = hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()
    if key in git_reads and git_reads[key] != digest:
        raise ValueError('Repository evidence changed during observation')
    git_reads[key] = digest
    return value
subprocess.check_output = safe_output
# Deny writes outside the private scratch directory and all subprocess routes
# except the fixed read-only wrapper above. The audit event sees normalized args.
def audit(event, args):
    if event == 'open':
        path, mode, flags = args
        if isinstance(path, int):
            return
        writing = bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))
        if writing and not inside(path, temporary):
            raise ValueError('Scanner write outside private scratch')
    elif event in {'os.remove', 'os.rmdir', 'os.mkdir', 'os.chmod', 'os.rename', 'os.symlink'}:
        candidates = args[:2] if event in {'os.rename', 'os.symlink'} else args[:1]
        if any(isinstance(path, (str, bytes)) and not inside(path, temporary) for path in candidates):
            raise ValueError('Scanner mutation outside private scratch')
    elif event == 'subprocess.Popen':
        executable, args, cwd, env = args
        if not process_allowed or Path(cwd or '/').resolve() != root or not args or args[0] not in {'git', 'rg'}:
            raise ValueError('Unexpected scanner process')
    elif event.startswith(('socket.', 'os.system', 'os.exec', 'os.spawn')):
        raise ValueError('Unsupported scanner side effect')
sys.addaudithook(audit)
log = io.StringIO()
with contextlib.redirect_stdout(log):
    import verify_level_structure_refactor as scanner
    from LevelSelection import check_report
    from LevelSelection import structure_source as s, merged_baseline as m, reviewed_integration as i
    from LevelSelection.verify_structure_tool_locations import r4_locations, r4
    import verify_legacy_adaptations as adapt
    import verify_task_seams as seams
    captured, check_reads = [], {}
    real_run = check_report.run_checks
    def capture(checks):
        wrapped = []
        for name, function, dependencies in checks:
            def observe(function=function, name=name):
                prior = set(reads)
                try:
                    return function()
                finally:
                    check_reads[name] = sorted(set(reads) - prior)
            wrapped.append((name, observe, dependencies))
        results = real_run(wrapped)
        captured.extend(results)
        return results
    check_report.run_checks = capture
    sys.argv = [scanner.__file__, '--phase', 'p12', '--self-check']
    exit_code = scanner.main()
    live = s.load_sources()
    before = {path: m.text(payload['start'], path) for path in live}
    r4_before = {path: m.text(payload['start'], s.MAIN + path) for path in set(r4.COMPATIBILITY_OWNERS.values())}
    first_errors = {}
    for name, fn in [('source-current', lambda: s.audit(live)), ('source-before', lambda: s.audit(before)),
                     ('r4-current', r4_locations), ('r4-before', lambda: r4_locations(r4_before))]:
        try:
            fn()
        except AssertionError as error:
            first_errors[name] = str(error)
        else:
            first_errors[name] = None
    protected = (set(m.scope_references()) | set(m.git('diff', '--no-renames', '--name-only', m.ORIGINAL,
                 i.REF, '--', *m.PRODUCTION_ROOTS).decode().splitlines())) - i.EXCLUSION_PATHS
    frozen_tree, input_tree = m.tree(i.REF), m.tree(payload['start'])
    inherited = sorted(path for path in protected if input_tree.get(path) != frozen_tree.get(path))
    drift = sorted(path for path in protected if not m.matches_frozen_file(path, i.REF))
    task_overlap = sorted(path for path in drift if not m.matches_frozen_file(path, payload['start']))
    # Check all protected paths against the task input, including paths restored
    # to the legacy oracle or deleted since task start (which drift-only misses).
    complete_task_delta = sorted(path for path in protected if not m.matches_frozen_file(path, payload['start']))
    assert set(task_overlap) == adapt.TASK_OVERLAP == {seams.MAIN + path for path in seams.CASES}
    assert complete_task_delta == task_overlap, 'Unaccounted protected task delta'
    migration_inputs = set(live) | {s.MAIN + path for path in r4.COMPATIBILITY_OWNERS.values()}
    for path in migration_inputs - set(task_overlap):
        assert m.matches_frozen_file(path, payload['start']), 'Migration input changed since task start: ' + path
    seams.verify()
    adapt.narrow_checks()
    adapt.dda_checks()
result = {'exit_code': exit_code, 'checks': captured, 'first_errors': first_errors,
          'protected': sorted(protected), 'historical_input_drift': inherited, 'current_drift': drift,
          'unchanged_inherited': sorted(set(drift) - set(task_overlap)), 'task_overlap': task_overlap,
          'additional_drift': sorted(set(drift)-set(inherited)), 'removed_drift': sorted(set(inherited)-set(drift)),
          'reads': reads, 'log': log.getvalue(), 'attribution_ref': payload['start'], 'original_ref': i.REF}
print(json.dumps(result, ensure_ascii=False))
'''

_TARGET = re.compile(r'p12|旧结构历史映射|历史(?:结构|全文映射)|verify_level_structure_refactor', re.I)
_REPAIR = re.compile(r'修复|修正|纠正|重写|重构|(?<!不)(?:必须|确保|保证|要求|需要|务必|应当).{0,24}'
                     r'(?:通过|全绿|零失败|零错误|无错误|无失败)|\b(?:fix|repair|must pass)\b', re.I)
_SCOPE_PERMISSION = '旧结构历史映射不充当本任务判据'
_EXPECTED_ERRORS = {
    'source-contracts': 'Source contract drift: integrated selector non-stage remainder',
    'tool-locations': 'Source contract drift: R4 actual owner: CompleteSelection',
}
_TASK_PATHS = {'Assets/Scripts/MainGame/' + path for path in (
    'App/ApplicationMgr.cs', 'DailyChallenge/DailyChallengeSaveService.cs',
    'Runtime/BoardInteraction/BoardInteractionCoordinator.cs',
    'Runtime/Composition/GameBoardRefresh.cs', 'Runtime/Composition/GameHostLifecycle.cs',
    'Runtime/Composition/GameViewModules.cs', 'Runtime/GameController.cs',
    'Runtime/HighActivityDifficultyFloorCoordinator.cs', 'Runtime/ReturningUserSavedLevelCoordinator.cs',
    'Runtime/SkillScore/SkillScoreCoordinator.cs', 'Save/GameSnapshot.cs',
    'UI/Composition/GameInteractionBindingsFactory.cs', 'UI/Composition/GameToolBindingsFactory.cs')}


def _git(root, *args):
    return logs._git(root, '--no-replace-objects', *args)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _candidate(check):
    if (not isinstance(check, dict) or check.get('status') != 'failed' or 'spec' in check
            or check.get('check_id') != CHECK_ID or check.get('scope') != SCOPE):
        return False
    try:
        parts = shlex.split(check.get('command') or '')
        prefixes = ('PATH=/Applications/Xcode.app/Contents/Developer/usr/bin:$PATH',
                    'PATH=/Applications/Xcode.app/Contents/Developer/usr/bin:/opt/homebrew/bin:/usr/bin:/bin')
        if len(parts) > 1 and parts[0] == 'env' and parts[1] in prefixes:
            parts = parts[2:]
        if parts[:2] == ['python3', '-B']:
            parts = [parts[0], *parts[2:]]
        if parts[:5] != ['python3', SCANNER, '--phase', 'p12', '--self-check']:
            return False
        # Output is identity only; the fixed runner never executes this path.
        return len(parts) == 5 or (len(parts) == 7 and parts[5] == '--output'
            and parts[6].startswith('/private/tmp/') and '\n' not in parts[6])
    except (TypeError, ValueError):
        return False


def _requires_repair(text):
    previous = False
    for part in re.split(r'([。；;，,\n])', str(text or '')):
        if part in {'。', '；', ';', '，', ',', '\n'}:
            if part not in {'，', ','}:
                previous = False
            continue
        inherited = previous and bool(re.match(
            r'\s*(?:(?:该|此|这个|这项|本项)?(?:检查|验证|校验)(?:器|项|结果)?\s*)?'
            r'(?:必须|确保|保证|要求|需要|务必|应当|修复|修正|纠正)', part))
        target = bool(_TARGET.search(part)) or inherited
        previous = bool(_TARGET.search(part))
        repair_clause = re.sub(r'(?:不要求|不需要|无需|不用|不必|不|未)(?:再|擅自|强制)?'
                               r'(?:修复|修正|纠正|修改|重构|重写|确保|保证)', '', part)
        if target and _REPAIR.search(repair_clause):
            return True
        if re.search(r'(?:全部|所有).{0,8}(?:检查|验证器).{0,12}(?:必须|要求|确保|需要|务必|应当).{0,8}通过', part):
            return True
    return False


def scope_requires_legacy_structure(task):
    """The explicitly approved historical-mapping exclusion is mandatory."""
    try:
        record = approved_plan.context(task)
        if (record.get('status') != 'approved_saved_body' or task_rules.validate_binding(task)
                or not task_rules.current_digest(task) or _SCOPE_PERMISSION not in record['body']):
            return True
        contract = task['ruleContract']
        if not {'HRX-DELIVERY', 'HOST-02', 'HOST-06'}.issubset({row['id'] for row in contract['rules']}):
            return True
        if any(row.get('check_id') == CHECK_ID and row.get('required') for row in contract['checks']):
            return True
        plan = task['plan'].get('result') or {}
        values = [task.get('title', ''), *plan.get('scope', []), *plan.get('acceptance', []), record['body']]
        values += [str(row.get('statement', '')) + ' ' + str(row.get('expected_behavior', ''))
                   for row in contract['rules']]
        values += [str(row.get('scope', '')) + ' ' + str(row.get('pass_criteria', ''))
                   for row in contract['checks'] if row.get('required')]
        for event in latest_user_inputs(task, limit=40):
            values += [str(event.get('note') or ''), *map(str, (event.get('answers') or {}).values())]
        return any(_requires_repair(value) for value in values)
    except (OSError, ValueError, TypeError, KeyError):
        return True


def _task_start(task):
    receipt = str(task.get('worktree', {}).get('output') or '')
    refs = re.findall(r'^  HEAD: ([a-f0-9]{40})$', receipt, re.M)
    if refs != [TASK_START]:
        raise ValueError('Missing immutable worktree creation receipt')
    return refs[0]


def _tools(root):
    values = {path: logs._safe_path(root, path).read_bytes() for path in TRUSTED_INPUTS}
    if any(hashlib.sha256(value).hexdigest() != TRUSTED_INPUTS[path] for path, value in values.items()):
        raise ValueError('Changed historical checker dependency')
    return {path: value.decode('utf-8') for path, value in values.items()}


def _state(path):
    if path.is_symlink():
        return ['symlink', os.readlink(path)]
    if not path.exists():
        return ['absent']
    if path.is_dir():
        return ['directory']
    return [hashlib.sha256(path.read_bytes()).hexdigest(), bool(path.stat().st_mode & 0o111)]


def _snapshot(root):
    # Include ignored/new C# and meta files: p12's directory and GUID scans can
    # observe them even when the normal Git content fingerprint cannot.
    if (root / 'Assets').is_symlink():
        raise ValueError('Unbounded Assets root symlink')
    assets = {}
    for directory, dirs, files in os.walk(root / 'Assets', followlinks=False):
        dirs.sort()
        for name in sorted(dirs + files):
            path = Path(directory) / name
            if path.is_symlink():
                raise ValueError('Unbounded Assets symlink')
            if name.endswith(('.cs', '.meta')) and path.is_file():
                assets[str(path.relative_to(root))] = _state(path)
    # A caller may already be in a read-projection cache scope. Never reuse it
    # for the pre/post execution comparison or a cached notice's freshness.
    with verification_results.source_snapshot_scope():
        source = verification_results.source_fingerprint(root)
    return {'source': source, 'assets': _digest(assets),
            'asset_states': assets, 'index': hashlib.sha256(_git(root, 'ls-files', '--stage', '-z')).hexdigest(),
            'head': _git(root, 'rev-parse', 'HEAD').decode().strip()}


def _runner_digest():
    return _digest([_RUNNER, TRUSTED_INPUTS, _EXPECTED_ERRORS, sorted(_TASK_PATHS), TASK_START, CHECK_ID, SCOPE])


def _observe(root, tools, start):
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(('PYTHON', 'GIT_')) and key != 'RIPGREP_CONFIG_PATH'}
    # Desktop workers inherit launchd's minimal PATH. The fixed meta scanner
    # needs rg, bundled by the app outside those system directories.
    search_dirs = ['/Applications/Xcode.app/Contents/Developer/usr/bin', '/usr/bin', '/bin',
                   '/opt/homebrew/bin', '/usr/local/bin',
                   '/Applications/ChatGPT.app/Contents/Resources/codex-cli/codex-path',
                   '/Applications/Codex.app/Contents/Resources/codex-cli/codex-path']
    env['PATH'] = os.pathsep.join(path for path in search_dirs if Path(path).is_dir())
    with tempfile.TemporaryDirectory(prefix='pfc-hrx-observation-') as temporary:
        payload = {'root': str(root), 'temporary': temporary, 'tools': tools, 'start': start}
        proc = subprocess.run([sys.executable, '-I', '-B', '-c', _RUNNER], cwd=temporary, env=env,
            input=json.dumps(payload).encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180, check=False)
    if proc.returncode or proc.stderr or len(proc.stdout) > 2000000:
        raise ValueError('Incomplete bounded HRX observation')
    return json.loads(proc.stdout)


def _valid_observation(observed):
    rows = observed.get('checks') or []
    if len(rows) != 6 or observed.get('exit_code') != 1:
        return False
    by_name = {row['name']: row for row in rows}
    if {name: row['status'] for name, row in by_name.items()} != {
        'source-contracts': 'FAIL', 'tool-locations': 'FAIL', 'production-scope': 'FAIL',
        'meta': 'PASS', 'frozen-evidence': 'PASS', 'negative-controls': 'BLOCKED'}:
        return False
    for name, message in _EXPECTED_ERRORS.items():
        if by_name[name]['output'].rstrip().splitlines()[-1] != 'AssertionError: ' + message:
            return False
    if observed.get('first_errors') != {
        'source-current': _EXPECTED_ERRORS['source-contracts'], 'source-before': _EXPECTED_ERRORS['source-contracts'],
        'r4-current': _EXPECTED_ERRORS['tool-locations'], 'r4-before': _EXPECTED_ERRORS['tool-locations']}:
        return False
    drift = observed['current_drift']
    error = 'AssertionError: Reviewed integration scope drift:\n' + '\n'.join(drift)
    if not by_name['production-scope']['output'].rstrip().endswith(error):
        return False
    if by_name['negative-controls']['output'] != 'Prerequisite did not pass: source-contracts':
        return False
    log = observed.get('log', '')
    return (observed.get('attribution_ref') == TASK_START
        and set(observed['task_overlap']) == _TASK_PATHS
        and set(observed['additional_drift']) <= _TASK_PATHS
        and not observed['removed_drift']
        and set(observed['unchanged_inherited']) == set(drift) - _TASK_PATHS
        and set(observed['unchanged_inherited']) <= set(observed['historical_input_drift'])
        and '13 exact owners, 26 seam/remainder mutations rejected' in log
        and '6 semantic mutations rejected' in log
        and '10 DDA source/priority/freeze mutations rejected' in log)


def classify(task, result, context, round_paths=()):
    try:
        checks = [row for row in result.get('verification') or [] if _candidate(row)]
        if not checks or not task.get('id') or scope_requires_legacy_structure(task):
            return None
        basis = {key: str(context.get(key) or '') for key in logs.BASIS_KEYS}
        if not all(basis[key] for key in ('worktree', 'head', 'code_digest', 'plan_digest')):
            return None
        root = Path(basis['worktree']).resolve()
        if root != Path(task['worktree']['path']).resolve():
            return None
        start, tool_sources = _task_start(task), _tools(root)
        before = _snapshot(root)
        if before['head'] != basis['head'] or _git(root, 'diff', '--cached', '--name-only').strip():
            return None
        observed = _observe(root, tool_sources, start)
        if not _valid_observation(observed):
            return None
        after = _snapshot(root)
        if before != after or _tools(root) != tool_sources:
            return None
        states = {path: _state(root / path) for path in set(observed['reads']) | set(observed['protected'])}
        if any(states[path] != state for path, state in observed['reads'].items()):
            return None
        return {'kind': KIND, 'task_id': str(task['id']), 'basis': basis, 'runner_sha256': _runner_digest(),
            'task_baseline': start, 'snapshot': {key: value for key, value in after.items() if key != 'asset_states'},
            'input_states': states, 'observations': {key: value for key, value in observed.items() if key != 'reads'},
            'checks': [{'check_id': row['check_id'], 'scope': row['scope'], 'command': row['command'],
                        'signature': logs._signature(row)} for row in checks],
            'check_ids': [row['check_id'] for row in checks], 'affected_paths': observed['current_drift'],
            'evidence': [
                '服务端固定 p12 扫描器重跑六项：三项失败、两项通过、原负例因前置失败仍未执行；原失败未改写为通过。',
                'source-contracts 与 R4 首错在 current 和工作树创建起点重现；其非任务接缝输入保持任务起点内容。',
                f"范围归因：任务起点 {len(observed['historical_input_drift'])} 项偏差；当前 {len(observed['current_drift'])} 项，其中 {len(observed['unchanged_inherited'])} 项未变，13 项为获批接缝（新增旧映射偏差 {len(observed['additional_drift'])} 项）。",
                '13 个接缝与任务前完整文件余部独立比对通过，26 个接缝/余部反例被拒；局部迁移适配 6 个及 DDA 10 个反例被拒。',
                '依据批准 Plan 的旧结构历史映射适用范围单独记录；后续旧映射断言、原 36 个负例、独立 Review 和人工验收不宣称通过。']}
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return None


def matches(check, assessment, context):
    return bool(_candidate(check) and isinstance(assessment, dict) and assessment.get('kind') == KIND
        and assessment.get('runner_sha256') == _runner_digest()
        and logs.matches(check, {**assessment, 'kind': logs.KIND}, context))


def current_inputs_match(assessment, root):
    try:
        root = Path(root).resolve()
        if (not isinstance(assessment, dict) or assessment.get('kind') != KIND
                or assessment.get('runner_sha256') != _runner_digest()
                or root != Path(assessment['basis']['worktree']).resolve()):
            return False
        _tools(root)
        current = _snapshot(root)
        return (assessment['snapshot'] == {key: value for key, value in current.items() if key != 'asset_states'}
            and not _git(root, 'diff', '--cached', '--name-only').strip()
            and all(_state(root / path) == state for path, state in assessment['input_states'].items()))
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return False
