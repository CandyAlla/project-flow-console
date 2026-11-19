"""Task-local evidence for an unchanged ending-animation baseline, never a pass.

Only two reviewed source checkers run. The original ending suite stays failed;
a separate diagnostic retains its six known idle failures and executes every
other assertion. This is a scope observation, not a repair or runtime acceptance.
"""
from __future__ import annotations

import hashlib
import ast
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
from typing import Any

import baseline_log_checks as logs
from blocker_recovery import latest_user_inputs

KIND = 'unrelated_ending_animation_baseline'
SCANNER = 'Tools/verify_level_ending_review.py'
PREFILL = 'Tools/verify_post_level_ten_prefill.py'
TRUSTED_SCANNER_SHA256 = {
    '966a97964c00906330f83647a13c15e3f30caae65eabeb913dcdb7b5c4d2a288',
    'ae4a0479c605528ecd70e0c395da47b6244be8ede373ff717f1effb6b2c5169a',
    # Adds Board_Review_Show visibility, range and once-only assertions. Its
    # PawdokuEvents input was already bound; no new unobserved reads are allowed.
    '77a46975b8e1882d8b961ad2c124aaa13cf87fe44885496afee2f596fc5c059c',
}
PREFILL_ORDER_SHA256 = '75197c75298ac1e07ee4f5c6e0c1755be522959f3a3b530e416cc36cb2c1bcb1'
PREFILL_APPROVED_BASE = '78e747ebb6c4a18c069a7093256e37ca5ac44a74'
TRUSTED_PREFILL_SHA256 = {
    '35830a6ce6b57a51694bb7fbc6704e9633f14538dbe68e2e811fc83c6dd5c88f',
    '150c16c89d3275a9b4766f4b5f60637e41f163d1dcf225fe59cb3b3552e9429e',
    PREFILL_ORDER_SHA256,
}
BASELINE = '5de197d95c60ec20465f15a99103569f672ebf78'
HUB = Path('/Applications/Unity/Hub/Editor')
TOOL_FALLBACKS = {
    'rg': (Path('/Applications/ChatGPT.app/Contents/Resources/codex-cli/codex-path/rg'),),
    'git': (Path('/usr/bin/git'),),
}
IDLES = ('1_Cool', '1_Speed', '1_ThumbsUp', '1_Idea', '1_Cheer', '1_Determined')
SCOPE_PARTS = {'结算规则', 'prefab引用', 'spineidle', '快照断言', '快照版本断言', '后续断言'}
IDLE_ASSERT = 'assert bytes([len(idle)+1])+idle.encode() in binary, idle'
_GAME = 'Assets/Scripts/MainGame/'
_AB = 'Assets/Scripts/GameFoundation/ABTest/'
# The merged validator compares the pre-existing draw sequence against its
# incoming 1.18.0 parent, while every other comparison retains BASELINE. Only
# this reviewed file/revision pair is added, and only for that exact validator.
# Older checkouts must not acquire a dependency on a commit they never used.
PREFILL_EXTRA_BASELINES = {
    '150c16c89d3275a9b4766f4b5f60637e41f163d1dcf225fe59cb3b3552e9429e': (
        ('e52b39fb20df1b792cc7ae7ccd6ddc4d88ec8f79', _AB + 'ABTestMgr.Pawdoku.cs'),
    ),
    PREFILL_ORDER_SHA256: (
        ('e52b39fb20df1b792cc7ae7ccd6ddc4d88ec8f79', _AB + 'ABTestMgr.Pawdoku.cs'),
        (PREFILL_APPROVED_BASE, _AB + 'ABTestMgr.Pawdoku.cs'),
    ),
}
PREFILL_OWNER = _GAME + 'Core/OpeningPrefillSelector.cs'
BASELINE_PATHS = tuple(_GAME + p for p in (
    'Runtime/GameController.cs', 'Core/LinearOpeningPrefillPolicy.cs', 'Core/GameCore.cs',
    'Core/HintEngine.cs', 'Analytics/PawdokuLevelAnalyticsContext.cs')) + (_AB + 'ABTestMgr.Pawdoku.cs',)
