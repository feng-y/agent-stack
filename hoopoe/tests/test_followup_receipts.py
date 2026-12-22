from contextlib import closing
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

from chief_time import followup, handoff, native_execution, native_pipeline, pipeline
from chief_time.store import Conflict, Store
from test_delivery_continuation import installed_native_host
from test_lifecycle import binding


def goal(d):
    root = handoff.create(Path(d)/"goals","task","Fixture","Deliver",pipeline_id=pipeline.ROOK,owner_todo_id="work",
                          initial_todo={"goal":"Deliver","acceptance":"Evidence","authority":[]})
    s = Store(root)
    s.activate(binding("fixture-chief",1),auto=True)
    t = s.todo("work")
    s.change_todo("work",t["revision"],status="active",mode="auto")
    return s


def plan(s, socket, state, task="plan:dev"):
    s._event("native-pipeline:work","work","pipeline.native_plan",{})
    s.db.execute("UPDATE inbox SET payload=? WHERE id='native-pipeline:work'",(json.dumps({
        "identity":"plan","goal_revision":s.todo("work")["work_revision"],"config":{},"profile":s.profile()["id"],"socket":socket,
        "checkpoint":{"state":state,"stage":"implementation","turn":"turn-1","nativeTask":task}}),))
    s.db.commit()


