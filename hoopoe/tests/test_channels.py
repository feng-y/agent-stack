"""Channel registry, Channel admission and Channel in the Thread summary, through the Core peer and HTTP paths."""
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import goal_fixture
from chief_time import core_peer, handoff, web_api


def git_repo(path):
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


class ChannelTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.catalog = self.base / "goals"
        self.rook = git_repo(self.base / "src/rook")
        self.trees = self.base / "trees/rook"
        self.trees.mkdir(parents=True)

    def call(self, op, args):
        return core_peer.local_call(self.catalog, op, args)

    def link(self, name="rook", repo=None, root=None):
        return self.call("channel-link", {"name": name, "repo": str(repo or self.rook), "worktreeRoot": str(root or self.trees)})

    def task(self, request_id, channel=None):
        request = {"requestId": request_id * 32, "title": "Observe", "project": "rook", "goal": "watch the repo",
                   "acceptance": "status visible", "pipeline": "standard-delivery@1", "scope": "observe"}
        return self.call("task-create", {**request, **({"channel": channel} if channel is not None else {})})

    def test_link_accepts_only_an_existing_git_top_level_and_never_creates_directories(self):
        plain = self.base / "plain"
        plain.mkdir()
        missing = self.base / "missing"
        cases = [
            (self.link(repo=plain), "repo must be the top level of a Git checkout"),
            (self.link(repo=self.rook / "sub"), "repo must be an existing directory on this Core"),
            (self.link(repo="relative/rook"), "repo must be an absolute path"),
            (self.link(root=missing), "worktreeRoot must be an existing directory on this Core"),
            (self.link(root=self.rook), "worktreeRoot must differ from the source repo"),
            (self.link(name="#Rook"), "Channel name must use lowercase letters, digits, - or _"),
        ]
        for result, error in cases:
            self.assertEqual(result, {"status": 400, "error": error})
        self.assertFalse(missing.exists())
        self.assertFalse((self.rook / "sub").exists())
        self.assertEqual(self.call("channels", {}), {"status": 200, "data": []})

    def test_link_is_idempotent_and_keeps_source_repo_and_worktree_root_apart(self):
        entry = {"name": "rook", "repo": str(self.rook), "worktreeRoot": str(self.trees)}
        self.assertEqual(self.link(), {"status": 200, "data": entry})
        self.assertEqual(self.link(), {"status": 200, "data": entry})
        other = git_repo(self.base / "src/davinci")
        self.assertEqual(self.link(repo=other)["status"], 409)
        self.assertEqual(self.link(name="rook2")["status"], 409)
        self.assertEqual(self.link(name="davinci", repo=other, root=self.base / "trees")["status"], 200)
        self.assertEqual([c["name"] for c in self.call("channels", {})["data"]], ["rook", "davinci"])

    def test_admission_records_a_linked_channel_and_refuses_an_unlinked_one(self):
        self.link()
        self.assertEqual(self.task("a", "davinci"), {"status": 400, "error": "Channel is not linked on this Core"})
        self.assertFalse((self.catalog / ("task-" + "a" * 32)).exists())
        created = self.task("b", "rook")
        self.assertEqual(created["status"], 200)
        root = self.catalog / created["data"]["thread"]
        self.assertEqual(handoff.meta(root)["channel"], {"name": "rook", "repo": str(self.rook), "worktreeRoot": str(self.trees)})
        self.assertEqual(handoff.meta(root)["pipeline"]["id"], "standard-delivery@1")
        self.assertEqual(self.task("b", "rook"), created)
        self.assertEqual(self.task("b")["status"], 409)

    def test_summary_channel_comes_only_from_recorded_metadata(self):
        self.link()
        owned = self.task("c", "rook")["data"]["thread"]
        legacy = self.task("d")["data"]["thread"]
        handoff.create(self.catalog, "rook-named-thread", "rook", "rook in every text field")
        summaries = {t["thread"]: t for t in self.call("goals", {})["data"]}
        self.assertEqual(summaries[owned]["channel"], "rook")
        self.assertIsNone(summaries[legacy]["channel"])
        self.assertIsNone(summaries["rook-named-thread"]["channel"])
        self.assertEqual(summaries[owned]["stage"], None)

    def test_channel_and_template_settings_require_the_observed_version(self):
        entry = self.link()["data"]
        args = {**entry, "worktreeRoot":str(self.trees.parent), "expectRepo":entry["repo"],
                "expectWorktreeRoot":entry["worktreeRoot"]}
        change = self.call("channel-link", args)
        self.assertEqual(change["status"], 200)
        self.assertEqual(self.call("channel-link", args), change)
        self.assertEqual(self.call("channel-link", {**args,"worktreeRoot":entry["worktreeRoot"]})["status"],409)
        default = self.call("task-options", {})["data"]["defaultPipeline"]
        self.assertEqual(self.call("pipeline-default", {"template":"rook-delivery@1","expect":default})["status"],200)
        self.assertEqual(self.call("pipeline-default", {"template":default,"expect":default})["status"],409)
        self.assertEqual(self.call("pipeline-default", {"template":"custom-stages@2","expect":"rook-delivery@1"})["status"],409)
        setting = self.call("bot-settings", {"channel":"rook"})["data"]["fields"]["project"]
        change = {"channel":"rook","field":"project","text":"Project notes","expect":setting["version"]}
        self.assertEqual(self.call("bot-save", change)["status"],200)
        self.assertEqual(self.call("bot-save", {**change,"text":"Stale write"})["status"],409)
        self.assertEqual(self.call("bot-save", {**change,"channel":"unknown"})["status"],409)


class ChannelHttpTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.repo = git_repo(base / "repo")
        self.trees = base / "trees"
        self.trees.mkdir()
        dist = base / "dist"
        (dist / ".vite").mkdir(parents=True)
        (dist / "index.html").write_text("<title>Chief</title>")
        (dist / ".vite/manifest.json").write_text('{"index.html":{"file":"index.html"}}')
        for mock in (patch.object(web_api, "DIST", dist), patch.object(web_api.Handler, "log_message", lambda *a: None),
                     patch.dict(os.environ)):
            mock.start()
            self.addCleanup(mock.stop)
        os.environ.pop("HC_TERMINAL_ID", None)
        self.server = web_api.make_server(base / "goals", port=0)
        thread = threading.Thread(target=self.server.serve_forever)
        thread.start()
        self.addCleanup(lambda: (self.server.shutdown(), thread.join(), self.server.server_close()))
        self.cookie = None
        self.cookie = self.request("session", {"capability": self.server.capability})[2].split(";", 1)[0]

    def request(self, path, body=None):
        host = "127.0.0.1:%d" % self.server.server_address[1]
        headers = {"Host": host, **({"Cookie": self.cookie} if self.cookie else {})}
        if body is not None:
            headers.update({"Origin": "http://" + host, "Content-Type": "application/json"})
        with closing(http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=5)) as c:
            c.request("GET" if body is None else "POST", "/api/chief/v1/" + path, None if body is None else json.dumps(body), headers)
            r = c.getresponse()
            return r.status, json.loads(r.read()), r.getheader("Set-Cookie")

    def test_link_list_and_admit_through_the_workspace_peer_route(self):
        status, linked, _ = self.request("machines/local/channels", {"name": "repo", "repo": str(self.repo), "worktreeRoot": str(self.trees)})
        self.assertEqual((status, linked["worktreeRoot"]), (200, str(self.trees)))
        self.assertEqual(self.request("machines/local/channels")[:2], (200, [linked]))
        task = {"requestId": "e" * 32, "title": "Observe", "project": "repo", "goal": "g", "acceptance": "a",
                "pipeline": "standard-delivery@1", "scope": "observe"}
        self.assertEqual(self.request("machines/local/tasks", task)[0], 400)
        self.assertEqual(self.request("machines/local/tasks", {**task, "channel": "other"})[:2],
                         (400, {"error": {"code": "invalid", "message": "Channel is not linked on this Core"}}))
        status, created, _ = self.request("machines/local/tasks", {**task, "channel": "repo"})
        self.assertEqual(status, 200)
        unowned = self.request("machines/local/tasks", {**task, "requestId": "f" * 32, "channel": ""})[1]
        goals = {t["thread"]: t["channel"] for t in self.request("machines/local/goals")[1]}
        self.assertEqual(goals, {created["thread"]: "repo", unowned["thread"]: None})


if __name__ == "__main__":
    unittest.main()