# Reviewed consumed inputs; directory-discovered inputs are added by _manifest.
PROTECTED = ('Assets/Res/FolderMode/UI/GamePanel/LevelEndingReview.prefab',
 'Assets/Res/FolderMode/UI/PVP/Animation/anim_PVP_Emoji/anim_PVP_Emoji_SkeletonData.asset',
 'Assets/Res/FolderMode/UI/PVP/Animation/anim_PVP_Emoji/anim_PVP_Emoji.skel.bytes',
 'Assets/Res/FolderMode/UI/PVP/Animation/anim_PVP_Emoji/anim_PVP_Emoji.atlas.txt',
 'Assets/Scripts/MainGame/UI/LevelEndingReviewView.cs',
 'Assets/Scripts/MainGame/Runtime/ResultPresentation/GameResultPresentationCoordinator.cs',
 'Assets/Scripts/MainGame/Runtime/LevelEndingReviewAttemptState.cs',
 'Assets/Scripts/MainGame/Save/LevelEndingReviewHistoryStore.cs',
 'Assets/Scripts/MainGame/Core/LevelEndingReviewPolicy.cs',
 'Assets/Scripts/GameFoundation/ABTest/ABTestMgr.Pawdoku.Finalized.cs',
 'Assets/Scripts/MainGame/Runtime/GameView.cs',
 'Assets/Scripts/MainGame/UI/BoardEnterAnimations/PrefilledOtterEnterPresentation.cs',
 'Assets/Scripts/MainGame/UI/BoardEnterAnimations/BoardEnterPresentationView.cs',
 'ProjectSettings/ProjectVersion.txt',
 'Packages/manifest.json',
 'Packages/packages-lock.json',
 'Assets/Scripts/MainGame/Runtime/Composition/GameViewModules.cs',
 'Assets/Scripts/MainGame/Runtime/Composition/GameBoardRefresh.cs',
 'Assets/Scripts/MainGame/Runtime/GamePanelEntry/GameOpeningPresentationBinding.cs',
 'Assets/Scripts/MainGame/Runtime/BoardView.cs',
 'Assets/Scripts/MainGame/UI/BoardAnimal/BoardAnimalPresentation.cs',
 'Assets/Scripts/MainGame/UI/Composition/BoardRenderingBindingsFactory.cs')
INPUT_PATHS = ('Assets/Res/FolderMode/UI/GamePanel/GamePanel.prefab',
 'Assets/Res/FolderMode/UI/GamePanel/LevelEndingReview.prefab',
 'Assets/Res/FolderMode/UI/PVP/Animation/anim_PVP_Emoji/anim_PVP_Emoji.atlas.txt',
 'Assets/Res/FolderMode/UI/PVP/Animation/anim_PVP_Emoji/anim_PVP_Emoji.skel.bytes',
 'Assets/Res/FolderMode/UI/PVP/Animation/anim_PVP_Emoji/anim_PVP_Emoji_SkeletonData.asset',
 'Assets/Scripts/GameFoundation/ABTest/ABTestEvent.cs',
 'Assets/Scripts/GameFoundation/ABTest/ABTestMgr.Pawdoku.Finalized.cs',
 'Assets/Scripts/GameFoundation/ABTest/ABTestMgr.Pawdoku.Shared.cs',
 'Assets/Scripts/GameFoundation/ABTest/ABTestMgr.Pawdoku.cs',
 'Assets/Scripts/MainGame/Analytics/PawdokuEvents.cs',
 'Assets/Scripts/MainGame/Analytics/PawdokuLevelAnalyticsContext.cs',
 'Assets/Scripts/MainGame/Core/GameCore.cs',
 'Assets/Scripts/MainGame/Core/HintEngine.cs',
 'Assets/Scripts/MainGame/Core/LevelEndingReviewPolicy.cs',
 'Assets/Scripts/MainGame/Core/LinearOpeningPrefillPolicy.cs',
 'Assets/Scripts/MainGame/Core/OpeningPrefillEligibility.cs',
 'Assets/Scripts/MainGame/Core/OpeningPrefillSelector.cs',
 'Assets/Scripts/MainGame/Runtime/BoardView.cs',
 'Assets/Scripts/MainGame/Runtime/Composition/GameBoardRefresh.cs',
 'Assets/Scripts/MainGame/Runtime/Composition/GameViewModules.cs',
 'Assets/Scripts/MainGame/Runtime/GameController.cs',
 'Assets/Scripts/MainGame/Runtime/GamePanelEntry/GameOpeningPresentationBinding.cs',
 'Assets/Scripts/MainGame/Runtime/GameView.cs',
 'Assets/Scripts/MainGame/Runtime/LevelEndingReviewAttemptState.cs',
 'Assets/Scripts/MainGame/Runtime/OpeningPrefillAttemptState.cs',
 'Assets/Scripts/MainGame/Runtime/ResultPresentation/GameResultPresentationCoordinator.cs',
 'Assets/Scripts/MainGame/Save/GameSnapshot.cs',
 'Assets/Scripts/MainGame/Save/LevelEndingReviewHistoryStore.cs',
 'Assets/Scripts/MainGame/UI/BoardAnimal/BoardAnimalPresentation.cs',
 'Assets/Scripts/MainGame/UI/BoardEnterAnimations/BoardEnterPresentationView.cs',
 'Assets/Scripts/MainGame/UI/BoardEnterAnimations/PrefilledOtterEnterPresentation.cs',
 'Assets/Scripts/MainGame/UI/Composition/BoardRenderingBindingsFactory.cs',
 'Assets/Scripts/MainGame/UI/DevTools/DebugPanel.cs',
 'Assets/Scripts/MainGame/UI/LevelEndingReviewView.cs',
 'Assets/Scripts/MainGame/UI/PVP/PvpGamePanel.cs',
 'Assets/Scripts/MainGame/UI/PVP/PvpResultPanel.cs',
 'Assets/Scripts/MainGame/UI/WinPanel.cs',
 'Assets/Scripts/MainGame/UI/WinPanelNew.cs',
 'Assets/Scripts/MainGame/UI/WinPanelV2.cs',
 'Packages/manifest.json',
 'Packages/packages-lock.json',
 'ProjectSettings/ProjectVersion.txt',
 'Tools/verify_level_ending_review.py',
 'Tools/verify_post_level_ten_prefill.py')