class FollowupReceiptTest(unittest.TestCase):
    def test_a_plan_waiting_on_a_native_turn_is_read_by_receipt_and_its_timer_is_only_a_fallback(self):
        with TemporaryDirectory() as d, patch("chief_time.native_execution.configured_socket",return_value=d+"/native.sock"):
            with closing(goal(d)) as s:
                for state in followup.NATIVE_WAIT:
                    with self.subTest(state=state):
                        plan(s,d+"/native.sock",state)
                        self.assertEqual(followup.targets(s),[{"todo":"work","intervalMs":60000}])
                        self.assertEqual(followup.waits(s),[{"todo":"work","task":"plan:dev","socket":d+"/native.sock"}])
                plan(s,d+"/native.sock","stage_completed")
                self.assertEqual(followup.targets(s),[{"todo":"work","intervalMs":3000}])
                self.assertEqual(followup.waits(s),[])
                plan(s,d+"/other.sock","running")
                self.assertEqual(followup.waits(s),[],"a plan pinned to another Workspace socket is not read here")

    def test_the_reader_turns_each_newest_settled_turn_into_one_receipt_and_stops_when_unwanted(self):
        calls, released = [], threading.Event()
        runner = native_pipeline.Runner(Path("/nonexistent"))

        def request(path, req):
            calls.append((path,req))
            if len(calls) == 1:
                return {"settled":{"sequence":7,"turn":"turn-1"}}
            if len(calls) == 2:
                raise Conflict("native host is not running on this Workspace")
            released.wait(5)
            runner.wanted = set()
            return {"settled":None}

        runner.request = request
        runner.stop_event.wait = lambda timeout=None: False
        key = ("/goals/a","work","/sock","plan:dev")
        runner.follow([{"root":"/goals/a","todo":"work","socket":"/sock","task":"plan:dev"}])
        self.assertTrue(runner.wake.wait(5))
        self.assertEqual(runner.receipts,[{"root":"/goals/a","todo":"work","eventId":"native-turn:plan:dev:turn-1:settled"}])
        released.set()
        reader = runner.readers.get(key)
        if reader:
            reader.join(5)
        self.assertNotIn(key,runner.readers)
        self.assertEqual([req for _,req in calls],[
            {"op":"wait","task":"plan:dev","after":0,"timeoutMs":native_pipeline.WAIT_MS},
            {"op":"wait","task":"plan:dev","after":7,"timeoutMs":native_pipeline.WAIT_MS},
            {"op":"wait","task":"plan:dev","after":7,"timeoutMs":native_pipeline.WAIT_MS}])

    def test_tick_hands_each_receipt_to_the_supervisor_of_its_own_goal(self):
        with TemporaryDirectory() as d, patch("chief_time.native_execution.configured_socket",return_value=d+"/native.sock"):
            with closing(goal(d)) as s:
                plan(s,d+"/native.sock","running")
                root = str(s.root)
            seen = Path(d)/"stdin.json"
            node = Path(d)/"node"
            node.write_text(f"#!{sys.executable}\nimport sys\nopen({str(seen)!r},'w').write(sys.stdin.read())\n")
            node.chmod(0o700)
            entry = Path(d)/"supervision.ts"
            entry.write_text("")
            receipt = {"root":root,"todo":"work","eventId":"native-turn:plan:dev:turn-1:settled"}
            other = {"root":d+"/goals/elsewhere","todo":"work","eventId":"native-turn:x:y:settled"}
            with patch.dict(os.environ,{"CHIEF_SUPERAGENT_NODE":str(node),"CHIEF_SUPERAGENT_FOLLOWUP":str(entry)}):
                waits = followup.tick(Path(d)/"goals",threading.Event(),[receipt,other])
            batch = json.loads(seen.read_text())
            self.assertEqual([(b["root"],b["tasks"],b["receipts"]) for b in batch],
                             [(root,[{"todo":"work","intervalMs":60000}],[{"todo":"work","eventId":receipt["eventId"]}])])
            self.assertEqual(waits,[{"root":root,"todo":"work","task":"plan:dev","socket":d+"/native.sock"}])

    def test_after_a_restart_an_existing_receipt_is_in_the_first_batch_with_the_overdue_timer(self):
        with TemporaryDirectory() as d, patch("chief_time.native_execution.configured_socket",return_value=d+"/native.sock"):
            with closing(goal(d)) as s:
                plan(s,d+"/native.sock","running")
                root = str(s.root)
            seen = Path(d)/"stdin.json"
            node = Path(d)/"node"
            node.write_text(f"#!{sys.executable}\nimport sys\nopen({str(seen)!r},'w').write(sys.stdin.read())\n")
            node.chmod(0o700)
            entry = Path(d)/"supervision.ts"
            entry.write_text("")
            asked = []

            def request(path, req):
                asked.append((path,req))
                return {"settled":{"sequence":4,"turn":"turn-1"}}

            with patch.dict(os.environ,{"CHIEF_SUPERAGENT_NODE":str(node),"CHIEF_SUPERAGENT_FOLLOWUP":str(entry)}):
                followup.tick(Path(d)/"goals",threading.Event(),catch_up=request)
            self.assertEqual(asked,[(d+"/native.sock",{"op":"wait","task":"plan:dev","after":0,"timeoutMs":0})],
                             "the catch-up read does not hold a long-poll")
            self.assertEqual(json.loads(seen.read_text())[0]["receipts"],
                             [{"todo":"work","eventId":"native-turn:plan:dev:turn-1:settled"}])

    def test_only_the_first_tick_after_start_catches_up(self):
        calls = []

        def tick(catalog, stop, receipts=(), catch_up=None):
            calls.append(catch_up)
            if len(calls) == 2:
                stop.set()
            return []

        runner = native_pipeline.Runner("/goals",interval=0,request=lambda p,r:None)
        with patch.object(followup,"tick",tick):
            runner._serve()
        self.assertEqual([c is runner.request for c in calls],[True,False])

    def test_a_real_native_host_turn_reaches_the_reader_as_its_own_receipt(self):
        with TemporaryDirectory() as d:
            path = Path(d)
            socket = path/"native.sock"
            started = time.monotonic()
            with installed_native_host(path,socket):
                call = lambda req: native_execution.local_request(str(socket),req)
                task = call({"op":"register","task":"plan:dev","worktree":d,"runtime":"claude","permissionMode":"auto"})
                waiting = []
                second = threading.Event()

                def request(p,req):
                    waiting.append(req["after"])
                    if len(waiting) == 2:
                        second.set()
                    return native_execution.local_request(p,req)

                runner = native_pipeline.Runner(path/"goals",request=request)
                runner.follow([{"root":"/goals/a","todo":"work","socket":str(socket),"task":"plan:dev"}])
                call({"op":"submit","task":"plan:dev","turn":"turn-1","text":"Develop","epoch":task["epoch"]})
                self.assertTrue(runner.wake.wait(10),"the settled turn woke the Runner")
                self.assertEqual(runner.receipts,[{"root":"/goals/a","todo":"work","eventId":"native-turn:plan:dev:turn-1:settled"}])
                runner.wanted = set()
                runner.stop_event.set()
                self.assertTrue(second.wait(5),"the reader holds its next long-poll")
                time.sleep(0.5)  # let that long-poll reach the host before it is told to stop
            # The host stops at once even with that long-poll open.
            self.assertLess(time.monotonic()-started,20)


if __name__ == "__main__":
    unittest.main()
