from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import baseline_coin_wallet_checks as wallet
import task_rules


# Audited wallet slice copied into a hermetic fixture; tests never read Pawdoku.
# Other functions and repository modules are deliberately never executed.
SCANNER = r'''
BASE = '3cc8d43fccf98eef047122d1573dd4c85396da2c'
GAME = 'Assets/Scripts/MainGame/'

def read(path):
    return (ROOT / path).read_text()

def body(source, signature):
    start = source.index('{', source.index(signature))
    depth = 1
    for end in range(start + 1, len(source)):
        depth += (source[end] == '{') - (source[end] == '}')
        if depth == 0:
            return source[start + 1:end]
    raise AssertionError('Unclosed method: ' + signature)

def require(condition, message):
    if not condition:
        raise AssertionError(message)

def verify_wallet_and_completion():
    store = read(GAME + 'Save/CoinWalletStore.cs')
    for value in ['Balance', 'RewardedThroughLevel', 'PendingLevel', 'PendingSelectionId', 'PendingLinear', 'Version']:
        require(re.search('\\[JsonProperty\\(Required = Required.Always\\)\\].*\\b' + value + '\\b', store), 'Wallet schema silently accepts missing field: ' + value)
    require(store.count('CPlayerPrefs.SetString(') == 1, 'Wallet is not committed as one record')
    require('WritesSuspendedUntilRestart' in store and 'CPlayerPrefs.GetString(StorageKey) != json' in store, 'Unverified/reset-suspended write must fail')
    load = body(store, 'private static CoinWalletState Load()')
    require('!CPlayerPrefs.HasKey(StorageKey)' in load and 'return null;' in load and ('Save(state' not in load), 'Bad wallet must not be replaced with zero')
    recover = body(store, 'private static void RecoverPending(')
    for guard in ['LastCommittedSelectionId == state.PendingSelectionId', 'SelectionCommitStore.TryGet', 'currentLevel <= state.PendingLevel', 'int.MaxValue - reward']:
        require(guard in recover, 'Missing committed-reward guard: ' + guard)
    require('state.RewardedThroughLevel = level;' in recover and 'ClearPending(state);' in recover and (recover.index('Save(state, notify: false)') < recover.index('CoinEvents.LevelReward(')), 'Reward receipt/balance/event order changed')
    controller = read(GAME + 'Runtime/GameController.cs')
    complete = body(controller, 'public void MarkCompleted()')
    require(complete.index('CoinEconomy.PrepareWin(this);') < complete.index('LevelSelectionService.CommitWin('), 'Pending reward must precede progression commit')
    require(complete.index('CoinEconomy.ResolveWin(this, committed: false);') < complete.index('CoinEconomy.ResolveWin(this, committed: true);'), 'Rejected win can grant reward')
    for path in ['Save/GameSnapshot.cs', 'Save/SaveData.cs', 'Save/SaveService.cs', 'Data/LevelSelection/LevelSelectionService.cs', 'Data/ToolInventory.cs']:
        require(read(GAME + path) == merged_baseline.protected_source(GAME + path, BASE), 'Legacy data/selection owner changed: ' + path)
    policy = read(GAME + 'Core/CoinPolicy.cs')
    for name, value in [('ToolCost', 1000), ('AdReward', 100), ('NormalLevelReward', 50), ('HardLevelReward', 100)]:
        require(f'const int {name} = {value};' in policy, 'Wrong confirmed value ' + name)
    for level, reward in [(9, 50), (10, 100)]:
        for crash in ['before_prepare', 'after_prepare', 'after_progress', 'after_wallet']:
            balance, claimed = (0, level - 1)
            pending = crash != 'before_prepare'
            committed = crash in ['after_progress', 'after_wallet']
            if crash == 'after_wallet':
                balance, claimed, pending = (reward, level, False)
            for _ in range(3):
                if pending and committed and (claimed < level):
                    balance += reward
                    claimed, pending = (level, False)
            require(balance == (reward if committed else 0), 'Crash-replay model duplicate/missing reward')
    print('PASS: schema/corruption/single-record/commit-receipt contracts; 8 crash-boundary model cases (not runtime)')

def verify_access():
    raise RuntimeError("Access function must never run")
'''


