import http.server
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

import goal_fixture
from chief_time import core_peer, execution_choices as ec, handoff, runtime_catalog as rt, web_api
from chief_time.store import Conflict, Store


class FakeGateway(http.server.BaseHTTPRequestHandler):
    require_key=True
    def log_message(self,*args): pass
    def do_POST(self):
        if self.path != "/v1/messages" or self.headers.get("x-api-key") != "fixture-token":
            self.send_error(400)
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"type":"message","content":[{"type":"text","text":"OK"}]}')
    def do_GET(self):
        if self.path=="/api/hello":
            payload={"name":"magpie","version":"fixture"}
        elif self.path=="/v1/models" and (not self.require_key or self.headers.get("Authorization")=="Bearer test-key"):
            payload={"data":[{"id":"dummy/model"},{"id":"auto/group"},{"id":"dummy/model"},{"id":"invalid option --foo"}]}
        else:
            self.send_error(401);return
        raw=json.dumps(payload).encode()
        self.send_response(200);self.send_header("Content-Length",str(len(raw)));self.end_headers()
        self.wfile.write(raw)

@contextmanager
def fake_gateway(require_key=True):
    handler=type("FixtureGateway",(FakeGateway,),{"require_key":require_key})
    with http.server.ThreadingHTTPServer(("127.0.0.1",0),handler) as server:
        t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
        try:
            yield server.server_port
        finally:
            server.shutdown();t.join()


