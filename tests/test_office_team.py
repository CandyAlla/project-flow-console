"""Use the real team ledger with isolated storage shared by several page instances."""
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "Node.js required for browser logic")
class OfficeTeamTests(unittest.TestCase):
    def check_js(self, script):
        result = subprocess.run([NODE, "-e", """
            'use strict';
            const assert = require('node:assert/strict');
            const api = require('./office-team.js');
            const store = {
              value:null, writes:0,
              getItem(k) { assert.equal(k, api.key); return this.value; },
              setItem(k,v) { assert.equal(k, api.key); this.value = v; this.writes++; },
            };
            const open = () => api.create(() => store);
            const task = (projectId,id,office) => ({projectId,id,office});
            const day = new Date(2026,11,17,23,59);
            const nextDay = new Date(2026,11,18,0,1);
        """ + script], cwd=ROOT, text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_milestones_are_scoped_by_project_and_task_not_by_refresh_or_title(self):
        self.check_js("""
            const team = open();
            const all = {reviewed:true, verified:true, finished:true};
            const initial = task('one','shared',{reviewed:true});
            team.award([initial,initial]);
            assert.deepEqual(team.stats().xp, [0,0,5,0,0]);
            assert.equal(team.stats().coins, 1);
            team.award([task('two','shared',{finished:true}),task('one','shared',{verified:true})]);
            assert.deepEqual(team.stats().xp, [10,10,15,15,10]);
            assert.equal(team.stats().coins, 5);
            const completed = Object.freeze({...task('one','shared',all), title:'private details',archivedAt:'today'});
            team.award([completed,initial]);
            assert.equal(team.stats().coins, 8);
            const writes = store.writes;
            for (const page of [team, open()]) {
              page.award([initial,{...completed,title:'renamed'},task('one','shared',{}),completed]);
              const stats = page.stats();
              assert.deepEqual([stats.finished,stats.reviewed,stats.verified], [2,1,1]);
              assert.deepEqual(stats.xp, [20,20,25,25,20]);
              assert.equal(stats.coins, 8);
            }
            assert.equal(store.writes, writes);
            assert.doesNotMatch(store.value, /private details|renamed/);
        """)

    def test_only_explicit_milestones_count(self):
        self.check_js("""
            const team = open();
            team.award([
              {id:'t',projectId:'p',queueState:'done',archivedAt:'now',committed:true},
              task('p','t',{finished:'true',reviewed:1,verified:'yes',reportedTokens:900000,directed:true}),
              task('','t',{finished:true}),task('p','',{verified:true}),task('p','other',null)
            ]);
            assert.equal(store.writes,0);
            assert.deepEqual(team.stats().xp,[0,0,0,0,0]);
            assert.equal(team.stats().coins,0);
        """)

    def test_sequential_updates_from_stale_tabs_merge_each_milestone(self):
        self.check_js("""
            const context = {window:{}};
            require('node:vm').runInNewContext(require('node:fs').readFileSync('office-team.js','utf8'),context);
            const hub = context.window.OfficeTeam.create(()=>store);
            const project = open();
            hub.award([task('p','a',{reviewed:true})]);
            project.award([task('p','a',{verified:true})]);
            hub.award([task('p','a',{finished:true}),task('q','b',{finished:true})]);
            assert.equal(project.equip('flower',2),true);
            hub.care(0,'love',day);
            project.award([task('q','b',{reviewed:true})]);
            for (const page of [hub,project,open()]) {
              page.sync();
              const {coins,xp,gear} = page.stats();
              assert.equal(coins,3);
              assert.deepEqual([...xp],[23,20,30,25,20]);
              assert.equal(gear[2],'flower');
            }
        """)

    def test_each_pet_gets_each_care_bonus_once_per_local_day_across_tabs(self):
        self.check_js("""
            const a = open(), b = open();
            assert.equal(a.care(1,'eat',day),10);
            assert.equal(b.care(1,'eat',day),0);
            assert.equal(b.care(1,'love',day),3);
            assert.equal(open().care(1,'love',day),0);
            assert.equal(a.care(2,'eat',day),10);
            assert.deepEqual(open().stats().xp,[0,13,10,0,0]);
            assert.equal(b.care(1,'eat',nextDay),10);
            assert.equal(a.care(1,'love',nextDay),3);
            assert.equal(a.care(1,'eat',nextDay),0);
            assert.deepEqual(open().stats().xp,[0,26,10,0,0]);
            assert.equal(a.stats().coins,0);
            const saved = store.value;
            assert.equal(a.care(8,'eat',nextDay),0);
            assert.equal(a.care(0,'unknown',nextDay),0);
            assert.equal(store.value,saved);
        """)

    def test_outfits_are_shared_and_decor_is_a_one_time_purchase(self):
        self.check_js("""
            const team = open();
            const finish = n => team.award(Array.from({length:n}, (_,i) => task('p',String(i),{finished:true})));
            assert.equal(team.equip('star',0),true);
            assert.equal(team.equip('unknown',0),false);
            assert.equal(team.equip('flower',0),false);
            finish(2);
            assert.equal(team.equip('flower',6),false);
            assert.equal(team.stats().coins,6);
            assert.equal(team.equip('flower',0),true);
            assert.equal(open().equip('flower',4),true);
            assert.deepEqual(open().stats().gear,['flower','','','','flower']);
            assert.equal(team.equip('flower',0),true);
            assert.deepEqual(team.stats().gear,['','','','','flower']);
            assert.equal(team.stats().coins,0);
            finish(8);
            assert.equal(team.equip('decor',0),false);
            assert.equal(team.equip('crown',0),true);
            assert.equal(team.stats().coins,0);
            finish(18);
            assert.equal(team.equip('decor',0),true);
            assert.equal(open().stats().decor,true);
            assert.equal(open().equip('decor',4),true);
            assert.equal(team.equip('decor',1),true);
            const saved = open().stats();
            assert.equal(saved.decor,true);
            assert.equal(saved.coins,0);
            assert.deepEqual(saved.gear,['crown','','','','flower']);
        """)

    def test_failed_reads_and_writes_do_not_overwrite_another_pages_data(self):
        self.check_js("""
            const denied = () => { throw new Error('storage denied'); };
            for (const get of [denied, () => ({...store,getItem:denied}),
                                () => ({...store,value:'invalid JSON'})]) {
              let writes = 0;
              const page = api.create(()=>{
                const src = get();
                return {...src, setItem(){ writes++; }};
              });
              assert.equal(page.stats().localOnly,true);
              page.award([task('one','x',{finished:true})]);
              page.care(0,'eat',day);
              page.sync();
              assert.equal(writes,0);
              assert.deepEqual(page.stats().xp,[20,10,10,10,10]);
            }
            const normal = open(), full = open();
            const restore = store.setItem;
            store.setItem = denied;
            full.care(2,'love',day);
            assert.equal(full.stats().localOnly,true);
            store.setItem = restore;
            normal.care(4,'eat',day);
            full.care(1,'eat',day);
            assert.deepEqual(full.stats().xp,[0,10,3,0,0]);
            assert.deepEqual(open().stats().xp,[0,0,0,0,10]);
            const before = store.value;
            store.getItem = denied;
            normal.award([task('p','x',{finished:true})]);
            assert.equal(normal.stats().localOnly,true);
            assert.deepEqual(normal.stats().xp,[10,10,10,10,20]);
            assert.equal(store.value,before);
        """)

    def test_damaged_saved_data_cannot_equip_unowned_gear_or_corrupt_totals(self):
        self.check_js("""
            store.value = JSON.stringify({
              rewards:[null, ['bad', 8], [42, 1]], owned:['crown','unknown'],
              gear:['flower', 'unknown'], decor:true, affection:['Infinity', -40, {}, null]
            });
            const stats = open().stats();
            assert.equal(stats.coins,0);
            assert.equal(stats.decor,false);
            assert.deepEqual(stats.xp,[0,0,0,0,0]);
            assert.deepEqual(stats.gear,['','','','','']);
        """)