DEPENDENCY = '''from no_such_repository_module import must_not_import
ORIGINAL = {base!r}
REFACTOR = ORIGINAL
INCOMING = ORIGINAL
MERGED = ORIGINAL
LATEST_REFACTOR = ORIGINAL
LATEST_INCOMING = ORIGINAL
LATEST_MERGED = ORIGINAL
PRODUCTION_ROOTS = ('Assets', 'Packages', 'ProjectSettings')
MAIN = 'Assets/Scripts/MainGame/'
CONTROLLER = MAIN + 'Runtime/GameController.cs'
SNAPSHOT = MAIN + 'Save/GameSnapshot.cs'
OWNER_REFS = {{SNAPSHOT: ORIGINAL}}
SNAPSHOT_ADDITION = 'fixture historical snapshot addition'
@lru_cache(None)
def raw(ref, path):
    return git('show', ref + ':' + path)
def text(ref, path):
    return raw(ref, path).decode('utf-8-sig')
@lru_cache(None)
def verify_merge_provenance():
    assert git('rev-list', '--parents', '-1', MERGED).decode().split() == [MERGED], 'Fixture provenance changed'
@lru_cache(None)
def latest_incoming_paths():
    return frozenset()
def protected_bytes(path, original_ref=ORIGINAL):
    verify_merge_provenance()
    return raw(OWNER_REFS.get(path, original_ref), path)
def protected_source(path, original_ref=ORIGINAL):
    return protected_bytes(path, original_ref).decode('utf-8-sig')
@lru_cache(None)
def tree(ref):
    return git('ls-tree', '-r', '-z', ref)
'''

STORE = '''class CoinWalletState {
    [JsonProperty(Required = Required.Always)] public int Balance;
    [JsonProperty(Required = Required.Always)] public int RewardedThroughLevel;
    [JsonProperty(Required = Required.Always)] public int PendingLevel;
    [JsonProperty(Required = Required.Always)] public int PendingSelectionId;
    [JsonProperty(Required = Required.Always)] public int PendingLinear;
    [JsonProperty(Required = Required.Always)] public int Version;
    CPlayerPrefs.SetString(StorageKey, json);
    WritesSuspendedUntilRestart;
    CPlayerPrefs.GetString(StorageKey) != json;
    private static CoinWalletState Load() {
        if (!CPlayerPrefs.HasKey(StorageKey)) return null;
    }
    private static void RecoverPending() {
        LastCommittedSelectionId == state.PendingSelectionId;
        SelectionCommitStore.TryGet();
        currentLevel <= state.PendingLevel;
        int.MaxValue - reward;
        state.RewardedThroughLevel = level;
        ClearPending(state);
        Save(state, notify: false);
        CoinEvents.LevelReward();
    }
}
'''

CONTROLLER = '''class GameController {
    public void MarkCompleted() {
        CoinEconomy.PrepareWin(this);
        LevelSelectionService.CommitWin();
        CoinEconomy.ResolveWin(this, committed: false);
        CoinEconomy.ResolveWin(this, committed: true);
    }
}
'''