# This exact historical checker assumes no experiment can ever be appended
# after Prefill. Preserve the raw failure and separately check the actual
# contract: the entire approved prefix (including preprocessor structure and
# prior draws) is unchanged, Prefill is unique, later registrations may follow.
# Only the reviewed function and its obsolete negative example are replaced.
_PREFILL_ORDER_OLD = r'''
def ab_contract(source):
    current = body(source, 'void GroupNewUserABTest()')
    old_calls = body(baseline(AB + 'ABTestMgr.Pawdoku.cs', AB_BASELINE), 'void GroupNewUserABTest()')
    calls = re.findall(r'\b(TEST_\w+_Event)\(\)', current)
    assert calls[-1] == 'TEST_V118_Prefill_Event'
    assert norm(current.replace('TEST_V118_Prefill_Event();', '')) == norm(old_calls)
'''
_PREFILL_ORDER_CONTRACT = r'''
def ab_contract(source):
    call = 'TEST_V118_Prefill_Event();'
    uncommented = re.sub(r'/\*.*?\*/', '', source, flags=re.S)
    current = norm(body(uncommented, 'void GroupNewUserABTest()'))
    incoming = norm(body(baseline(AB + 'ABTestMgr.Pawdoku.cs', AB_BASELINE), 'void GroupNewUserABTest()'))
    approved = norm(body(baseline(AB + 'ABTestMgr.Pawdoku.cs', '78e747ebb6c4a18c069a7093256e37ca5ac44a74'), 'void GroupNewUserABTest()'))
    assert call not in incoming, 'incoming baseline already registers Prefill'
    assert approved == incoming + call, 'approved prefix differs from incoming sequence'
    assert norm(uncommented).count(call) == current.count(call) == 1, 'Prefill registration must be unique to new-user owner'
    assert current.startswith(approved), 'approved draw sequence or Prefill order changed'
'''
_PREFILL_ORDER_OLD_MUTATION = r"""(ab_contract, ab.replace('            TEST_V118_Prefill_Event();', '            TEST_V118_Prefill_Event();\n            TEST_Another_Event();'))"""
_PREFILL_ORDER_MUTATIONS = r'''
[
    (ab_contract, ab.replace('TEST_V118_Prefill_Event();', '', 1)),
    (ab_contract, ab.replace('TEST_V118_Prefill_Event();', 'TEST_V118_Prefill_Event();TEST_V118_Prefill_Event();', 1)),
    (ab_contract, ab.replace('TEST_V118_Prefill_Event();', 'TEST_Unexpected_Event();TEST_V118_Prefill_Event();', 1)),
    (ab_contract, ab.replace('TEST_V118_Prefill_Event();', '', 1).replace('TEST_ClearSavedLevel_Event();', 'TEST_ClearSavedLevel_Event();TEST_V118_Prefill_Event();', 1)),
    (ab_contract, ab.replace('TEST_ClearSavedLevel_Event();', '', 1)),
    (ab_contract, ab.replace('TEST_ClearSavedLevel_Event();', 'TEST_SWAP_TMP();', 1).replace('TEST_Hint_V115_Event();', 'TEST_ClearSavedLevel_Event();', 1).replace('TEST_SWAP_TMP();', 'TEST_Hint_V115_Event();', 1)),
    (ab_contract, ab.replace('#if UNITY_IOS || UNITY_ANDROID', '#if UNITY_ANDROID', 1)),
]
'''