class ExecutionChoiceTests(unittest.TestCase):
    def test_native_host_cli_is_shared_by_inventory_and_selection_without_exposing_paths(self):
        self.claude.unlink()  # Only the executor knows the installed executable.
        external = self.base / "native-host-claude"
        external.write_text("#!/bin/sh\nexit 90\n")
        external.chmod(0o700)
        original_which = ec.shutil.which
        with patch.object(ec.shutil, "which", side_effect=lambda name: None if name == "claude" else original_which(name)), \
             patch.object(ec, "_host_inventory", return_value={"claude": str(external), "codex": None}):
            self.assertEqual(ec.executable("claude-code", inventory=ec._host_inventory()), str(external))
            offered = ec.discover(self.catalog)
            selected = next(c for c in offered["choices"] if c["id"] == "native:claude-code")
            self.assertTrue(selected["ready"])
            self.assertNotIn(str(external), json.dumps(offered))
            self.assertEqual(offered["nativeStartup"], "not-tested")
            ref = ec.ensure_choice(self.catalog, "native:claude-code", "")
            record = rt._load(self.catalog / rt.CATALOG_FILE)[ref]
            self.assertEqual(record["argv"], [str(external)])
            external.chmod(0o600)
            self.assertIsNone(ec.executable("claude-code", inventory=ec._host_inventory()))

    def setUp(self):
        temp=TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.base=Path(temp.name);self.catalog=self.base/"goals"
        self.task=handoff.create(self.catalog,"task","test","task")
        self.codex=self.base/"codex";self.claude=self.base/"claude"
        for f in (self.codex,self.claude):
            f.write_text("#!/bin/sh\nexit 0\n");f.chmod(0o700)
        self.key=self.base/"gateway-key";self.key.write_text("test-key\n");self.key.chmod(0o600)
        self.home=self.base/"native-home";self.home.mkdir()
        (self.home/"config.toml").write_text("native-home-not-touched")
        (self.home/"models_cache.json").write_text(json.dumps({"models":[
            {"slug":"native-cached","display_name":"Native cached"}, {"slug":"hidden","visibility":"hide"}]}))
        self.env=patch.dict(os.environ,{"PATH":str(self.base),"CODEX_HOME":str(self.home)})
        self.env.start();self.addCleanup(self.env.stop)

    def test_direct_provider_launch_is_pinned_without_copying_credentials(self):
        for kind in ("codex", "claude-code"):
            directory = self.catalog/".providers"/kind
            directory.mkdir(parents=True)
            url = "https://example.invalid" + ("/v1" if kind == "codex" else "")
            (directory/"config.json").write_text(json.dumps({"kind":kind,"url":url,"models":["org/example"]}))
            key = directory/"token"
            key.write_text("private-fixture")
            key.chmod(0o600)
            choice = "direct-"+kind
            with self.assertRaises(Conflict):
                ec.ensure_choice(self.catalog, choice, "other")
            ref = ec.ensure_choice(self.catalog, choice, "org/example")
            rt.set_default(self.catalog,"chief",ref,rt.defaults(self.catalog).get("chief",{}).get("ref",""))
            root = handoff.create(self.catalog,kind,"test",kind)
            binding = rt.bindings(root)["chief"]
            self.assertEqual(binding["source"],"direct")
            record = rt.bound_record(root,binding)
            self.assertIn("chief_time.magpie_exec",ec.argv_for(self.catalog,record))
            argv, env = ec.isolated_launch(self.catalog,ref,"session123")
            self.assertIn("org/example",argv)
            self.assertEqual(argv[-1],"session123")
            if kind=="codex":
                self.assertIn('base_url="'+url+'"'," ".join(argv))
                self.assertEqual(env["HOOPOE_MAGPIE_TOKEN"],"private-fixture")
            else:
                self.assertEqual(env["ANTHROPIC_BASE_URL"],url)
                self.assertEqual(env["ANTHROPIC_API_KEY"],"private-fixture")
            self.assertNotIn("private-fixture",json.dumps([argv,record,binding,ec.discover(self.catalog)]))
            (directory/"config.json").write_text(json.dumps({"retired":True, "kind":kind,"url":"https://changed.invalid","models":["new"]}))
            self.assertEqual(ec.isolated_launch(self.catalog,ref,"session123"), (argv,env))
            key.chmod(0o644)
            with self.assertRaises(Conflict):
                ec.isolated_launch(self.catalog,ref)

    def test_web_start_requires_bound_runtimes_and_is_idempotent(self):
        from chief_time import bound_chief, channels, pipeline
        body = dict(requestId="a"*32, title="Fix", project="repo", goal="Fix checkout", acceptance="HEAD\nBranch",
                    channel="repo", pipeline=pipeline.DEFAULT, scope="superagent")
        root = self.catalog / ("task-" + body["requestId"])
        create = web_api.register_workbench_task
        with patch.object(channels, "find", return_value={"name": "repo"}), patch.object(ec, "_host_inventory", return_value={}) as inventory:
            with self.assertRaises(Conflict):
                create(self.catalog, body)
            for role, kind in (("chief", "codex"), ("development", "claude-code")):
                rt.set_default(self.catalog, role, ec.ensure_choice(self.catalog, "native:" + kind, ""), None)
            with self.assertRaises(Conflict):
                create(self.catalog, body)
            inventory.return_value = {"claude": str(self.claude), "codex": str(self.codex)}
            with self.assertRaises(Conflict):
                create(self.catalog, {**body, "pipeline": "other"})
            self.assertFalse(root.exists())
            result = create(self.catalog, body)
            self.assertTrue(result["started"])
            from contextlib import closing
            from chief_time.store import Store
            with closing(Store(root)) as store:
                self.assertEqual([c["text"] for c in store.todo("work")["criteria"]], ["HEAD", "Branch"])
            self.assertEqual(create(self.catalog, body), result)
            self.assertEqual(json.loads((root / "engine.json").read_text()), {"engine": "superagent"})
            self.assertFalse(create(self.catalog, {**body, "requestId": "b"*32, "scope": "develop"})["started"])
            self.codex.unlink()
            with patch.object(os, "execve") as launch, self.assertRaises(Conflict):
                bound_chief.main(root, ["exec"])
            launch.assert_not_called()

    def test_codex_chief_launch_adds_its_task_directory_with_the_pinned_provider(self):
        from chief_time import deployment, magpie_exec
        from test_lifecycle import FakeHC, binding

        with fake_gateway() as port:
            ec.configure_gateway(self.catalog, port, str(self.key))
            ref = ec.ensure_choice(self.catalog, "magpie:codex", "dummy/model")
            rt.pin(self.task, "chief", ref)
            rt.pin(self.task, "development", ref)
            h = FakeHC()

            def launch(*args, **kwargs):
                if args[0] != "run":
                    return original(*args, **kwargs)
                cwd = args[args.index("--cwd") + 1]
                self.assertEqual(Path(cwd), self.task / "workspace")
                argv = args[args.index("--") + 1:]
                self.assertEqual(argv[1:3], ("-m", "chief_time.magpie_exec"))
                with patch.object(sys, "argv", list(argv[2:])), patch.object(os, "execve") as execve:
                    magpie_exec.main()
                executable, command, _ = execve.call_args.args
                self.assertEqual(executable, str(self.codex))
                self.assertEqual(command[-2:], ["--add-dir", str(self.task.resolve())])
                self.assertEqual(command[command.index("--model") + 1], "dummy/model")
                self.assertNotIn("--sandbox", command)
                h.add(binding("t1", 100, "codex"), cwd)
                return {"address": "t1"}

            original = h.call
            with closing(Store(self.task)) as s, patch.object(h, "call", side_effect=launch), \
                 patch.object(deployment, "start_driver"):
                deployment.start(s, h, None, "runtime:chief", None, True, False)
            self.assertNotIn("--add-dir", rt.select(self.task, "development")["argv"])

    def test_gateway_catalog_does_not_depend_on_runtime_installation(self):
        with fake_gateway(False) as port, patch.object(ec, "executable", return_value=None):
            ec.configure_gateway(self.catalog, port)
            snapshot = ec.discover(self.catalog)
            self.assertTrue(snapshot["magpieProvider"]["models"])
            for entry in snapshot["choices"]:
                if entry["source"] == "magpie":
                    self.assertFalse(entry["ready"])
                    self.assertEqual(entry["models"], snapshot["magpieProvider"]["models"])

    def test_provider_identity_requires_both_endpoint_and_token(self):
        url = "https://fixture.invalid/v1"
        fixture = self.base / "magpie"
        fixture.mkdir()
        config = fixture / "providers.json"
        data = [{"id":"auto", "anthropic":url, "responses":url, "key":"wrong"},
                {"id":"dummy", "anthropic":url, "responses":url, "keys":[{"key":"fixture-secret"}]}]
        config.write_text(json.dumps({"providers":data}))
        (self.home/"config.toml").write_text(f'model = "model"\nmodel_provider = "fixture"\n'
            f'[model_providers.fixture]\nbase_url = "{url}/"\nenv_key = "FIXTURE_TOKEN"\n')
        (self.home/"settings.json").write_text(json.dumps({"model":"sonnet", "env":{
            "ANTHROPIC_DEFAULT_SONNET_MODEL":"model[1m]", "ANTHROPIC_BASE_URL":url,
            "ANTHROPIC_AUTH_TOKEN":"fixture-secret"}}))
        wrapper = self.base / "legacy"
        wrapper.write_text(f'#!/bin/sh\nexport ANTHROPIC_BASE_URL="{url}"\n'
                           'export ANTHROPIC_AUTH_TOKEN="fixture-secret"\nexport ANTHROPIC_MODEL="model"\n'
                           f'touch "{self.base}/executed"\n')
        wrapper.chmod(0o700)
        custom = rt.register(self.catalog,"legacy","claude-code",str(wrapper),[])
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR":str(self.home),"XDG_CONFIG_HOME":str(self.base),
                                    "FIXTURE_TOKEN":"fixture-secret"}), fake_gateway(False) as port:
            ec.configure_gateway(self.catalog,port)
            def configured():
                snapshot = ec.discover(self.catalog)
                self.assertNotIn("fixture-secret", json.dumps(snapshot))
                self.assertNotIn(url, json.dumps(snapshot))
                return {c["id"]:c["configuredModel"] for c in snapshot["choices"] if "configuredModel" in c}
            self.assertEqual(configured(), {name:"dummy/model" for name in
                                             ("native:claude-code","native:codex")})
            with patch.object(ec, "magpie_models", return_value=[{"id":"dummy/fresh","label":"dummy/fresh"}]):
                snapshot = ec.discover(self.catalog)
                self.assertNotIn(custom["ref"], json.dumps(snapshot))
                with self.assertRaises(Conflict):
                    ec.ensure_choice(self.catalog, "magpie:claude-code", "dummy/model")
            self.assertFalse((self.base/"executed").exists())
            self.assertNotIn("fixture-secret", (self.catalog/rt.CATALOG_FILE).read_text())
            data[0]["key"] = "fixture-secret"
            config.write_text(json.dumps({"providers":data}))
            self.assertEqual(configured(), {})
            data[0]["key"] = "wrong"
            data[1]["anthropic"] = data[1]["responses"] = url + "/different"
            config.write_text(json.dumps({"providers":data}))
            self.assertEqual(configured(), {})

    def test_effort_is_bound_only_when_the_selected_model_offers_it(self):
        (self.home/"models_cache.json").write_text(json.dumps({"models":[
            {"slug":"sample","supported_reasoning_levels":[{"effort":"high"},{"effort":"bad flag"}]}]}))
        self.assertEqual(ec.native_models("codex")[0]["efforts"], ["high"])
        for choice, effort in [("native:codex","low"), ("native:claude-code","high")]:
            with self.assertRaises(Conflict):
                ec.ensure_choice(self.catalog,choice,"sample",effort)
        ref = ec.ensure_choice(self.catalog,"native:codex","sample","high")
        rt.pin(self.task,"development",ref)
        self.assertNotIn("effort", rt._load(self.task/rt.TASK_FILE)["development"])
        saved = rt.select(self.task,"development")
        self.assertEqual(saved["effort"], "high")
        self.assertIn('model_reasoning_effort="high"', saved["argv"])

    def test_only_model_sources_are_offered(self):
        custom=rt.register(self.catalog,"mscc","claude-code",str(self.claude),["--different"])
        with fake_gateway() as port:
            ec.configure_gateway(self.catalog,port,str(self.key))
            all_choices=ec.discover(self.catalog)["choices"]
            self.assertEqual({c["source"] for c in all_choices},{"native","magpie"})
            by={c["id"]:c for c in all_choices}
            self.assertNotIn(custom["ref"], by)
            self.assertEqual(by["native:codex"]["models"],[{"id":"native-cached","label":"Native cached"}])
            self.assertEqual([m["id"] for m in by["magpie:codex"]["models"]],["dummy/model","auto/group"])
            with self.assertRaises(Conflict):ec.ensure_choice(self.catalog,custom["ref"],"dummy/model")
            with self.assertRaisesRegex(Conflict,"not in the native catalog"):ec.ensure_choice(self.catalog,"native:codex","dummy/model")
            with self.assertRaisesRegex(Conflict,"select a model"):ec.ensure_choice(self.catalog,"magpie:codex","")
            one=ec.ensure_choice(self.catalog,"native:codex","native-cached")
            rt.pin(self.task,"development",one)
            self.assertEqual(rt.select(self.task,"development")["argv"],[str(self.codex),"--no-daemon","--model","native-cached"])
            rt.pin(self.task,"review",custom["ref"])
            self.assertEqual(rt.select(self.task,"review")["argv"],[str(self.claude),"--different"])
            self.assertEqual((self.home/"config.toml").read_text(),"native-home-not-touched")
            self.assertNotIn("test-key",json.dumps(ec.discover(self.catalog)))

    def test_provider_snapshot_states_do_not_expose_credentials(self):
        self.assertEqual(ec.discover(self.catalog)["magpieProvider"]["state"],"unconfigured")
        with fake_gateway() as port:
            ec.configure_gateway(self.catalog,port,str(self.key))
            result=ec.discover(self.catalog)["magpieProvider"]
            self.assertEqual(result["state"],"ready")
            self.assertEqual(result["endpoint"],f"http://127.0.0.1:{port}")
            self.assertEqual(len(result["models"]),2)
            self.assertNotIn(str(self.key),json.dumps(result))
            self.assertNotIn("test-key",json.dumps(result))
            self.key.chmod(0o644)
            result=ec.discover(self.catalog)["magpieProvider"]
            self.assertEqual(result["state"],"unavailable")
            self.assertEqual(result["models"],[])
            self.assertNotIn(str(self.key),json.dumps(result))

    def test_web_magpie_probe_save_stale_and_machine_isolation(self):
        other=self.base/"other-core";other.mkdir()
        with fake_gateway(False) as port:
            probe=lambda action,expect: core_peer.local_call(self.catalog,"magpie-connect",
                {"action":action,"port":str(port),"expect":str(expect)})
            self.assertEqual(probe("probe",0),{"status":200,"data":{"saved":False,"port":port,"modelCount":2}})
            self.assertIsNone(ec.gateway(self.catalog))
            self.assertEqual(probe("save",0)["status"],200)
            self.assertEqual(ec.gateway(self.catalog),{"port":port,"keyFile":None})
            self.assertIsNone(ec.gateway(other))
            self.assertEqual(probe("save",0)["status"],409)
            self.assertEqual(ec.discover(self.catalog)["magpieProvider"]["configuredPort"],port)
        self.assertEqual(ec.discover(self.catalog)["magpieProvider"]["state"],"unavailable")
        result=core_peer.local_call(self.catalog,"magpie-connect",{"action":"save","port":True,"expect":port})
        self.assertEqual(result["status"],400)
        self.assertEqual(ec.gateway(self.catalog)["port"],port)
        result=core_peer.local_call(self.catalog,"magpie-connect",{"action":"save","port":port,"expect":port,"keyFile":"/tmp/not-allowed"})
        self.assertEqual(result["status"],400)

    def test_web_never_moves_credential_to_another_port_or_saves_failed_check(self):
        with fake_gateway() as secured, fake_gateway() as wrong, fake_gateway(False) as open_port:
            self.assertEqual(core_peer.local_call(self.catalog,"magpie-connect",
                {"action":"save","port":wrong,"expect":0})["status"],409)
            self.assertIsNone(ec.gateway(self.catalog))
            ec.configure_gateway(self.catalog,secured,str(self.key))
            self.assertEqual(core_peer.local_call(self.catalog,"magpie-connect",
                {"action":"probe","port":secured,"expect":secured})["status"],200)
            self.assertEqual(core_peer.local_call(self.catalog,"magpie-connect",
                {"action":"save","port":open_port,"expect":secured})["status"],409)
            self.assertEqual(ec.gateway(self.catalog),{"port":secured,"keyFile":str(self.key)})
            self.assertTrue(ec.discover(self.catalog)["magpieProvider"]["credentialed"])

    def test_new_tasks_snapshot_core_defaults_atomically_without_starting(self):
        custom=rt.register(self.catalog,"legacy","claude-code",str(self.claude),["--no-default-change"])
        request=lambda role,choice,model="",expect="": core_peer.local_call(self.catalog,"runtime-default",
            {"role":role,"choice":choice,"model":model,"expect":expect})
        self.assertEqual(request("chief","native:codex","native-cached")["status"],200)
        self.assertEqual(request("development",custom["ref"],"override")["status"],409)
        self.assertEqual(request("development",custom["ref"])["status"],409)
        self.assertEqual(request("development","native:claude-code")["status"],200)
        development = rt.defaults(self.catalog)["development"]["ref"]
        self.assertEqual(rt.bindings(self.task),{})
        self.assertEqual(rt.defaults(self.base/"other"),{})
        delegated=handoff.create(self.catalog,"direct-handoff","fixture","Direct Goal")
        self.assertEqual(rt.bindings(delegated),rt.defaults(self.catalog))
        override=handoff.create(self.catalog,"explicit","fixture","Explicit Goal",chief_argv=[str(self.claude)])
        self.assertNotIn("chief",rt.bindings(override))
        self.assertEqual(rt.bindings(override)["development"]["ref"],development)
        data={"requestId":"1"*32,"title":"new","project":"fixture","goal":"fixture goal",
              "acceptance":"fixture acceptance","pipeline":"rook-delivery@1","scope":"develop"}
        r=core_peer.local_call(self.catalog,"task-create",data)
        self.assertEqual(r["status"],200,r)
        self.assertFalse(r["data"]["started"])
        first=self.catalog/r["data"]["thread"]
        old=rt.bindings(first)
        self.assertEqual(old["chief"]["model"],"native-cached")
        self.assertEqual(old["development"]["ref"],development)
        chief=old["chief"]["ref"]
        self.assertEqual(request("chief","",expect="incorrect")["status"],409)
        self.assertEqual(request("chief","",expect=chief)["status"],200)
        self.assertEqual(rt.bindings(first),old)
        self.assertEqual(core_peer.local_call(self.catalog,"task-create",data)["data"]["thread"],first.name)
        self.assertEqual(rt.bindings(first),old)
        second=core_peer.local_call(self.catalog,"task-create",{**data,"requestId":"2"*32})
        self.assertNotIn("chief",rt.bindings(self.catalog/second["data"]["thread"]))
        self.assertEqual(rt.bindings(self.catalog/second["data"]["thread"])["development"],old["development"])

    def test_provider_launch_excludes_only_its_loopback_host_from_proxy(self):
        proxy = {"HTTPS_PROXY": "http://proxy.invalid:8080", "NO_PROXY": "internal.invalid"}
        with fake_gateway() as port, patch.dict(os.environ, proxy):
            os.environ.pop("no_proxy", None)
            ec.configure_gateway(self.catalog, port, str(self.key))
            ref = ec.ensure_choice(self.catalog, "magpie:codex", "dummy/model")
            _, env = ec.isolated_launch(self.catalog, ref)
            self.assertEqual(env["NO_PROXY"], "internal.invalid,127.0.0.1")
            self.assertEqual(env["no_proxy"], env["NO_PROXY"])
            self.assertEqual(env["HTTPS_PROXY"], proxy["HTTPS_PROXY"])
            self.assertEqual(os.environ["NO_PROXY"], proxy["NO_PROXY"])

            provider = self.catalog / ".providers" / "fixture"
            provider.mkdir(parents=True)
            token = provider / "token"
            token.write_text("fixture-token")
            token.chmod(0o600)
            for url, expected in [
                ("https://example.invalid", "internal.invalid"),
                ("http://localhost", "internal.invalid,localhost"),
                ("http://[::1]", "internal.invalid,::1"),
            ]:
                with self.subTest(url=url):
                    (provider / "config.json").write_text(json.dumps({
                        "kind": "claude-code", "url": url, "models": ["fixture-model"],
                    }))
                    ref = ec.ensure_choice(self.catalog, "direct-fixture", "fixture-model")
                    _, env = ec.isolated_launch(self.catalog, ref)
                    self.assertEqual(env["NO_PROXY"], expected)

    def test_magpie_isolated_argv_resume_identity_and_failure_closed(self):
        with fake_gateway() as port:
            ec.configure_gateway(self.catalog,port,str(self.key))
            first=ec.ensure_choice(self.catalog,"magpie:codex","dummy/model")
            second=ec.ensure_choice(self.catalog,"magpie:codex","auto/group")
            claude=ec.ensure_choice(self.catalog,"magpie:claude-code","dummy/model")
            rt.pin(self.task,"development",first)
            planned=rt.select(self.task,"development")["argv"]
            self.assertIn("chief_time.magpie_exec",planned)
            argv,env=ec.isolated_launch(self.catalog,first,session="thread-same-fixture")
            argv2,env2=ec.isolated_launch(self.catalog,second)
            self.assertEqual(argv[-2:],["resume","thread-same-fixture"])
            self.assertEqual([x for x in argv if x.startswith("model_provider=")],[x for x in argv2 if x.startswith("model_provider=")])
            self.assertEqual(env["CODEX_HOME"],env2["CODEX_HOME"])
            self.assertNotEqual(env["CODEX_HOME"],str(self.home))
            self.assertNotIn("test-key"," ".join(argv))
            self.assertEqual(env["HOOPOE_MAGPIE_TOKEN"],"test-key")
            ca,ce=ec.isolated_launch(self.catalog,claude)
            self.assertNotIn("--setting-sources",ca)
            self.assertEqual(ce["ANTHROPIC_BASE_URL"],f"http://127.0.0.1:{port}")
            self.assertEqual((self.home/"config.toml").read_text(),"native-home-not-touched")
        with self.assertRaisesRegex(Conflict,"unavailable"):
            rt.select(self.task,"development")
        with self.assertRaisesRegex(Conflict,"unavailable"):
            ec.isolated_launch(self.catalog,first,session="thread-same-fixture")

    def test_stale_selection_profile_scope_and_no_silent_override(self):
        catalog=self.catalog
        with closing(Store(self.task)) as s:
            profile=s.profile()["id"]
        args={"goal":"task","profile":profile,"choice":"native:codex","model":"","role":"review","expect":""}
        first=core_peer.local_call(catalog,"runtime-select",args)
        self.assertEqual(first["status"],200)
        self.assertEqual(core_peer.local_call(catalog,"runtime-select",args),first)
        self.assertEqual(core_peer.local_call(catalog,"runtime-select",{**args,"model":"native-cached"})["status"],409)
        self.assertEqual(core_peer.local_call(catalog,"runtime-select",{**args,"profile":"different"})["status"],409)
        changed=core_peer.local_call(catalog,"runtime-select",{**args,"model":"native-cached","expect":first["data"]["ref"]})
        self.assertEqual(changed["data"]["model"],"native-cached")
        with closing(Store(self.task)) as s:
            self.assertEqual(web_api.get_state(s,"")["thread"]["runtimeBindings"]["review"]["source"],"native")

    def test_explicit_browser_connect_preserves_an_existing_gateway(self):
        with patch("chief_time.execution_choices.magpie_models",return_value=[{"id":"model"}]) as check:
            result=core_peer.local_call(self.catalog,"magpie-connect",{})
            self.assertEqual(result["status"],200)
            self.assertEqual(result["data"]["port"],3425)
            check.assert_called_once()
            ec.configure_gateway(self.catalog,4555,str(self.key))
            result=core_peer.local_call(self.catalog,"magpie-connect",{})
            self.assertEqual(result["data"]["port"],4555)
            self.assertEqual(ec.gateway(self.catalog)["keyFile"],str(self.key))
            check.assert_called_once()

    def test_key_permission_and_gateway_fingerprint(self):
        self.key.chmod(0o644)
        with self.assertRaisesRegex(Conflict,"owner-only"):
            ec.configure_gateway(self.catalog,3425,str(self.key))
        self.key.chmod(0o600)
        with fake_gateway() as port:
            ec.configure_gateway(self.catalog,port,str(self.key))
            ref=ec.ensure_choice(self.catalog,"magpie:codex","dummy/model")
            rt.pin(self.task,"development",ref)
            ec.configure_gateway(self.catalog,port+1,str(self.key))
            with self.assertRaisesRegex(Conflict,"pinned Magpie gateway changed"):
                rt.select(self.task,"development")