class WalletScannerInterpreterTests(unittest.TestCase):
    @unittest.skipUnless(Path("/Library/Developer/CommandLineTools/usr/bin/python3").is_file(),
                         "Apple Command Line Tools Python is unavailable")
    def test_wallet_and_envelope_digests_are_stable_across_real_interpreters(self):
        access_change = SCANNER.replace('raise RuntimeError("Access function must never run")',
                                        'raise ValueError("Changed unrelated access code")')
        wallet_change = SCANNER.replace("store.count('CPlayerPrefs.SetString(') == 1",
                                        "store.count('CPlayerPrefs.SetString(') == 2")
        self.assertNotEqual(access_change, SCANNER)
        self.assertNotEqual(wallet_change, SCANNER)
        variants = [SCANNER, access_change, wallet_change, SCANNER + "\nnew_module_initialization = True\n"]
        script = '''import json,sys
sys.path.insert(0, sys.argv[1])
import baseline_coin_wallet_checks as wallet
sources = json.load(sys.stdin)
print(json.dumps([wallet._scanner_digests(source.encode('utf-8')) for source in sources]))
'''
        outputs = []
        root = Path(__file__).resolve().parents[1]
        for executable in (sys.executable, "/Library/Developer/CommandLineTools/usr/bin/python3"):
            with self.subTest(executable=executable):
                completed = subprocess.run([executable, "-I", "-B", "-c", script, str(root)],
                                           input=json.dumps(variants), text=True, cwd="/",
                                           capture_output=True, timeout=30, check=True)
                self.assertEqual(completed.stderr, "")
                outputs.append(json.loads(completed.stdout))
        self.assertEqual(outputs[0], outputs[1])
        original, access, changed_wallet, initialization = outputs[0]
        self.assertEqual(original, access)
        self.assertNotEqual(original[0], changed_wallet[0])
        self.assertEqual(original[1], changed_wallet[1])
        self.assertEqual(original[0], initialization[0])
        self.assertNotEqual(original[1], initialization[1])


class BaselineCoinWalletChecksTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="pfc-wallet-baseline-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        for path in wallet.INPUTS:
            self.write(path, "unchanged historical owner\n")
        self.write(wallet.INPUTS[0], STORE)
        self.write(wallet.INPUTS[1], CONTROLLER)
        self.write(wallet.INPUTS[-1], "\n".join(f"const int {name} = {value};" for name, value in
                   [("ToolCost", 1000), ("AdReward", 100), ("NormalLevelReward", 50), ("HardLevelReward", 100)]))
        for args in (("init", "-q"), ("config", "user.name", "Fixture"),
                     ("config", "user.email", "fixture@example.invalid"), ("add", "."),
                     ("commit", "-qm", "frozen original owners")):
            self.git(*args)
        self.base = self.git("rev-parse", "HEAD").strip()
        self.dependency = DEPENDENCY.format(base=self.base)
        self.write(wallet.SCANNER, SCANNER)
        self.write(wallet.DEPENDENCY, self.dependency)
        self.write(wallet.FAILURE_SOURCE, "known later snapshot owner, unchanged during NOMH\n")
        self.git("add", ".")
        self.git("commit", "-qm", "existing legacy owner divergence")
        subset, envelope = wallet._scanner_digests(SCANNER.encode())
        for name, value in (("TRUSTED_WALLET_AST_SHA256", {subset}),
                            ("TRUSTED_SCANNER_ENVELOPE_SHA256", {envelope}),
                            ("TRUSTED_DEPENDENCY_SHA256", {hashlib.sha256(self.dependency.encode()).hexdigest()})):
            patcher = mock.patch.object(wallet, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.task = {
            "id": "nomh-wallet-fixture", "title": "iOS 激励请求准入", "worktree": {"path": str(self.root)},
            "plan": {"approved": True, "result": {"delivery_kind": "implementation", "scope": ["新增 NOMH 实验"]},
                     "markdown": "# Plan\n## 范围\n新增 NOMH 实验，查询不修改存档。\n"},
            "execution": {"taskChangedFiles": [], "taskMixedChangedFiles": []},
            "verification": {"approved": False},
        }
        self.rules = [{"id": "NOMH-AUDIENCE", "statement": "iOS 首装参与 NOMH 实验", "applies_to": ["NOMH"],
                       "excludes": [], "expected_behavior": "真正首装 50/50", "source": "fixture"}]
        self.bindings = [{"check_id": "CHK-NOMH-AB", "scope": "NOMH actual experiment", "required": True,
                          "phase": "implementation", "rule_ids": ["NOMH-AUDIENCE"], "pass_criteria": "all NOMH assertions"}]
        self.bind_contract()
        self.check = {"check_id": wallet.CHECK_ID, "scope": wallet.SCOPE, "status": "failed",
                      "command": "python3 -B -c '" + wallet.COMMAND_CODE + "'",
                      "evidence": "exit1; " + wallet.KNOWN_FAILURE, "result": "后续 8 个模型未运行"}
        self.business = {"check_id": "CHK-NOMH-AB", "scope": "NOMH actual experiment", "status": "failed",
                         "command": "python3 Tools/verify_nomh.py", "result": "real unresolved failure"}
        self.result = {"verification": [self.check, self.business], "changed_files": []}
        self.context = {"worktree": str(self.root), "head": self.git("rev-parse", "HEAD").strip(),
                        "code_digest": "source", "plan_digest": "approved-plan", "attachment_digest": ""}

    def write(self, path, content):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, stderr=subprocess.PIPE, text=True)

    def commit(self, message="fixture source change"):
        self.git("add", ".")
        self.git("commit", "-qm", message)
        self.context["head"] = self.git("rev-parse", "HEAD").strip()

    def bind_contract(self):
        self.task.pop("ruleContract", None)
        task_rules.update_from_discussion(self.task, {"rule_contract": {"rules": self.rules, "checks": self.bindings}}, "fixture")
        task_rules.confirm(self.task, "fixture")
        self.task["plan"]["ruleContractDigest"] = task_rules.current_digest(self.task)

    def classify(self):
        return wallet.classify(self.task, self.result, self.context)

    def test_known_unchanged_failure_retains_failed_and_unrun_checks(self):
        original = copy.deepcopy((self.task, self.result))
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertEqual(assessment["observations"]["head"], assessment["observations"]["current"])
        self.assertEqual(assessment["observations"]["current"]["passed_assertions"], 16)
        self.assertEqual(assessment["observations"]["current"]["args"], [wallet.KNOWN_FAILURE])
        self.assertEqual(set(assessment["input_manifest"]), {*wallet.INPUTS, wallet.SCANNER, wallet.DEPENDENCY})
        self.assertTrue(assessment["git_manifest"])
        self.assertTrue(wallet.matches(self.check, assessment, self.context))
        self.assertFalse(wallet.matches(self.business, assessment, self.context))
        self.assertTrue(wallet.current_inputs_match(assessment, self.root))
        self.assertIn("8 个崩溃模型未执行", " ".join(assessment["evidence"]))
        self.assertEqual((self.task, self.result), original)
        self.assertFalse(self.task["verification"]["approved"])

    def test_unrelated_access_function_can_change_but_is_never_executed(self):
        changed = SCANNER.replace('raise RuntimeError("Access function must never run")',
                                  'open("PWNED", "w").write("must not run")')
        self.write(wallet.SCANNER, changed)
        self.task["execution"]["taskChangedFiles"] = [wallet.SCANNER]
        self.result["changed_files"] = [wallet.SCANNER]
        assessment = self.classify()
        self.assertIsNotNone(assessment)
        self.assertFalse((self.root / "PWNED").exists())
        self.assertTrue(wallet.current_inputs_match(assessment, self.root))
        self.write(wallet.SCANNER, SCANNER)
        self.assertFalse(wallet.current_inputs_match(assessment, self.root))

    def test_wallet_code_initialization_or_dependency_changes_never_execute(self):
        variants = [(wallet.SCANNER, SCANNER.replace('store.count(\'CPlayerPrefs.SetString(\') == 1',
                                                     'store.count(\'CPlayerPrefs.SetString(\') == 2')),
                    (wallet.SCANNER, SCANNER + '\nopen("PWNED", "w").write("unsafe init")\n'),
                    (wallet.SCANNER, SCANNER + '\nrequire = lambda condition, message: None\n'),
                    (wallet.DEPENDENCY, self.dependency + '\n# unreviewed dependency revision\n')]
        for path, changed in variants:
            with self.subTest(path=path), mock.patch.object(wallet, "_observe") as observe:
                self.write(path, changed)
                self.assertIsNone(self.classify())
                observe.assert_not_called()
                self.write(path, SCANNER if path == wallet.SCANNER else self.dependency)
        self.assertFalse((self.root / "PWNED").exists())

    def test_dirty_inputs_after_failure_cannot_hide_unexecuted_new_defects(self):
        for path in wallet.INPUTS:
            with self.subTest(path=path), mock.patch.object(wallet, "_observe") as observe:
                original = (self.root / path).read_text()
                self.write(path, original + "\n// new current change")
                self.assertIsNone(self.classify())
                observe.assert_not_called()
                self.write(path, original)

    def test_each_real_schema_receipt_and_completion_failure_still_blocks_when_in_head(self):
        store_path, controller_path = wallet.INPUTS[:2]
        variants = [(store_path, f"public int {field};", "public int Missing;") for field in
                    ["Balance", "RewardedThroughLevel", "PendingLevel", "PendingSelectionId", "PendingLinear", "Version"]]
        variants += [(store_path, "CPlayerPrefs.SetString(StorageKey, json);", ""),
                     (store_path, "WritesSuspendedUntilRestart", "MissingSuspension"),
                     (store_path, "CPlayerPrefs.GetString(StorageKey) != json", "MissingReadBack"),
                     (store_path, "!CPlayerPrefs.HasKey(StorageKey)", "MissingAbsentKeyGuard"),
                     *[(store_path, guard, "MissingReceiptGuard") for guard in
                       ["LastCommittedSelectionId == state.PendingSelectionId", "SelectionCommitStore.TryGet",
                        "currentLevel <= state.PendingLevel", "int.MaxValue - reward"]],
                     (store_path, "ClearPending(state);", ""),
                     (controller_path, "CoinEconomy.PrepareWin(this);", ""),
                     (controller_path, "CoinEconomy.ResolveWin(this, committed: false);", "")]
        for path, before, after in variants:
            with self.subTest(before=before):
                self.write(store_path, STORE)
                self.write(controller_path, CONTROLLER)
                source = STORE if path == store_path else CONTROLLER
                self.write(path, source.replace(before, after, 1))
                self.commit()
                self.assertIsNone(self.classify())

    def test_declared_failure_source_or_dependency_ownership_blocks(self):
        for path in (wallet.FAILURE_SOURCE, wallet.DEPENDENCY):
            for key in ("taskChangedFiles", "taskMixedChangedFiles", "roundChangedFiles"):
                with self.subTest(path=path, key=key):
                    self.task["execution"][key] = [path]
                    self.assertIsNone(self.classify())
                    self.task["execution"][key] = []
            self.assertIsNone(wallet.classify(self.task, self.result, self.context, round_paths=[path]))

    def test_required_exact_binding_or_explicit_whole_wallet_repair_blocks(self):
        self.bindings.append({**self.bindings[0], "check_id": wallet.CHECK_ID, "scope": wallet.SCOPE})
        self.bind_contract()
        self.assertIsNone(self.classify())
        self.bindings.pop()
        self.bind_contract()
        for text in ("必须修复钱包。", "必须修复整个钱包。", "必须修复历史存档。", "需要改造旧存档。",
                     "钱包整体改造必须完成。", "不要修改存档，但必须修复钱包。", "完整钱包检查必须通过。",
                     "确保完整钱包检查通过。",
                     "必须执行 verify_wallet_and_completion 并通过。", "所有检查必须通过。"):
            with self.subTest(text=text):
                self.task["plan"]["markdown"] = "# Plan\n## 范围\n" + text
                self.assertTrue(wallet.scope_requires_coin_wallet(self.task))
                self.assertIsNone(self.classify())

    def test_upgrade_cases_and_preserved_wallet_invariants_are_not_whole_suite_repair(self):
        texts = ["存档兼容和多版本升级必测，真实候选包覆盖升级由人工验收。",
                 "不需要修复钱包，但必须验证存档升级兼容。",
                 "不要求完整钱包检查通过，旧 failed 保留。",
                 "R4 Coin与广告工具读链：ToolAccessCoordinator→ToolInventory；CoinWalletStore→真实commit receipt。"
                 "广告readOnly在钱包读取前退出，桥接仅映射免费/Inventory。钱包原owner保留：Load→合法状态→RecoverPending，"
                 "要求真实SelectionId回执且CurrentLevel已推进；余额、已领奖边界、pending同Key保存读回后才发Coin_Level_Reward。",
                 "本节的静态结论：NOMH两处修复没有引入新存储格式，相关资源/钱包交互源码检查通过。完整 RED 不关闭。",
                 "verify_wallet_and_completion exit1：旧断言要求特定历史 owner 完全相同，后续8模型没有运行。"]
        self.task["plan"]["markdown"] = "# Plan\n## 范围与升级验收\n" + "\n".join(texts)
        self.task["plan"]["result"]["acceptance"] = [texts[0]]
        self.bindings.append({**self.bindings[0], "check_id": "CHK-WALLET-SCHEMA", "scope": "钱包 schema 字段",
                              "pass_criteria": "要求真实 SelectionId 回执且单 Key 写入"})
        self.bind_contract()
        self.assertFalse(wallet.scope_requires_coin_wallet(self.task))
        self.assertIsNotNone(self.classify())

    def test_missing_or_stale_approval_and_other_task_scope_fail_closed(self):
        for change in ({"approved": False}, {"ruleContractDigest": "stale"}, {"finalPath": "missing-plan.md"}):
            original = copy.deepcopy(self.task["plan"])
            self.task["plan"].update(change)
            self.assertTrue(wallet.scope_requires_coin_wallet(self.task))
            self.assertIsNone(self.classify())
            self.task["plan"] = original
        self.rules[0]["id"] = "OTHER-AUDIENCE"
        self.bindings[0]["rule_ids"] = ["OTHER-AUDIENCE"]
        self.bind_contract()
        self.assertIsNone(self.classify())

    def test_commands_identity_and_raw_failed_evidence_are_exact(self):
        for change in ({"command": self.check["command"] + "; touch PWNED"},
                       {"command": self.check["command"].replace("verify_wallet_and_completion", "verify_access")},
                       {"check_id": "other-check"}, {"scope": "wallet schema"}, {"spec": {}}, {"status": "passed"}):
            with self.subTest(change=change), mock.patch.object(wallet, "_observe") as observe:
                self.result["verification"] = [{**self.check, **change}]
                self.assertIsNone(self.classify())
                observe.assert_not_called()
        self.assertFalse((self.root / "PWNED").exists())

    def test_missing_or_linked_inputs_are_rejected(self):
        for path in (wallet.SCANNER, wallet.DEPENDENCY, wallet.FAILURE_SOURCE, wallet.INPUTS[-1]):
            with self.subTest(path=path):
                source = (self.root / path).read_bytes()
                target = self.root / path
                target.unlink()
                self.assertIsNone(self.classify())
                target.symlink_to(self.root / wallet.INPUTS[0])
                self.assertIsNone(self.classify())
                target.unlink()
                target.write_bytes(source)

    def test_changed_basis_manifest_and_check_signature_expire_observation(self):
        assessment = self.classify()
        self.assertFalse(wallet.matches({**self.check, "evidence": "changed"}, assessment, self.context))
        for key in wallet.logs.BASIS_KEYS:
            self.assertFalse(wallet.matches(self.check, assessment, {**self.context, key: "changed"}))
        for path in (*wallet.INPUTS, wallet.DEPENDENCY):
            original = (self.root / path).read_text()
            self.write(path, original + "\n// change")
            self.assertFalse(wallet.current_inputs_match(assessment, self.root))
            self.write(path, original)

    def test_races_unknown_failure_and_timeout_do_not_create_notice(self):
        observe = wallet._observe

        def change_input(*args):
            result = observe(*args)
            self.write(wallet.INPUTS[-1], "changed policy after observation")
            return result

        with mock.patch.object(wallet, "_observe", side_effect=change_input):
            self.assertIsNone(self.classify())
        self.write(wallet.INPUTS[-1], self.git("show", "HEAD:" + wallet.INPUTS[-1]))
        with mock.patch.object(wallet, "_observe", side_effect=subprocess.TimeoutExpired("fixed wallet", 45)):
            self.assertIsNone(self.classify())
        self.write(wallet.FAILURE_SOURCE, self.git("show", self.base + ":" + wallet.FAILURE_SOURCE))
        self.commit("known first legacy mismatch resolved; later check remains incomplete")
        self.assertIsNone(self.classify())


if __name__ == "__main__":
    unittest.main()