def _prefill_order_source(source: bytes) -> bytes:
    """A fixed, read-only diagnostic; never execute unreviewed checker bytes."""
    if hashlib.sha256(source).hexdigest() != PREFILL_ORDER_SHA256:
        raise ValueError('Unreviewed prefill order diagnostic')
    tree = ast.parse(source)
    old = ast.parse(_PREFILL_ORDER_OLD).body[0]
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'ab_contract']
    if len(functions) != 1 or ast.dump(functions[0], include_attributes=False) != ast.dump(old, include_attributes=False):
        raise ValueError('Prefill order contract changed')
    groups = [node for node in tree.body if isinstance(node, ast.Assign)
              and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and node.targets[0].id == 'mutations']
    obsolete = ast.parse(_PREFILL_ORDER_OLD_MUTATION, mode='eval').body
    if len(groups) != 1 or not isinstance(groups[0].value, ast.List):
        raise ValueError('Prefill negative examples changed')
    examples = groups[0].value.elts
    positions = [n for n, item in enumerate(examples)
                 if ast.dump(item, include_attributes=False) == ast.dump(obsolete, include_attributes=False)]
    if len(positions) != 1:
        raise ValueError('Prefill append negative example changed')
    tree.body[tree.body.index(functions[0])] = ast.parse(_PREFILL_ORDER_CONTRACT).body[0]
    position = positions[0]
    examples[position:position + 1] = ast.parse(_PREFILL_ORDER_MUTATIONS, mode='eval').body.elts
    # All original business assertions and both other negative examples remain
    # in this AST. Instrumented execution below requires reaching every site.
    return ast.unparse(ast.fix_missing_locations(tree)).encode()


def _animation_requirement(text: str) -> bool:
    if re.search(r'(?:所有|全部|全套).{0,8}(?:自动检查|静态检查|验证器).{0,12}(?:必须|要求).{0,6}通过', text):
        return True
    for part in re.split(r'[，。；;\n]|但是|不过|然而|但|同时|并且', text):
        if not re.search(r'结算|动画|idle|LevelEnding|1_(?:Cool|Speed|ThumbsUp|Idea|Cheer|Determined)', part, re.I):
            continue
        # Negation applies to its own repair verb, never an entire mixed sentence.
        part = re.sub(r'(?:不|无需|不用|不要|不必)(?:再)?(?:修改|新增|修复|调整|管)', '', part)
        if re.search(r'修复|修好|补齐|新增|替换|调整|(?:必须|要求|需要).{0,15}通过|全部.{0,15}通过', part):
            return True
    return False


def scope_requires_ending_assets(task: dict[str, Any]) -> bool:
    """An approved prefill scope plus an actual explicit user exclusion is required."""
    try:
        record = task.get('plan') or {}
        plan = record.get('result') or {}
        if not record.get('approved') or plan.get('delivery_kind') != 'implementation':
            return True
        source = str(record.get('markdown') or plan.get('markdown') or '')
        if record.get('finalPath'):
            path = Path(record['finalPath'])
            if not path.is_absolute():
                path = Path((task.get('worktree') or {}).get('path') or '') / path
            source = path.read_text(encoding='utf-8')
        fields = [str(task.get('title') or ''), *list(plan.get('scope') or []), *list(plan.get('acceptance') or []),
                  *logs._normative_plan_lines(source)]
        if not re.search(r'预填|prefill', str(task.get('title') or ''), re.I):
            return True
        if not any(re.search(r'预填|prefill', str(value), re.I) for value in plan.get('scope') or []):
            return True
        if any(_animation_requirement(str(value)) for value in fields):
            return True
        for event in latest_user_inputs(task, limit=40):
            values = [str(event.get('note') or ''), *[str(v) for v in (event.get('answers') or {}).values()]]
            # Conflicting instructions within one event never grant an exemption.
            if any(_animation_requirement(value) for value in values):
                return True
            if any(re.search(r'(?:沿用|复用|用现在的|使用现有的|用现有的|用既有的).{0,12}海獭.{0,8}(?:出现|开局).{0,4}动画', value)
                   and not re.search(r'是否|能否|可否|不是|并非|\?|？', value) for value in values):
                return False
        return True
    except (OSError, ValueError, TypeError):
        return True


def _candidate(check: Any) -> bool:
    if not isinstance(check, dict) or check.get('status') != 'failed' or 'spec' in check:
        return False
    if check.get('check_id') != 'level_ending_review_static' or not _known_scope(check.get('scope')):
        return False
    try:
        return shlex.split(check.get('command') or '') in (["python3", SCANNER], ["python3", "-B", SCANNER])
    except (ValueError, TypeError):
        return False


