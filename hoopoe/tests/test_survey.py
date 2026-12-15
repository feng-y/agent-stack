import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from chief_time import survey
from chief_time.store import Store,Conflict
from chief_time.bridge import HCError


class SurveyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.s=Store(self.tmp.name)
    def tearDown(self):
        self.s.close()
        self.tmp.cleanup()

    def fixture(self):
        return {"survey_id":"snapshot","observed_at":1,"project":None,
                "sessions":[{"address":"t1","sources":[{"id":"t1:hc","kind":"hc"},{"id":"t1:native","kind":"native"},{"id":"t1:git","kind":"git"}]},
                            {"address":"t2","sources":[{"id":"t2:hc","kind":"hc"}]}]}
    def report(self):
        return {"survey_id":"snapshot","goals":[
          {"members":["t1"],"goal":"actual goal","state":"needs_review","confidence":"grounded","progress":"native evidence","blocker":"test failed","next_action":"verify","evidence":["t1:native","t1:git"]},
          {"members":["t2"],"goal":"unknown objective","state":"unknown","confidence":"unknown","progress":"unknown","blocker":"no verified transcript","next_action":"inspect","evidence":["t2:hc"]}]}
    def test_grounded_report_covers_every_session_but_has_no_authority(self):
        data=self.fixture()
        survey.atomic_json(self.s.root/"survey.json",data)
        before=self.s.snapshot()
        result=survey.save_assessment(self.s,self.report())
        self.assertEqual("observation_only",result["assessment"]["authority"])
        self.assertEqual(before,self.s.snapshot())
        self.assertEqual(2,len(result["assessment"]["goals"]))
    def test_rejects_stale_duplicate_missing_and_forged_sources(self):
        for mutate in (
          lambda r:r.update(survey_id="previous"),
          lambda r:r["goals"].pop(),
          lambda r:r["goals"][1].update(members=["t1"]),
          lambda r:r["goals"][0].update(evidence=["t2:hc"]),
          lambda r:r["goals"][0].update(evidence=["t1:hc"],confidence="grounded"),
          lambda r:r["goals"][0].update(evidence=["t1:native"],state="settled_observed"),
          lambda r:r["goals"][0].update(state="settled_observed",confidence="partial")):
            with self.subTest(mutation=mutate):
                r=self.report();mutate(r)
                with self.assertRaises(Conflict):survey.validate(self.fixture(),r)
    def test_collect_observes_only_and_preserves_unlinked_sessions(self):
        class H:
            def __init__(self):self.calls=[]
            def discover(self,p=None):
                return [{"binding":{"address":"t1","app":"claude-code","session":None},"worktree":"/repo",
                         "title":"title","status":"working","profile":None,"role":None,"todo":None}]
            def checked(self,b):
                self.calls.append("checked")
                return {"status":{"state":"working","msg":"running"},"turn":1,"reported":True}
            def session_directory(self,m):return {}
            def call(self,*args,**kwargs):
                assert args[0]=="read",args
                self.calls.append("read")
                return {"text":"actual screen evidence","complete":True}
        h=H()
        with patch("chief_time.survey.repo_facts",return_value={"root":"/repo","head":"abc"}):
            before=self.s.snapshot()
            data=survey.collect(self.s,h)
        self.assertEqual(["checked","read","checked"],h.calls)
        self.assertEqual(["hc","screen","git"],[r["kind"] for r in data["sessions"][0]["sources"]])
        self.assertIsNone(data["sessions"][0]["native_session"])
        self.assertEqual(before,self.s.snapshot())
    def test_identity_replacement_discards_sample(self):
        class H:
            count=0
            def discover(self,p=None):
                return [{"binding":{"address":"t1","app":"claude-code","session":None},"worktree":"/repo","status":"done"}]
            def checked(self,b):
                self.count+=1
                if self.count>1:raise Conflict("identity changed")
                return {"status":{"state":"done"}}
            def session_directory(self,m):return {}
            def call(self,*args,**kwargs):return {"text":"old screen","complete":True}
        with patch("chief_time.survey.repo_facts",return_value={"root":"/repo"}):
            data=survey.collect(self.s,H())
        self.assertEqual("unknown",data["sessions"][0]["status"])
        self.assertEqual([],data["sessions"][0]["sources"])

if __name__=="__main__":unittest.main()
