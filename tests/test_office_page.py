"""Read-only office routes, browser bootstrap and project selection."""
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import Mock, patch

import delivery_http
import hub
import server


class OfficePageTests(unittest.TestCase):
    def test_assets_available_on_both_servers_without_loading_any_projects(self):
        for handler in (hub.HubHandler, server.WorkflowHandler):
            for asset in ("office", "office/", "office-state.js", "office-team.js", "office-art.js",
                          "animal-office.js", "office-page.js", "office.css", "office/meeting", "office/meeting/",
                          "meeting.js", "meeting-stage.js", "meeting.css", "meeting-page.css"):
                request = Mock(path="/" + asset)
                with self.subTest(service=handler.__name__, path=asset), patch.object(hub, "REGISTRY") as registry:
                    handler.do_GET(request)
                    request.serve_file.assert_called_once()
                    path, policy = request.serve_file.call_args.args
                    self.assertTrue(path.is_file())
                    expected = {"office": "office.html", "office/meeting": "meeting.html"}
                    self.assertEqual(expected.get(asset.rstrip("/"), asset), path.name)
                    self.assertIn("script-src 'self'", policy)
                    registry.discover.assert_not_called()
        for private in ("/office/../server.py", "/office/office.html", "/docs/examples/animal-office.html"):
            self.assertFalse(delivery_http.handles(private))

    def test_meeting_routes_require_local_token_and_project(self):
        import office_meeting
        for method, action in (("GET", "list"), ("GET", "snapshot"), ("GET", "get"),
                               ("POST", "start"), ("POST", "question"), ("POST", "revise"), ("POST", "cancel")):
            path = "/api/office/meeting/" + action
            self.assertTrue(delivery_http.handles(path))
            req = Mock(path=path + "?project=p")
            req.token_allowed.return_value = False
            delivery_http.handle(req, method, Path("unused"), lambda: self.fail("unauthorized read"), "token")
            self.assertEqual(req.send_error_json.call_args.args[1], 403)
            req.token_allowed.return_value = True
            req.read_json.return_value = {"project": "p"}
            with patch.object(office_meeting, "request", return_value={"result": "ok"}) as call:
                project = {"id": "p", "repoRoot": "/tmp", "name": "P"}
                delivery_http.handle(req, method, Path("unused"), lambda: ([project], []), "token")
                call.assert_called_once_with(Path("unused"), project, method, action, {"project": "p"}, (None, 1))
                req.send_json.assert_called_with({"ok": True, "result": "ok"})
                call.reset_mock()
                delivery_http.handle(req, method, Path("unused"), lambda: ([], []), "token")
                call.assert_not_called()
                self.assertEqual(req.send_error_json.call_args.args[1], 400)

    @unittest.skipUnless(shutil.which("node"), "Node.js required for browser logic")
    def test_project_changes_filter_the_last_snapshot_and_never_dispatch_work(self):
        script = """
        const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
        async function run(hub) {
          let nav, visible, timer, failed = 0, selected, offline = false;
          const calls = [], updates = [];
          const projects = [{id:'a',name:'A'}, {id:'b',name:'B'}];
          const payloads = [ {ok:true,hub,projects:hub?projects:projects.slice(0,1),token:'demo'},
                            {ok:true,tasks:[{id:'t'}],errors:[{}]} ];
          const page = {
            window:{AnimalOffice:{connect:c=>nav=c,update:u=>updates.push(u),fail:()=>failed++,filter:i=>selected=i}},
            document:{hidden:false,addEventListener:(name,fn)=>{if(name==='visibilitychange')visible=fn;}},
            history:{replaceState:(_,__,url)=>page.location=new URL(url,page.location)},
            location:new URL('http://localhost/office?project=a'),
            fetch:async(path,options)=>{
              calls.push([path,options.method||'GET',options.headers['X-Requirement-Flow-Token']]);
              if(offline) throw new Error('offline');
              return {ok:true,json:async()=>payloads[path.endsWith('context')?0:1]};
            },
            setTimeout:(fn,delay)=>{if(delay===4000)timer=fn;}, clearTimeout(){},
            URLSearchParams, AbortController
          };
          vm.runInNewContext(fs.readFileSync('office-page.js','utf8'),page);
          await new Promise(resolve=>setImmediate(resolve));
          assert.deepEqual(calls,[['/api/delivery/context','GET',undefined],
            [hub?'/api/hub/inbox':'/api/tasks','GET','demo']]);
          assert.equal(updates[0].projectId,hub?'':'a');
          assert.equal(updates[0].partial,true);
          if(hub) {
            nav.select('b');
            assert.equal(selected,'b');
            assert.equal(page.location.search,'?project=b');
          }
          page.document.hidden=true;
          await visible();
          assert.equal(calls.length,2);
          page.document.hidden=false;
          offline=true;
          await visible();
          assert.equal(failed,1);
          assert.equal(updates.length,1);
          offline=false;
          await timer();
          assert.equal(updates[1].filter,hub?'b':'a');
        }
        run(true).then(()=>run(false)).catch(e=>{console.error(e);process.exitCode=1;});
        """
        result = subprocess.run(["node", "-e", script], text=True, capture_output=True, timeout=10,
                                cwd=Path(__file__).resolve().parents[1])
        self.assertEqual(result.returncode, 0, result.stderr)