def _known_scope(value: Any) -> bool:
    """Recognize the fixed static check's components, never runtime platforms.

    Scope text remains verbatim in the assessment signature. This only accepts
    reorderings/separators of known coverage, not arbitrary similar prose.
    """
    if not isinstance(value, str):
        return False
    pieces = re.split(r'[、,，;；/|]|以及|及|和', value)
    parts = [re.sub(r'\s+', '', part).casefold() for part in pieces]
    return bool(parts and all(part in SCOPE_PARTS for part in parts)
                and {'结算规则', 'prefab引用'}.issubset(parts))


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _env() -> dict[str, str]:
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(('GIT_', 'PYTHON', 'RIPGREP_'))}
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_OPTIONAL_LOCKS='0')
    return env


def _executable(name: str) -> str:
    """Resolve a reviewed tool, including the desktop service's narrower PATH.

    Never interpret an empty lookup as the current directory. No workspace
    search, shell command or model-provided executable is accepted here.
    """
    if name not in TOOL_FALLBACKS:
        raise ValueError('Unknown checker tool')
    for value in (shutil.which(name), *TOOL_FALLBACKS[name]):
        if not value:
            continue
        path = Path(value)
        if not path.is_absolute():
            continue
        try:
            resolved = path.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if resolved.is_file() and os.access(resolved, os.X_OK):
            return str(resolved)
    raise ValueError('Required read-only checker tool is unavailable: ' + name)


def _command(argv: list[str], root: Path) -> list[str]:
    """Only the pinned checkers' read operations; never accept a model command."""
    if (len(argv) == 4 and argv[:2] == ['rg', '-l'] and argv[3] == 'Assets/Res'
            and re.fullmatch(r'LEVELENDING_REVIEW_DESC_[1-6]', argv[2])):
        return [_executable('rg'), *argv[1:], '--no-config', '--no-ignore-parent', '--no-ignore-global']
    if (len(argv) == 6 and argv[:4] == ['rg', '-l', '--glob', '*.meta'] and argv[5] == 'Assets'
            and re.fullmatch(r'\^guid: [a-f0-9]{32}\$', argv[4])):
        return [_executable('rg'), *argv[1:], '--no-config', '--no-ignore-parent', '--no-ignore-global']
    if len(argv) == 3 and argv[:2] == ['git', 'show']:
        allowed = {BASELINE + ':' + p for p in BASELINE_PATHS} | set(_extra_baselines(root))
        if argv[2] in allowed:
            return [_executable('git'), *argv[1:]]
    raise ValueError('Unexpected checker subprocess')


def _extra_baselines(root: Path) -> tuple[str, ...]:
    digest = hashlib.sha256(logs._safe_path(root, PREFILL).read_bytes()).hexdigest()
    if digest not in TRUSTED_PREFILL_SHA256:
        raise ValueError('Unknown prefill validator input profile')
    return tuple(revision + ':' + path for revision, path in PREFILL_EXTRA_BASELINES.get(digest, ()))


def _read_hash(path: Path) -> str:
    if not path.is_file() or path.resolve() != path:
        raise ValueError('Missing or linked checker input')
    return hashlib.sha256(str(path.lstat().st_mode).encode() + path.read_bytes()).hexdigest()


def _manifest(root: Path) -> dict[str, Any]:
    paths = {logs._safe_path(root, value) for value in INPUT_PATHS}
    for path in (root / 'Assets').rglob('*'):
        if path.is_symlink():
            raise ValueError('Linked asset discovery input')
        if path.is_file() and (path.suffix == '.meta' or path.name in {'.gitignore', '.ignore', '.rgignore'}):
            paths.add(path)
    for name in ('.gitignore', '.ignore', '.rgignore'):
        if (root / name).exists():
            paths.add(root / name)
    exclude = Path(logs._git(root, 'rev-parse', '--git-path', 'info/exclude').decode().strip())
    if not exclude.is_absolute():
        exclude = root / exclude
    exclude = exclude.resolve()
    if exclude.exists():
        paths.add(exclude)
    embedded = root / 'Packages/com.unity.ugui'
    candidates = sorted((root / 'Library/PackageCache').glob('com.unity.ugui@*'))
    version = re.search(r'^m_EditorVersion: ([^\s/\\]+)$', (root / 'ProjectSettings/ProjectVersion.txt').read_text(), re.M)
    if version:
        candidates.append(HUB / version[1] / 'Unity.app/Contents/Resources/PackageManager/BuiltInPackages/com.unity.ugui')
    candidates.append(embedded)
    package_state = {}
    for path in candidates:
        if path.is_symlink() or path.exists() and path.resolve() != path:
            raise ValueError('Linked package input')
        package_state[str(path)] = path.exists()
        for relative in ('package.json', 'Runtime/UGUI/UI/Core/Image.cs.meta'):
            if (path / relative).exists():
                paths.add(path / relative)
    commands = [['rg', '-l', f'LEVELENDING_REVIEW_DESC_{n}', 'Assets/Res'] for n in range(1, 7)]
    commands += [['git', 'show', BASELINE + ':' + path] for path in BASELINE_PATHS]
    commands += [['git', 'show', reference] for reference in _extra_baselines(root)]
    # The prefill checker searches the three current GUIDs, including untracked metas.
    for value in ('Core/OpeningPrefillEligibility.cs', 'Core/OpeningPrefillSelector.cs', 'Runtime/OpeningPrefillAttemptState.cs'):
        path = root / (_GAME + value + '.meta')
        guid = re.search(r'^guid: ([a-f0-9]{32})$', path.read_text(), re.M)
        if not guid:
            raise ValueError('Missing prefill GUID')
        commands.append(['rg', '-l', '--glob', '*.meta', '^guid: ' + guid[1] + '$', 'Assets'])
    command_state = {}
    for argv in commands:
        result = subprocess.run(_command(argv, root), cwd=root, env=_env(), capture_output=True, timeout=20)
        if result.returncode or result.stderr:
            raise ValueError('Required read command did not complete')
        # ripgrep searches in parallel; file order is not part of these checks.
        output = '\n'.join(sorted(result.stdout.decode().splitlines())).encode() if argv[0] == 'rg' else result.stdout
        command_state[json.dumps(argv)] = hashlib.sha256(output).hexdigest()
        if argv[0] == 'rg':
            paths.update(logs._safe_path(root, path) for path in result.stdout.decode().splitlines())
    return {'runner_sha256': _runner_digest(), 'files': {str(path): _read_hash(path) for path in sorted(paths)},
            'packages': package_state, 'commands': command_state}