class ClaudeModelsTest(unittest.TestCase):
    def test_the_models_are_the_ones_this_machines_claude_code_offers(self):
        import tempfile
        from chief_time import execution_choices as choices
        with tempfile.TemporaryDirectory() as d:
            settings = Path(d) / "settings.json"
            settings.write_text(json.dumps({"env": {"ANTHROPIC_DEFAULT_SONNET_MODEL": "gate/other[1m]"}, "modelPicker": {"options": [
                {"model": "gate/opus-x[1m]", "label": "Opus X"}, {"model": "sonnet", "label": "again"}, {"model": "bad model"}, "junk"]}}))
            with patch.dict(os.environ, {"ANTHROPIC_DEFAULT_OPUS_MODEL": "", "ANTHROPIC_DEFAULT_HAIKU_MODEL": ""}):
                self.assertEqual(choices.native_models("claude-code", settings), [
                    {"id": "sonnet", "label": "Sonnet → gate/other[1m]"}, {"id": "opus", "label": "Opus"}, {"id": "haiku", "label": "Haiku"},
                    {"id": "gate/opus-x[1m]", "label": "Opus X"}])
                settings.write_text("not json")
                self.assertEqual([m["id"] for m in choices.native_models("claude-code", settings)], ["sonnet", "opus", "haiku"])
