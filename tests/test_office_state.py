"""Exercise the browser's office projection without any worker, task storage or agent."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

import delivery_status


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "Node.js required for browser logic")
class OfficeStateTests(unittest.TestCase):
    def check_js(self, script, data=None):
        result = subprocess.run([NODE, "-e", """
            'use strict';
            const assert = require('node:assert/strict');
            const fs = require('node:fs');
            const rows = JSON.parse(fs.readFileSync(0, 'utf8'));
            const { describe, transition } = require('./office-state.js');
            function expect(row, role, kind, pattern) {
              const view = describe(row);
              assert.deepEqual([view.role, view.kind], [role, kind], JSON.stringify(row));
              assert.match(view.label, pattern);
            }
        """ + script], cwd=ROOT, input=json.dumps(data), text=True, capture_output=True, timeout=10)
        self.assertEqual(0, result.returncode, result.stderr)

    def test_controller_recommendation_precedes_generic_queue_and_old_history(self):
        # The actual controller can classify both a safe build handoff and an
        # unreviewed commit as pending tests. Only one can proceed to a build.
        device = dict(stage="verify", acceptanceMode="device_after_commit",
                      acceptancePlatforms=["ios"], verification={"approved": False},
                      deviceAcceptance={"status": "waiting_build", "runs": []},
                      execution={"status": "complete", "review": {"verdict": "pass"},
                                 "result": {"manual_cases": [{"title": "启动", "required": True}]}},
                      git={"committed": True, "commitId": "a" * 40})
        cases = {
            "build": device,
            "gate": {**device, "execution": {**device["execution"], "review": {}}},
            "approval": {"stage": "verify", "execution": {"status": "complete"}},
            "analysis": {"stage": "discuss", "discussion": {"status": "ready"}, "intake": {"workflowMode": "analysis"}},
            "pause": {"stage": "execute", "execution": {"status": "interrupted", "automaticRecovery": {"status": "paused"}}},
            "retry": {"stage": "execute", "execution": {"automaticRecovery": {"status": "retry_scheduled", "enabled": True}}},
            "budget": {"stage": "execute", "execution": {"automaticRecovery": {
                "status": "waiting_for_change", "stopReason": "execution_budget"}}},
            "failure": {"stage": "bugfix", "execution": {"status": "error"}},
            "blank": {"stage": "input"},
        }
        rows = {}
        for key, task in cases.items():
            view = delivery_status.for_task(task, observe=False)
            rows[key] = {"stage": task["stage"], "queueState": view["queueState"], "deliveryStatus": view}
        self.check_js("""
            expect({...rows.build, automaticRecoveryStatus:'paused'}, 3, 'external', /待出包/);
            expect(rows.gate, 1, 'blocked', /验收前/);
            expect(rows.approval, 3, 'waiting', /验收/);
            expect(rows.analysis, 0, 'done', /分析完成/);
            expect(rows.pause, 4, 'waiting', /暂停/);
            expect(rows.retry, 1, 'retry', /续接/);
            expect(rows.budget, 4, 'waiting', /预算/);
            expect(rows.failure, 1, 'blocked', /受阻/);
            expect(rows.blank, 0, 'idle', /尚未开始/);
            for (const item of Object.values(rows)) {
              assert.equal(describe(item).next, item.deliveryStatus.next);
              assert.equal(describe(item).owner, item.deliveryStatus.owner);
            }
        """, rows)

    def test_running_job_beats_stale_phase_but_never_turns_a_queue_into_work(self):
        self.check_js("""
            const run = {state:'running', activeJob:'execution', executionPhase:'review',
                         deliveryStatus:{queueState:'running',category:'automatic',action:'running',progress:'执行中'}};
            expect(run, 2, 'working', /审查/);
            expect({...run, executionPhase:'implementation'}, 1, 'working', /实施/);
            expect({...run, executionPhase:'implementation', automaticRecoveryStatus:'repairing'}, 1, 'working', /返修/);
            expect({...run, executionPhase:'blocker_recheck'}, 2, 'working', /核实阻塞/);
            expect({...run, activeJob:'sourceRead'}, 0, 'working', /读取/);
            expect({...run, activeJob:'discussion',workflowMode:'analysis'}, 0, 'working', /只读分析/);
            expect({...run, activeJob:'knowledge'}, 0, 'working', /提炼/);
            expect({...run, activeJob:'ask'}, 0, 'working', /问答/);
            expect({...run, activeJob:'directorDecisionImpact'}, 4, 'working', /决定/);
            expect({...run, activeJob:'commit_business_recheck'}, 2, 'working', /复核/);
            expect({...run, activeJob:'deviceAcceptance'}, 3, 'working', /真机/);
            expect({...run, jobState:'queued'}, 2, 'queued', /排队/);
            expect({activeJob:'execution',queueState:'queued'}, 4, 'queued', /排队/);
            expect({...run,activeJob:null,deviceAcceptanceStatus:'queued'}, 3, 'queued', /排队/);
            expect({...run,archivedAt:'yesterday'}, 4, 'archived', /归档/);
            expect({activeJob:'execution',queueState:'running'}, 4, 'working', /执行任务/);
        """)

    def test_classic_script_is_read_only_and_handles_older_services(self):
        self.check_js("""
            const browser = {window:{}};
            require('node:vm').runInNewContext(fs.readFileSync('office-state.js', 'utf8'), browser);
            const row = Object.freeze({stage:'execute',deliveryStatus:Object.freeze({
              category:'mine', action:'clarify', owner:'需求负责人', next:'检查 <new> 选项'})});
            assert.deepEqual({...browser.window.OfficeState.describe(row)},
                {role:0,kind:'waiting',label:'待答复',next:'检查 <new> 选项',owner:'需求负责人'});
            expect({stage:'plan',awaitingPlanApproval:true}, 0, 'waiting', /批准/);
            expect({pendingDecision:{stage:'discuss'}}, 0, 'waiting', /答复/);
            expect({stage:'execute',reviewVerdict:'needs_fix'}, 1, 'blocked', /返修/);
            expect({state:'attention',queueState:'pendingTesting',deviceAcceptanceStatus:'waiting_build'}, 3, 'external', /出包/);
            expect({stage:'verify',state:'attention',queueState:'pendingTesting'}, 3, 'waiting', /人工验收/);
            expect({stage:'commit',verificationApproved:true}, 1, 'waiting', /待提交/);
            expect({state:'attention',manualCompletion:{at:'today'}}, 4, 'done', /人工标记/);
            expect({stage:'execute',executionPhase:'review'}, 2, 'idle', /暂无动作/);
            expect(null, 4, 'idle', /暂无动作/);
        """)

    def test_handoffs_require_two_matching_observations_and_a_real_edge(self):
        self.check_js("""
            const dev = {id:'shared',projectId:'one',state:'running',activeJob:'execution',
                         executionPhase:'implementation',updatedAt:'2026-12-17T08:00:00Z'};
            const review = {...dev,executionPhase:'review'};
            const verify = {id:'shared',projectId:'one',queueState:'pendingTesting',stage:'verify'};
            assert.deepEqual(transition({...dev,activeJob:'plan'},dev),{from:0,to:1});
            assert.deepEqual(transition(dev,review),{from:1,to:2});
            assert.deepEqual(transition(review,{...dev,automaticRecoveryStatus:'repairing'}),{from:2,to:1});
            assert.deepEqual(transition(review,verify),{from:2,to:3});
            for (const previous of [null, {}, review, {...dev,id:'other'}, {...dev,projectId:'two'},
                     {...dev,activeJob:'ask'}, {...dev,activeJob:'knowledge'}, {...dev,jobState:'queued'},
                     {...dev,executionPhase:undefined}, {...dev,archivedAt:'yesterday'}, {...dev,stale:true},
                     {...dev,updatedAt:'2026-12-17T08:00:01Z'}]) {
              assert.equal(transition(previous,review),null,JSON.stringify(previous));
            }
            assert.equal(transition(dev,{...review,jobState:'queued'}),null);
            assert.equal(transition(review,{...verify,deliveryStatus:{action:'preflight',hold:true}}),null);
            assert.equal(transition(dev,null),null);
        """)
