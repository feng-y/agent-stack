"""Normal Pi exit uses the existing Goal action and binding history."""
from . import identity, pi_session, rook
from .bridge import HCError, action_key
from .store import Conflict, decode, encode, now


def accepted(s, goal, delivery):
    """The exact native reply a retirement relies on, with its Worker's verified binding."""
    record = s.row("SELECT * FROM group_native WHERE id=? AND todo_id=? AND role='worker' AND kind='native_reply'",
                   (delivery, goal["id"]))
    if not record or not (record["relation"] or "").startswith("chief-msg:"):
        raise Conflict("retirement requires the accepted reply ID from group-message")
    sent = s.row("SELECT * FROM actions WHERE id=? AND todo_id=? AND kind='send' AND state='confirmed'",
                 (record["relation"].split(":", 1)[1], goal["id"]))
    worker = s.row("SELECT * FROM workers WHERE worker_id=? AND todo_id=? AND route_state='bound'",
                   (record["worker_id"], goal["id"]))
    if not worker or not sent or sent["target"] != worker["binding"]:
        raise Conflict("accepted reply must be from the current bound Worker")
    binding = decode(worker["binding"])
    if not binding.get("pi_ref") or record["session_id"] != binding["pi_id"]:
        raise Conflict("retirement requires a verified local Pi Session")
    return record, worker, binding


def prepare(s, goal, generation, delivery):
    """Within completion's transaction, bind retirement to accepted native evidence."""
    record, worker, binding = accepted(s, goal, delivery)
    intent = {"delivery": delivery, "leaf": record["source"].removeprefix("pi native transcript / "),
              "evidence": goal["evidence"]}
    key = action_key(goal["id"],goal["revision"],"retire",binding,intent)
    spec = rook.gate(s,goal,"retire")
    s.db.execute("""INSERT INTO actions(id,todo_id,generation,revision,kind,target,intent,state,updated,created,worker_id,native_session,rook_spec)
                    VALUES(?,?,?,?,'retire',?,?,'prepared',?,?,?,?,?)""",
                 (key,goal["id"],generation,goal["revision"],encode(binding),encode(intent),now(),now(),
                  worker["worker_id"],binding["pi_id"],spec))


def admitted(s, h, action, binding):
    s.check_generation(action["generation"])
    goal = s.todo(action["todo_id"])
    if (goal["revision"] != action["revision"] or goal["mode"] != "auto" or
            goal["status"] != "completed" or "retire" not in goal["authority"]):
        raise Conflict("retirement lost Goal authority")
    rook.admitted(s,goal,action)
    worker = s.row("SELECT * FROM workers WHERE worker_id=? AND route_state='bound'",(action["worker_id"],))
    if not worker or worker["binding"] != action["target"]:
        raise Conflict("retirement lost Worker binding")
    t = h.checked(binding)
    if not identity.labels_match(t.get("labels") or {},s.profile()["id"],
                                 {"role":"worker","member_id":worker["worker_id"],"todo_id":goal["id"]}):
        raise Conflict("retirement lost native ownership")
    if (t.get("status") or {}).get("state") not in ("idle", "done"):
        raise Conflict("Worker is still executing or needs inspection")
    if pi_session.checked(binding,t) != decode(action["intent"])["leaf"]:
        raise Conflict("native Session moved past the accepted delivery")


def observe(s, h, action, binding):
    terminal = h.read(binding["address"])
    if h.core(binding["address"]) != binding["core"] or any(
            terminal.get(k) != binding[k] for k in ("created_ms", "pid")):
        raise Conflict("cannot verify the original terminal's exit")
    if terminal["state"] != "finished":
        return
    if terminal.get("exit_code") != 0 or terminal.get("signal") or not terminal.get("finished_ms"):
        raise Conflict("native terminal did not exit normally")
    receipt = {k: terminal.get(k) for k in ("address","created_ms","pid","state","exit_code","finished_ms")}
    receipt.update({"core": binding["core"], "session_id": binding["pi_id"], "session_file": binding["pi_file"]})
    with s.tx():
        if not s.row("SELECT id FROM actions WHERE id=? AND state='unknown'",(action["id"],)):
            return
        w = s.row("SELECT * FROM workers WHERE worker_id=?",(action["worker_id"],))
        if w and w["binding"] == action["target"]:
            s._archive_binding(w["worker_id"],w["todo_id"],binding,binding["pi_id"],w["joined_at"],"normal exit")
            s.db.execute("DELETE FROM workers WHERE worker_id=?",(w["worker_id"],))
        s.db.execute("UPDATE actions SET state='confirmed',receipt=?,updated=? WHERE id=?",
                     (encode(receipt),now(),action["id"]))
        s._publish("retired:"+action["id"],action["todo_id"],"result",
                   "Worker exited normally and was archived: "+binding["address"])


def advance(s, h):
    for a in s.rows("SELECT * FROM actions WHERE kind='retire' AND state IN ('prepared','unknown')"):
        binding = decode(a["target"])
        try:
            if a["state"] == "prepared":
                admitted(s,h,a,binding)
                with s.tx():
                    if not s.db.execute("UPDATE actions SET state='unknown',updated=? WHERE id=? AND state='prepared'",
                                        (now(),a["id"])).rowcount:
                        continue
                # The committed claim survives process loss. Recheck authority
                # under the write lock before the sole external invocation.
                with s.tx():
                    if not s.row("SELECT id FROM actions WHERE id=? AND state='unknown'",(a["id"],)):
                        continue
                    try:
                        admitted(s,h,a,binding)
                    except (Conflict, HCError) as e:
                        s.db.execute("UPDATE actions SET state='absent',receipt=?,updated=? WHERE id=?",
                                     (encode({"before_send":str(e)}),now(),a["id"]))
                        s._publish("retire-attention:"+a["id"],a["todo_id"],"attention",str(e))
                        continue
                    h.send(binding,"/quit",anonymous=True)
            observe(s,h,a,binding)
        except (Conflict, HCError) as e:
            with s.tx():
                s._publish("retire-attention:"+a["id"],a["todo_id"],"attention",str(e))
