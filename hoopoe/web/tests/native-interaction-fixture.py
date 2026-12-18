from contextlib import closing
from pathlib import Path
import sys

hoopoe = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(hoopoe/"src"), str(hoopoe/"tests")]
from chief_time import handoff, native_execution, pipeline, web_api
from chief_time.store import Store
from test_pipeline import DeliveryPipelineTests

work=Path(sys.argv[1])
catalog=work/"goals"
root=handoff.create(catalog,"fixture","Rook","Native controls",pipeline_id=pipeline.ROOK,owner_todo_id="work",
    initial_todo={"goal":"Check native interaction","acceptance":"Real browser with isolated driver","authority":["launch","send","worktree"]})
with closing(Store(root)) as s:
    path,_=DeliveryPipelineTests()._worktree(s,str(work),"work")
    native_execution.command(s,"work","register",{"worktree":path,"runtime":"codex"},
        lambda req: native_execution.local_request(work/"runtime.sock",req))
sys.exit(web_api.serve(catalog,"127.0.0.1",0))