# Execute reviewed bytes, not a path that could change between hash and execution.
# The hook forbids writes and unlisted reads/subprocesses; no project imports run.
_RUNNER = r'''
import ast, contextlib, hashlib, io, itertools, json, os, pathlib, re, subprocess, sys
payload = json.load(sys.stdin)
source, filename = payload['source'], payload['filename']
original_run = subprocess.run
commands = payload['commands']
def run(args, *a, **kw):
    key = json.dumps(args)
    if key not in commands or a or kw.get('shell') or kw.get('input') or kw.get('env'):
        raise ValueError('unreviewed subprocess')
    kw['cwd'] = payload['root']
    kw['timeout'] = 20
    return original_run(commands[key], **kw)
subprocess.run = run
def check_output(args, **kw):
    kw['stdout'] = subprocess.PIPE
    kw['check'] = True
    return run(args, **kw).stdout
subprocess.check_output = check_output
allowed_reads = set(payload['reads'])
allowed_commands = list(commands.values())
def audit(event, args):
    if event == 'open' and isinstance(args[0], (str, bytes, os.PathLike)):
        path = str(pathlib.Path(os.fsdecode(args[0])).resolve())
        mode, flags = args[1], args[2]
        if (isinstance(mode, str) and any(x in mode for x in 'wax+')) or flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
            raise ValueError('checker write forbidden')
        if path not in allowed_reads:
            raise ValueError('unbound checker read: ' + path)
    if event == 'subprocess.Popen' and args[1] not in allowed_commands:
        raise ValueError('unreviewed child process')
    if event in {'os.remove','os.rename','os.mkdir','os.rmdir','os.symlink','os.link','os.chmod','os.truncate','os.utime','os.system'}:
        raise ValueError('checker mutation forbidden')
sys.addaudithook(audit)
tree = ast.parse(source, filename=filename)
failures = []
assertions = [node for node in ast.walk(tree) if isinstance(node, ast.Assert)]
site_ids = {id(node): index for index, node in enumerate(assertions)}
required_sites = set(site_ids.values())
# The reviewed resolver reads the editor version only on the builtin fallback.
# A valid embedded/cache package legitimately never executes that assertion.
# Leave the assertion intact: if fallback is entered it still has to pass.
fallback = ast.dump(ast.parse("not matches and not embedded.exists() and locked.get('source') == 'builtin'", mode='eval').body, include_attributes=False)
editor_check = ast.dump(ast.parse("assert editor, 'missing project Unity editor version'").body[0], include_attributes=False)
for function in tree.body:
    if not isinstance(function, ast.FunctionDef) or function.name != 'resolve_ugui_package':
        continue
    for branch in ast.walk(function):
        if isinstance(branch, ast.If) and ast.dump(branch.test, include_attributes=False) == fallback:
            for node in branch.body:
                if isinstance(node, ast.Assert) and ast.dump(node, include_attributes=False) == editor_check:
                    required_sites.discard(site_ids[id(node)])
reached = set()
if payload['diagnostic'] or payload.get('prefill_order') == 'diagnostic':
    target = ast.dump(ast.parse(payload['idle_assert']).body[0], include_attributes=False)
    matches = [node for node in ast.walk(tree) if isinstance(node, ast.Assert) and ast.dump(node, include_attributes=False) == target] if payload['diagnostic'] else []
    if payload['diagnostic'] and len(matches) != 1:
        raise ValueError('idle assertion must be unique')
    idle_node = matches[0] if matches else None
    expected = [ast.dump(node, include_attributes=False) for node in ast.walk(tree) if isinstance(node, ast.Assert) and node is not idle_node]
    class OnlyIdle(ast.NodeTransformer):
        def visit_Assert(self, node):
            marker = ast.copy_location(ast.Expr(ast.Call(func=ast.Name(id='__record_site', ctx=ast.Load()),
                args=[ast.Constant(value=site_ids[id(node)])], keywords=[])), node)
            statement = node
            if node is idle_node:
                statement = ast.copy_location(ast.Expr(ast.Call(func=ast.Name(id='__record_idle', ctx=ast.Load()),
                    args=[node.test, node.msg], keywords=[])), node)
            return [marker, statement]
    tree = ast.fix_missing_locations(OnlyIdle().visit(tree))
    if expected != [ast.dump(node, include_attributes=False) for node in ast.walk(tree) if isinstance(node, ast.Assert)]:
        raise ValueError('another assertion changed')
def record(condition, name):
    if not condition:
        failures.append(str(name))
def record_site(identity):
    reached.add(identity)
error, complete = None, False
with contextlib.redirect_stdout(io.StringIO()):
    try:
        exec(compile(tree, filename, 'exec'), {'__file__': filename, '__name__': '__main__',
             '__record_idle': record, '__record_site': record_site})
        if (payload['diagnostic'] or payload.get('prefill_order') == 'diagnostic') and not required_sites.issubset(reached):
            raise ValueError('diagnostic did not reach every required original assertion site')
        complete = True
    except BaseException as exc:
        error = {'type': type(exc).__name__, 'message': str(exc)}
        if payload.get('prefill_order') == 'original':
            trace = exc.__traceback__
            while trace:
                if trace.tb_frame.f_code.co_filename == filename:
                    error['line'] = trace.tb_lineno
                trace = trace.tb_next
print(json.dumps({'complete': complete, 'error': error, 'idle_failures': failures}))
raise SystemExit(1 if failures or error else 0)
'''


