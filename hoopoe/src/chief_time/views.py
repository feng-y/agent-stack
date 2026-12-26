"""Bounded decision context derived from the same durable store."""
from contextlib import closing
import re
import sqlite3

from .store import decode


def valid_goal_name(name):
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", name))


def goal_roots(catalog):
    return [db.parent for db in sorted(catalog.glob("*/chief.db"))
            if valid_goal_name(db.parent.name)]


def goal_summary(root):
    """Read the same Global Goal summary used by the CLI and the Web."""
    with closing(sqlite3.connect((root / "chief.db").absolute().as_uri()+"?mode=ro",
                                 uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        chief = conn.execute("SELECT mode,health,observed_at FROM chief WHERE slot=1").fetchone()
        todos = conn.execute("SELECT t.id,g.goal,t.status,t.next_action,t.decision FROM todos t JOIN goal_revisions g ON g.todo_id=t.id"
                             " AND g.revision=(SELECT revision FROM goal_revisions WHERE todo_id=t.id"
                             " ORDER BY confirmed_at IS NULL,revision DESC LIMIT 1) ORDER BY t.priority DESC,t.id")
        retiring = conn.execute("SELECT todo_id,state FROM actions WHERE kind='retire' ORDER BY created")
        return {"goal": root.name, "chief": dict(chief), "todos": [dict(r) for r in todos],
                "retirements": [dict(r) for r in retiring]}


def history(s,todo_id=None,limit=20):
    where=" WHERE todo_id=?" if todo_id else ""
    args=(todo_id,limit) if todo_id else (limit,)
    return {
        "actions":[{**r,"target":decode(r["target"]),"intent":decode(r["intent"]),"receipt":decode(r["receipt"])}
                   for r in s.rows("SELECT * FROM actions"+where+" ORDER BY updated DESC,id DESC LIMIT ?",args)],
        "outbox":s.rows("SELECT * FROM outbox"+where+" ORDER BY created DESC,id DESC LIMIT ?",args)
    }


def brief(s):
    from . import survey
    todos=[s.todo(r["id"]) for r in s.rows("SELECT id FROM todos ORDER BY priority DESC,updated DESC,id")]
    active=[t for t in todos if t["status"] not in ("completed","cancelled")]
    workers=s.workers()
    return {
        "chief":s.profile(),"completed":sum(t["status"]=="completed" for t in todos),
        "topics":[{**{k:r[k] for k in ("id","goal","brief","cursor","updated")},
                   "todos":[t["id"] for t in active if t["topic_id"]==r["id"]],
                   "pending_events":s.row("SELECT COUNT(*) AS n FROM inbox WHERE topic_id=? AND settled=0",(r["id"],))["n"]}
                  for r in s.topics()],
        "todos":[{**{k:t[k] for k in ("id","project","goal","priority","status","mode","revision","spec_ref","next_action","unmet_dependencies","decision_id","decision")},
                  "eligible":s.ready(t),"workers":[{"address":w["address"],"status":(w["observed"] or {}).get("status")}
                      for w in workers if w["todo_id"]==t["id"]]} for t in active],
        "discovery_watch":survey.watch_status(s),
        "wake":s.open_wake(),
        "pending_events":s.row("SELECT COUNT(*) AS n FROM inbox WHERE settled=0")["n"],
        "unread":s.row("SELECT COUNT(*) AS n FROM outbox WHERE seen=0")["n"],
        "recent_unread":s.rows("SELECT id,todo_id,kind,substr(body,1,1000) AS body,created FROM outbox WHERE seen=0 ORDER BY created DESC LIMIT 8"),
        "uncertain_actions":s.rows("SELECT id,todo_id,kind,state FROM actions WHERE state IN ('prepared','unknown')"),
        "preferences":s.rows("SELECT id,substr(body,1,1000) AS body,source FROM memory WHERE active=1 AND kind='preference' AND scope='global' ORDER BY updated DESC LIMIT 8"),
        "launch_profiles":[r["name"] for r in s.rows("SELECT name FROM launch_profiles ORDER BY name")]
    }


def recall_memory(s,todo):
    """Bounded, scoped guidance from existing notes; never an authority source.

    Specific Todo/project notes take precedence within each kind while
    retaining space for global guidance in this Profile. Leave the rest
    in the existing index for explicit note-show.
    """
    scopes=tuple(dict.fromkeys(x for x in (todo["id"],todo["project"]) if x and x!="global"))
    marks=",".join("?" for _ in scopes)
    order="CASE scope "+" ".join("WHEN ? THEN "+str(i) for i in range(len(scopes)))+" END"
    select=("SELECT id,kind,scope,substr(body,1,1000) AS body,substr(source,1,512) AS source,"
            "updated,(length(body)>1000 OR length(source)>512) AS truncated "
            "FROM memory WHERE active=1 AND kind=? AND ")
    result=[]
    for kind,limit,reserve in (("preference",4,2),("project",2,1),("lesson",4,2)):
        shared=s.rows(select+"scope='global' ORDER BY updated DESC,id LIMIT ?",(kind,limit))
        specific=s.rows(select+"scope IN ("+marks+") ORDER BY "+order+",updated DESC,id LIMIT ?",
                        (kind,*scopes,*scopes,limit-min(reserve,len(shared)))) if scopes else []
        result.extend(specific)
        result.extend(shared[:limit-len(specific)])
    return result


def inspect_todo(s,todo_id,*,include_learning=False):
    from . import acceptance, goal
    t=s.todo(todo_id)
    answer = None
    if t["goal_revision"] is not None and t["status"] not in ("completed", "cancelled"):
        t["criterion_evidence"], answer = acceptance.assess(s, t)
        t["goal_state"] = goal.state(t)
    scopes=tuple(dict.fromkeys(["global",todo_id,t["project"]]));marks=",".join("?" for _ in scopes)
    detail={"todo":t,"eligible":s.ready(t),
            "topic":s.row("SELECT * FROM topics WHERE id=?",(t["topic_id"],)) if t["topic_id"] else None,
            "workers":[w for w in s.workers(active_only=False) if w["todo_id"]==todo_id],
            "history":history(s,todo_id,12),"timers":s.rows("SELECT id,due,payload FROM timers WHERE todo_id=? AND fired=0 AND cancelled=0 ORDER BY due",(todo_id,)),
            "memory":s.rows("SELECT id,kind,scope,source,updated FROM memory WHERE active=1 AND scope IN ("+marks+") ORDER BY updated DESC LIMIT 30",scopes),
            "pending_launches":[a for a in s.pending_launches() if a["todo_id"]==todo_id],
            "worktrees":s.rows("SELECT * FROM worktrees WHERE todo_id=? ORDER BY updated DESC",(todo_id,)),
            "delivery_target":s.row("SELECT * FROM delivery_targets WHERE todo_id=?",(todo_id,)),
            "reviews":s.rows("SELECT * FROM delivery_reviews WHERE todo_id=? ORDER BY created DESC LIMIT 10",(todo_id,))}
    from . import followup, handoff, pipeline
    bound = handoff.meta(s.root).get("pipeline")
    if bound and bound.get("ownerTodoId") == todo_id:
        detail["pipeline"] = pipeline.project(s, bound)
        detail["supervision"] = followup.projection(s,todo_id)
    # Only decision-context callers request bodies. The default Web Todo
    # and management overview continue exposing their existing memory views.
    if include_learning:
        if answer is not None:
            detail["reviewed_answer"] = answer
        detail["learning"]={"notes":recall_memory(s,t),"authority":"none"}
    return detail



def group_section(s):
    """A group timeline is a projection, not a second conversation runtime."""
    from html import escape
    from datetime import datetime
    from . import group as g
    def e(x):return escape(str(x if x is not None else ""),quote=True)
    rows=g.timeline(s,100)
    visible={r["id"] for r in rows}
    people=[]
    for m in g.members(s):
        if m["ended"]:continue
        stream=s.row("SELECT session_id,format FROM group_streams WHERE member=?",(m["key"],))
        label="Chief" if m["role"]=="chief" else m["address"]+" · "+m["todo_id"]
        state=(m.get("observed") or {}).get("status") or ("controller" if m["role"]=="chief" else "尚未观测")
        runtime="pi" if m["binding"].get("pi_ref") else stream["format"] if stream else None
        people.append('<span class="member">'+e(label)+' <small>'+e(state)+' · '+e(runtime+" 原生回复" if runtime else "等待原生关联")+'</small></span>')
    body=['<section class="group"><h2>Group Chat</h2><p class="meta">异步研发协作 · 原生 Session 仍独立 · 私有快照</p><div class="members">',''.join(people),'</div><div class="messages">']
    if not rows:body.append('<p class="meta">还没有群聊消息。通过 Chief Time 的 chat 或原生 Chief 对话交办。</p>')
    for r in rows:
        date=datetime.fromtimestamp(r["created"]).astimezone().strftime("%m-%d %H:%M:%S")
        if r["kind"]=="dispatch":tag="定向指令 · "+r["state"]
        elif r["kind"]=="worker_post":tag="Worker 主动消息 · "+r["state"]
        elif r["kind"]=="native_reply":tag="原生真实回复"
        elif r["kind"]=="terminal_output":tag="原始终端输出（非正式回复）"
        elif r["kind"]=="native_input":tag="原生输入（发送者未单独验证）"
        elif r["kind"]=="human_input":tag="用户输入 · "+r["state"]
        else:tag="管理记录 / 决策"
        body.append('<div id="'+e(r["id"].replace(":","-"))+'" class="message '+e(r["kind"])+'"><div class="message-head"><strong>'+e(r["speaker"])+'</strong><small>'+e(date+" · "+tag)+'</small></div>')
        if r.get("target"):
            body.append('<p class="mention">@'+e(r["target"])+'</p>')
            if r.get("runtime_state"):body.append('<p class="meta">接收者当前状态：'+e(r["runtime_state"])+'</p>')
            if r.get("reply_id"):
                if "native:"+r["reply_id"] in visible:body.append('<p class="meta"><a href="#native-'+e(r["reply_id"])+'">查看对应的真实回复</a></p>')
                else:body.append('<p class="meta">已有关联真实回复 · <code>group --thread '+e(r["id"])+'</code></p>')
        content='<div class="message-body">'+e(r["body"])+'</div>'
        if r["kind"]=="terminal_output":body.append('<details><summary>查看原始输出</summary>'+content+'</details>')
        else:body.append(content)
        if r.get("source") or r.get("relation"):
            body.append('<details class="source"><summary>来源与关联</summary><p>'+e(r.get("source"))+'</p><p>'+e(r.get("session"))+'</p><p>'+e(r.get("relation"))+'</p></details>')
        body.append('</div>')
    body.append('</div><p class="meta">发送入口：<code>chief-time chat</code>，或 <code>chief-time say @chief MESSAGE</code> / <code>chief-time say @hc-address MESSAGE</code>。网页本身只读。</p></section>')
    return ''.join(body)


def render_page(s):
    """Private, read-only status snapshot. All text originates in the Store."""
    from html import escape
    from datetime import datetime
    from .store import now

    def e(value):
        return escape(str(value if value is not None else ""),quote=True)

    def stamp(value):
        return datetime.fromtimestamp(value).astimezone().strftime("%m-%d %H:%M:%S") if value else "尚未观测"

    data=s.snapshot()
    recent=history(s,limit=20)["actions"]
    profile=data["chief"]
    todos=data["todos"]
    counts={k:sum(t["status"]==k for t in todos) for k in ("pending","active","reviewing","blocked","completed","cancelled")}
    labels={"pending":"待推进","active":"推进中","reviewing":"验收中","blocked":"阻塞","completed":"已完成","cancelled":"已取消"}
    body=[]
    body.append('<header><small>DEVELOPMENT SUPERVISOR</small><h1>Chief Time</h1><p>'+e(profile["mode"].upper()+" · "+profile["health"])+'</p>')
    binding=profile["binding"] or {}
    body.append('<p class="meta">Chief '+e(binding.get("app","未绑定"))+' · <code>'+e(binding.get("address","—"))+'</code> · generation '+e(profile["generation"])+'</p>')
    body.append('<p class="meta">最近真实观测 '+e(stamp(profile.get("observed_at")))+' · 快照生成 '+e(stamp(now()))+' · 本地只读</p></header>')
    body.append(group_section(s))
    from . import survey
    observed=survey.overview(survey.load(s))
    if observed:
        body.append('<section><h2>研发工作感知（只读）</h2><p class="meta">观测 '+e(stamp(observed["observed_at"]))+' · '+e(len(observed["sessions"]))+' 个会话；不是已接管目标。</p>')
        review=observed.get("assessment")
        if review:
            for x in review["goals"]:
                body.append('<article><h3>'+e(x["goal"])+'</h3><p class="meta">'+e(", ".join(x["members"])+" · "+x["state"]+" / "+x["confidence"])+'</p><p>进展：'+e(x["progress"])+'</p><p>阻塞：'+e(x["blocker"])+'</p><p>下一行动：'+e(x["next_action"])+'</p><p class="meta">证据：'+e(", ".join(x["evidence"]))+'</p></article>')
        else:
            body.append('<p>待 Chief 理解。当前仅为会话观察。</p>')
        body.append('</section>')
    body.append('<div class="metrics">'+''.join('<div><b>'+e(counts[k])+'</b><span>'+labels[k]+'</span></div>' for k in labels)+'</div>')
    body.append('<section><h2>需要你决定</h2>')
    waiting=[t for t in todos if t["decision"] and t["status"] not in ("completed","cancelled")]
    if not waiting:body.append('<p class="meta">没有待决策事项</p>')
    for t in waiting:
        body.append('<article><h3>'+e(t["goal"])+'</h3><p>'+e(t["decision"])+'</p><p>'+e(t["decision_basis"])+'</p><p class="meta">决策 '+e(t["decision_id"])+' · rev '+e(t["revision"])+'；在 Chief 对话中答复。</p></article>')
    body.append('</section>')

    groups=[("正在管理",lambda t:t["status"] not in ("completed","cancelled") and s.ready(t)),
            ("等待、依赖与人工接管",lambda t:t["status"] not in ("completed","cancelled") and not s.ready(t)),
            ("近期结果",lambda t:t["status"] in ("completed","cancelled"))]
    for title,pred in groups:
        body.append('<section><h2>'+title+'</h2>')
        items=[t for t in todos if pred(t)]
        if not items:body.append('<p class="meta">无</p>')
        for t in items:
            body.append('<article><div class="row"><h3>'+e(t["goal"])+'</h3><span>'+e(labels.get(t["status"],t["status"])+" / "+t["mode"])+'</span></div>')
            body.append('<p class="meta">'+e(t["project"] or "未指定项目")+' · '+e(t["id"])+' · P'+e(t["priority"])+' · rev '+e(t["revision"])+'</p>')
            if t["spec_ref"]:body.append('<p>方案：<code>'+e(t["spec_ref"])+'</code></p>')
            if t["unmet_dependencies"]:body.append('<p>等待依赖：'+e(", ".join(t["unmet_dependencies"]))+'</p>')
            if t["decision_answer"]:body.append('<p>已答复：'+e(t["decision_answer"]["answer"])+'</p>')
            body.append('<p>下一行动：'+e(t["next_action"])+'</p><p>验收：'+e(t["acceptance"])+'</p>')
            for w in data["workers"]:
                if w["todo_id"]!=t["id"]:continue
                body.append('<p class="meta">Worker <code>'+e(w["address"])+'</code> · '+e((w["observed"] or {}).get("status") or "未观测")+' · '+e(w["worktree"])+' · <code>hc attach '+e(w["address"])+'</code></p>')
            for timer in data["timers"]:
                if timer["todo_id"]==t["id"]:body.append('<p class="meta">复查 '+e(stamp(timer["due"]))+'</p>')
            if t["evidence"]:body.append('<details><summary>验收证据（'+e(len(t["evidence"]))+'）</summary><ul>'+''.join('<li>'+e(v)+'</li>' for v in t["evidence"])+'</ul></details>')
            body.append('</article>')
        body.append('</section>')
    wake=data["wake"]
    body.append('<section><h2>运行与待核对</h2><p>待处理事件 '+e(len(data["pending"]))+' · 唤醒 '+e(wake["state"] if wake else "无")+' · 等待关联 Worker '+e(len(data["pending_launches"]))+'</p>')
    for a in data["uncertain"]:
        body.append('<p>'+e(a["todo_id"]+" / "+a["kind"]+" / "+a["state"])+' · <code>'+e(a["id"])+'</code></p>')
    body.append('</section><section><h2>管理历史</h2>')
    for r in data["outbox"]:
        body.append('<article><p class="meta">'+e(stamp(r["created"])+" · "+r["kind"]+(" · 已读" if r["seen"] else " · 未读"))+'</p><p>'+e(r["body"])+'</p></article>')
    if recent:
        body.append('<details><summary>最近动作回执（'+e(len(recent))+'）</summary>')
        for a in recent:
            body.append('<p>'+e(stamp(a["updated"])+" · "+a["todo_id"]+" · "+a["kind"]+" · "+a["state"])+' · <code>'+e(a["id"])+'</code></p>')
        body.append('</details>')
    body.append('</section><section><h2>Memory 索引</h2><ul>')
    for m in data["memory"]:
        body.append('<li>'+e(m["kind"]+" / "+m["scope"]+" · "+m["id"])+'<br><small>'+e(m["source"])+'</small></li>')
    body.append('</ul></section>')
    return ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Chief Time</title>'
            '<style>:root{color-scheme:light dark;--line:#8885}*{box-sizing:border-box}body{font:15px/1.6 system-ui,sans-serif;max-width:900px;margin:auto;padding:24px;color:CanvasText;background:Canvas}header{padding:12px 0 20px}h1{font-size:30px;line-height:1.2;margin:.3em 0}h2{font-size:19px;margin:22px 0 12px}h3{font-size:15px;margin:0}p{margin:6px 0}.meta,small{opacity:.72;font-size:13px}.metrics{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}.metrics div{border:1px solid var(--line);padding:12px;border-radius:9px;display:flex;flex-direction:column}.metrics b{font-size:23px}.metrics span{font-size:13px}.row{display:flex;justify-content:space-between;gap:8px;align-items:baseline}.row span{font-size:12px;flex-shrink:0;opacity:.8}article{border-top:1px solid var(--line);padding:12px 0}p,li,code,h3,summary{overflow-wrap:anywhere}code{font-size:.9em}summary{cursor:pointer}section{margin-bottom:26px}.members{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:12px}.member{border:1px solid var(--line);border-radius:6px;padding:5px 8px;font-size:13px}.member small{display:block;font-size:11px}.messages{border-top:1px solid var(--line);border-bottom:1px solid var(--line);padding:12px 0}.message{margin:0 0 13px 0;padding:10px 12px;border-radius:9px;background:#8881;max-width:92%;overflow-wrap:anywhere}.message-head{display:flex;align-items:baseline;justify-content:space-between;gap:8px;flex-wrap:wrap}.message-body{white-space:pre-wrap;margin-top:6px}.human_input{margin-left:auto;border:1px solid var(--line)}.message.dispatch{border-left:3px solid #6689af}.message.native_reply{border-left:3px solid #588e79}.message.management_record{font-size:13px;max-width:100%;background:none;border-left:1px solid var(--line)}.mention{color:#5885b9;font-weight:600}.source{margin-top:6px;font-size:12px;opacity:.75}@media(max-width:450px){body{padding:16px}.row{display:block}}</style>'
            +''.join(body)+'</html>')


def ui_state(s,limit=80,todo=None,thread=None,include_patrol=False):
    """One bounded read for the native Herdr client. No runtime polling."""
    from . import group as g
    from . import survey
    data=s.snapshot()
    for t in data["todos"]:
        t["delivery_target"]=s.row("SELECT * FROM delivery_targets WHERE todo_id=?",(t["id"],))
        t["latest_review"]=s.row("SELECT id,state,head_sha,updated FROM delivery_reviews WHERE todo_id=? ORDER BY created DESC LIMIT 1",(t["id"],))
        t["worktrees"]=s.rows("SELECT path,branch,state FROM worktrees WHERE todo_id=? ORDER BY updated DESC",(t["id"],))
    profile=data["chief"]
    roster=[]
    for m in g.members(s):
        if m["ended"]:continue
        obs=m.get("observed") or {}
        roster.append({k:m[k] for k in ("member_id","handle","address","role","todo_id","native_session")} |
                      {"status":obs.get("status") or ("controller" if m["role"]=="chief" else "unobserved"),
                       "mode":s.todo(m["todo_id"])["mode"] if m["todo_id"] else profile["mode"],
                       "worktree":m["worktree"]})
    return {"profile":{k:profile[k] for k in ("id","mode","health","generation","observed_at")},
            "members":roster,"todos":data["todos"],"memory":data["memory"],
            "messages":g.timeline(s,limit,todo,thread,include_patrol),"patrol_count":g.patrol_count(s),"unread_outbox":sum(not r["seen"] for r in data["outbox"]),
             "wake":data["wake"],"uncertain":len(data["uncertain"]),"survey":survey.overview(survey.load(s)),"discovery_watch":survey.watch_status(s)}