def _runner_digest() -> str:
    return hashlib.sha256((_RUNNER + _PREFILL_ORDER_CONTRACT + _PREFILL_ORDER_MUTATIONS).encode()).hexdigest()


def _observe(root: Path, path: str, source: bytes, manifest: dict[str, Any], diagnostic: bool,
             *, prefill_order: str = '') -> dict[str, Any]:
    commands = {key: _command(json.loads(key), root) for key in manifest['commands']}
    payload = {'source': source.decode(), 'filename': str(root / path), 'root': str(root),
               'reads': list(manifest['files']), 'commands': commands, 'diagnostic': diagnostic, 'idle_assert': IDLE_ASSERT,
               'prefill_order': prefill_order}
    process = subprocess.run([sys.executable, '-I', '-B', '-c', _RUNNER], cwd=root, env=_env(),
                             input=json.dumps(payload).encode(), capture_output=True, timeout=90)
    if process.stderr or len(process.stdout) > 65536:
        raise ValueError('Incomplete checker observation')
    report = json.loads(process.stdout)
    report['exit_code'] = process.returncode
    return report


def classify(task: dict[str, Any], result: dict[str, Any], context: dict[str, Any], round_paths: Any = ()) -> dict[str, Any] | None:
    try:
        if not task.get('id') or scope_requires_ending_assets(task):
            return None
        basis = {key: str(context.get(key) or '') for key in logs.BASIS_KEYS}
        if not all(basis[key] for key in ('worktree', 'head', 'code_digest', 'plan_digest')):
            return None
        root = Path(basis['worktree']).resolve()
        if root != Path((task.get('worktree') or {}).get('path') or '').resolve():
            return None
        if logs._git(root, 'rev-parse', 'HEAD').decode().strip() != basis['head']:
            return None
        checks = [check for check in result.get('verification') or [] if _candidate(check)]
        if not checks:
            return None
        execution = task.get('execution') or {}
        owned = set(execution.get('taskChangedFiles') or [])
        mixed = set(execution.get('taskMixedChangedFiles') or [])
        excluded = owned | mixed | set(execution.get('roundChangedFiles') or []) | set(round_paths or []) | set(result.get('changed_files') or [])
        if PREFILL_OWNER not in owned - mixed or any(path in excluded for path in PROTECTED):
            return None
        fingerprints = execution.get('taskChangedFileFingerprints') or {}
        for path in owned - mixed:
            if Path(path).suffix in logs._CODE_SUFFIXES and fingerprints.get(path) != _read_hash(logs._safe_path(root, path)):
                return None
        for path in PROTECTED:
            logs._head_bytes(root, basis['head'], path)
        scanner = logs._safe_path(root, SCANNER).read_bytes()
        prefill = logs._safe_path(root, PREFILL).read_bytes()
        if hashlib.sha256(scanner).hexdigest() not in TRUSTED_SCANNER_SHA256 or hashlib.sha256(prefill).hexdigest() not in TRUSTED_PREFILL_SHA256:
            return None
        before = _manifest(root)
        original = _observe(root, SCANNER, scanner, before, False)
        diagnostic = _observe(root, SCANNER, scanner, before, True)
        feature_original = None
        if hashlib.sha256(prefill).hexdigest() == PREFILL_ORDER_SHA256:
            feature_original = _observe(root, PREFILL, prefill, before, False, prefill_order='original')
            # No other first failure can be called the obsolete last-position
            # check, even another AssertionError with an empty message.
            if feature_original not in (
                    {'complete': False, 'error': {'type': 'AssertionError', 'message': '', 'line': 81},
                     'idle_failures': [], 'exit_code': 1},
                    {'complete': True, 'error': None, 'idle_failures': [], 'exit_code': 0}):
                return None
            feature = _observe(root, PREFILL, _prefill_order_source(prefill), before, False, prefill_order='diagnostic')
        else:
            feature = _observe(root, PREFILL, prefill, before, False)
        if original != {'complete': False, 'error': {'type': 'AssertionError', 'message': IDLES[0]}, 'idle_failures': [], 'exit_code': 1}:
            return None
        if diagnostic != {'complete': True, 'error': None, 'idle_failures': list(IDLES), 'exit_code': 1}:
            return None
        if feature != {'complete': True, 'error': None, 'idle_failures': [], 'exit_code': 0}:
            return None
        if _manifest(root) != before or logs._git(root, 'rev-parse', 'HEAD').decode().strip() != basis['head']:
            return None
        observations = {'original': original, 'diagnostic': diagnostic, 'prefill': feature}
        feature_evidence = '固定预填验证器实际 exit=0；全部读取、meta 集合、包来源和只读查询均绑定当前输入。'
        if feature_original is not None:
            observations['prefill_original'] = feature_original
            raw_summary = ('原预填验证器仍 exit=1（第81行绝对末尾限制）' if feature_original['exit_code'] else '原预填验证器实际 exit=0')
            feature_evidence = (raw_summary + '；固定只读诊断确认唯一 Prefill 及全部既有注册前缀不变，'
                                '允许其后追加实验，7项顺序反例和其他原断言全部实际执行完成 exit=0。全部输入和两个历史 AB 基线已绑定。')
        return {'kind': KIND, 'task_id': str(task.get('id') or ''), 'basis': basis, 'runner_sha256': _runner_digest(),
                'checks': [{'check_id': check['check_id'], 'scope': check['scope'], 'command': check['command'],
                            'signature': logs._signature(check)} for check in checks],
                'check_ids': [check['check_id'] for check in checks], 'affected_paths': list(PROTECTED),
                'input_manifest_digest': _digest(before), 'idle_failures': list(IDLES),
                'observations': observations,
                'evidence': ['原结算检查实际 exit=1；独立诊断仅收集六个既有 idle 缺失，其他断言原样执行至末尾，诊断仍 exit=1。',
                             '已批准预填范围及用户明确沿用现有海獭出现动画；开局表现与结算资源/消费者/配置均与 HEAD 一致，未归属本任务。',
                             feature_evidence,
                             '六项 idle 缺失继续保留为真实失败，仅不阻塞本预填任务；独立 Review 和运行验收仍待执行。']}
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return None


def matches(check: dict[str, Any], assessment: Any, context: dict[str, Any]) -> bool:
    return bool(_candidate(check) and isinstance(assessment, dict) and assessment.get('kind') == KIND
                and assessment.get('runner_sha256') == _runner_digest()
                and logs.matches(check, {**assessment, 'kind': logs.KIND}, context))


def current_inputs_match(assessment: Any, root: Path) -> bool:
    try:
        root = Path(root).resolve()
        return bool(isinstance(assessment, dict) and assessment.get('kind') == KIND
                    and assessment.get('runner_sha256') == _runner_digest()
                    and root == Path((assessment.get('basis') or {}).get('worktree') or '').resolve()
                    and assessment.get('input_manifest_digest') == _digest(_manifest(root)))
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return False
