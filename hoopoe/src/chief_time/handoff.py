"""Thread = one Goal Profile in the local catalog. Open, hand off and read one through the existing core."""
from contextlib import closing, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import time
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

from . import group, pipeline
from .bridge import HCError, terminal_ended
from .deployment import atomic_json, sha, start, start_driver
from .store import AUTHORITY, Conflict, Store, decode, now
from .views import goal_roots, valid_goal_name

META = "thread.json"
CHIEF_PROFILE = "chief"
# The update prompt is not a trust decision, so a Chief never stops on it; hook trust still goes to the user.
DEFAULT_CHIEF_ARGV = ["codex", "-c", "check_for_update_on_startup=false"]
# Native start dialogs a waiting Chief can show. The user answers them in the Chief's terminal; Chief Time never does.
DIALOGS = (("Hooks need review", "hooks_review"), ("hooks need review before they can run.", "hooks_review"), ("Update available", "update"), ("trust the contents", "directory_trust"))
WEB_ENTRY = ".web.json"
TEXT = 16000
REQUEST_ID = re.compile(r"[A-Za-z0-9._:-]{1,200}")


def meta(root):
    try:
        return json.loads((Path(root) / META).read_text())
    except (OSError, ValueError):
        return {}


@contextmanager
def catalog_lock(catalog):
    catalog.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (catalog / ".threads.lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def text(b, key, required=False, limit=TEXT):
    v = b.get(key, "")
    if not isinstance(v, str) or len(v) > limit or (required and not v.strip()):
        raise Conflict("%s must be %stext up to %d characters" % (key, "nonempty " if required else "", limit))
    return v.strip()


def artifacts(items):
    """A path artifact is pinned to its bytes now; the Web refuses to show it once they change."""
    if not isinstance(items, list) or len(items) > 20:
        raise Conflict("artifacts must be a list of at most 20 entries")
    out = []
    for a in items:
        if not isinstance(a, dict) or set(a) - {"path", "url", "title", "version"} or ("path" in a) == ("url" in a):
            raise Conflict("each artifact has exactly one of path or url, plus optional title/version")
        title = text(a, "title", limit=200)
        if "path" in a:
            p = Path(text(a, "path", True, 4096))
            if not p.is_absolute() or not p.is_file():
                raise Conflict("artifact path must be an existing absolute file: %s" % p)
            out.append({"title": title or p.name, "path": str(p.resolve()), "sha256": sha(p), "size": p.stat().st_size})
        else:
            url = text(a, "url", True, 2048)
            if not re.match(r"https?://", url) or re.search(r"[#?&](cap|token|key|secret|auth)=", url, re.I):
                raise Conflict("artifact url must be http(s) without credentials or capabilities")
            out.append({"title": title or url, "url": url, "version": text(a, "version", limit=200)})
    return out


def identity(a):
    """A local file is its canonical path at one sha256; a link is its URL at one version."""
    return ("path", a["path"], a["sha256"]) if "path" in a else ("url", a["url"], a.get("version", ""))


def merge_artifacts(items):
    """One entry per Artifact identity, keeping every request that cited it; also folds records written before this rule."""
    out, seen = [], {}
    for a in items:
        cited = a.get("requests") or ([a["request"]] if a.get("request") else [])
        k = identity(a)
        if k not in seen:
            seen[k] = {**{f: v for f, v in a.items() if f not in ("request", "requests")}, "requests": []}
            out.append(seen[k])
        seen[k]["requests"] += [r for r in cited if r not in seen[k]["requests"]]
    return out


def cite_artifacts(root, items, request, todo_id=None, store=None, source_kind="user_attach",
                   created_by="user", pinned_by="user"):
    """Pin artifacts in SQLite first, then refresh the handoff cache.

    A Profile with no Todo (or several equally current Todos) cannot own a v11
    artifact. That thread-only citation stays in thread.json; it is not a
    second artifact owner.
    """
    s = store
    owned = s is None
    if owned:
        s = Store(root)
    try:
        for a in items:
            try:
                s.pin_artifact(todo_id, path=a.get("path"), url=a.get("url"), version=a.get("version"),
                               title=a["title"], created_by=created_by, pinned_by=pinned_by,
                               source_kind=source_kind, source_id=request)
            except Conflict as e:
                if "artifact requires a Todo owner" not in str(e) and "artifact owner is ambiguous" not in str(e):
                    raise
        try:
            cache = s.sync_artifact_cache()
        except (OSError, ValueError) as e:
            cache = {"state": "failed", "error": str(e)[:300]}
    finally:
        if owned:
            s.close()
    m = meta(root)
    old = m.get("artifacts", [])
    merged = merge_artifacts(old + [dict(a, requests=[request]) for a in items])
    if merged != old:
        try:
            atomic_json(Path(root) / META, {**m, "artifacts": merged})
        except OSError as e:
            cache = {"state": "failed", "error": str(e)[:300]}
    return cache


def validate(b):
    if not isinstance(b, dict):
        raise Conflict("handoff must be a JSON object")
    unknown = set(b) - {"requestId", "source", "project", "thread", "title", "summary", "authorization",
                        "openQuestions", "progress", "remaining", "artifacts", "workers", "delegate", "pipeline"}
    if unknown:
        raise Conflict("unknown handoff fields: " + ", ".join(sorted(unknown)))
    rid = b.get("requestId")
    if not isinstance(rid, str) or not REQUEST_ID.fullmatch(rid):
        raise Conflict("requestId must be a stable id of letters, digits, . _ : -")
    src = b.get("source")
    if not isinstance(src, dict) or set(src) - {"system", "conversation", "turn", "url"}:
        raise Conflict("source must be {system, conversation, turn?, url?}")
    source = {k: text(src, k, k in ("system", "conversation"), 500) for k in ("system", "conversation", "turn", "url")}
    if source["url"] and not re.match(r"https?://", source["url"]):
        raise Conflict("source url must be http(s); omit it when the caller has none")
    qs = b.get("openQuestions", [])
    if not isinstance(qs, list) or any(not isinstance(q, str) or len(q) > 2000 for q in qs):
        raise Conflict("openQuestions must be a list of short texts")
    workers = b.get("workers", [])
    if not isinstance(workers, list) or any(not isinstance(w, dict) or set(w) != {"address", "scope"}
                                            or not all(isinstance(w[k], str) and w[k].strip() for k in w) for w in workers):
        raise Conflict("workers must be [{address, scope}]")
    d = b.get("delegate")
    if d is not None:
        if not isinstance(d, dict) or set(d) - {"id", "goal", "acceptance", "allow"}:
            raise Conflict("delegate must be {id?, goal, acceptance, allow?}")
        allow = d.get("allow", [])
        if not isinstance(allow, list) or set(allow) - AUTHORITY:
            raise Conflict("delegate.allow may contain " + ", ".join(sorted(AUTHORITY)))
        d = {"id": d.get("id") or "work", "goal": text(d, "goal", True), "acceptance": text(d, "acceptance", True),
             "allow": sorted(set(allow))}
        if not valid_goal_name(d["id"]):
            raise Conflict("delegate.id must use lowercase letters, digits, - or _")
    thread = b.get("thread")
    if thread is not None and (not isinstance(thread, str) or not valid_goal_name(thread)):
        raise Conflict("thread must use lowercase letters, digits, - or _")
    if "pipeline" in b:
        pipeline.bind(b["pipeline"])
    return {"requestId": rid, "pipeline": b.get("pipeline"), "source": source, "thread": thread, "project": text(b, "project", True, 80),
            "title": text(b, "title", limit=200), "summary": text(b, "summary", True),
            "authorization": text(b, "authorization"), "openQuestions": [q.strip() for q in qs if q.strip()],
            "progress": text(b, "progress"), "remaining": text(b, "remaining"),
            "artifacts": artifacts(b.get("artifacts", [])), "workers": workers, "delegate": d}


def message(r):
    src = r["source"]
    lines = ["[Handoff %s] 来自 %s 会话 %s%s" % (r["requestId"], src["system"], src["conversation"],
                                             " / turn " + src["turn"] if src["turn"] else ""),
             "项目：" + r["project"] + ("；标题：" + r["title"] if r["title"] else ""), "", "## 目标 / 当前结论", r["summary"]]
    for title, body in (("用户授权", r["authorization"] or "未声明。讨论和交办本身不是实施授权。"),
                        ("当前进度", r["progress"]), ("剩余工作", r["remaining"])):
        if body:
            lines += ["", "## " + title, body]
    if r["openQuestions"]:
        lines += ["", "## 未决问题"] + ["- " + q for q in r["openQuestions"]]
    if r["artifacts"]:
        lines += ["", "## Artifact（原文件，读取前核对 sha256）"]
        lines += ["- %s: `%s` sha256=%s size=%d" % (a["title"], a["path"], a["sha256"], a["size"]) if "path" in a
                  else "- %s: %s%s" % (a["title"], a["url"], " version " + a["version"] if a["version"] else "")
                  for a in r["artifacts"]]
    if r["workers"]:
        lines += ["", "## 用户声明的既有 Worker（未绑定；接管仍需用户 bind）"]
        lines += ["- %s: %s" % (w["address"], w["scope"]) for w in r["workers"]]
    d = r["delegate"]
    lines += ["", "## 交办 Todo", "Todo `%s` 已按用户授权建立：%s；验收：%s；authority=%s" % (
        d["id"], d["goal"], d["acceptance"], ",".join(d["allow"]) or "none") if d else "无。只讨论，未建立可执行 Todo。"]
    return "\n".join(lines)


def message_id(name, request_id):
    return hashlib.sha256(("%s\0%s" % (name, request_id)).encode()).hexdigest()[:32]


def find(catalog, key):
    hits = [root for root in goal_roots(catalog) if meta(root).get("source") == key]
    if len(hits) > 1:
        raise Conflict("source maps to more than one Thread: " + ", ".join(r.name for r in hits))
    return hits[0] if hits else None


def create(catalog, name, project, title, source=None, chief_argv=None, pipeline_id=None, owner_todo_id=None, *, initial_todo=None, metadata=None):
    """Publish a Profile and its initial bindings; a blank Thread still has no executable Todo."""
    from .runtime_catalog import TASK_FILE, defaults
    runtime_bindings=defaults(catalog)
    if chief_argv:
        runtime_bindings.pop("chief",None)  # an explicit operator launch profile still wins
    binding = pipeline.bind(pipeline_id if pipeline_id is not None else pipeline.default_for(catalog), owner_todo_id, catalog=catalog)
    if binding.get("chiefAccepts"):
        group.human_only_in(catalog)
    root = catalog / name
    if root.exists():
        raise Conflict("Thread name already exists")
    staged = catalog / (".thread-" + name)
    if staged.exists():
        raise Conflict("Thread %s is being created" % name)
    try:
        with closing(Store(staged)) as s:
            group.human_only(s)
            s.save_launch_profile(CHIEF_PROFILE, chief_argv or json.loads(os.environ.get("CHIEF_TIME_CHIEF_ARGV") or "null")
                                  or DEFAULT_CHIEF_ARGV)
            # The Goal pins what its Pipeline grants, so the binding exists first.
            atomic_json(staged / META, {"project": project, "title": title, "source": source, "created": now(), "artifacts": [],
                                        "pipeline": binding, **(metadata or {})})
            if initial_todo:
                s.create_todo(owner_todo_id, initial_todo["goal"], initial_todo["acceptance"], initial_todo["authority"],
                              auto=bool(initial_todo["authority"]),project=project)
                if (metadata or {}).get("superagentChief"):
                    atomic_json(staged / "engine.json", {"engine": "superagent"})
                    s.engage_superagent()
                for note in initial_todo.get("notes", []):
                    s.note(*note)
        if runtime_bindings:
            atomic_json(staged / TASK_FILE,runtime_bindings)
        staged.rename(root)
    except Exception:
        # This is a never-published staging directory, not an active task.
        import shutil
        if staged.is_dir():
            shutil.rmtree(staged)
        raise
    return root


def herdr_target(root, override=None):
    """Where the Herdr App shows this Thread's Chief: --herdr-* if given, else the recorded pair, else chief-<thread>
    for both, the convention of the other Chief Goals the App already shows."""
    m = meta(root)
    rec = m.get("herdr") or {}
    if override:
        space, tab = override
    elif rec:
        space, tab = rec["space"], rec["tab"]
    else:
        space = tab = "chief-" + Path(root).name
    if rec != {"space": space, "tab": tab}:
        atomic_json(Path(root) / META, {**m, "herdr": {"space": space, "tab": tab}})
    return space, tab


def ensure_chief(s, h, attempts=4, herdr=None, replace_ended=False):
    """Start or resume the native Chief and show it in Herdr (keep + labels) as soon as its terminal exists, so a
    Chief waiting on a native dialog can be opened there; report a real blocker instead of claiming success."""
    r = start_chief(s, h, attempts, replace_ended)
    if r.get("address") and r["state"] in ("started", "running", "waiting_for_native_readiness"):
        r["herdr"] = show_in_herdr(h, r["address"], *herdr_target(s.root, herdr))
    record_chief_start(s.root, r)
    if r.get("state") not in ("started", "running") or replace_ended:
        # The authorized start is unfinished. Keep the observation loop alive so a later
        # retry reads the same hc terminal instead of waiting for another handoff.
        try:
            start_driver(s, h)
        except (Conflict, HCError, OSError):
            pass
    return r


def mark_start(root):
    """Persist the authorized start before touching hc, so an interrupted start is still recoverable."""
    m = meta(root)
    previous = m.get("startIntent") or {}
    m["startIntent"] = {"state": "starting", "at": now(), "nextCheck": now(),
                        "attempts": previous.get("attempts", 0)}
    try:
        atomic_json(Path(root) / META, m)
    except OSError:
        pass


def clear_start(root):
    """An explicit stop supersedes an unfinished start; the Driver must not reopen it."""
    m = meta(root)
    if "chiefStart" not in m and "startIntent" not in m:
        return
    m.pop("chiefStart", None)
    m.pop("startIntent", None)
    try:
        atomic_json(Path(root) / META, m)
    except OSError:
        pass


def record_chief_start(root, r):
    """Keep the last real start blocker on the Thread, so reopening it still names the reason."""
    m = meta(root)
    if r.get("state") in ("started", "running"):
        if "chiefStart" not in m and "startIntent" not in m:
            return
        m.pop("chiefStart", None)
        m.pop("startIntent", None)
    else:
        last = {k: r[k] for k in ("state", "reason", "address", "prompt") if r.get(k)}
        m["chiefStart"] = last
        # The Driver retries an unfinished start on the first check, then at 120s
        # and 900s. These are read windows, not process kills.
        attempts = (m.get("startIntent") or {}).get("attempts", 0) + 1
        delay = (15, 120, 900)[min(attempts - 1, 2)]
        m["startIntent"] = {**last, "at": now(), "nextCheck": now() + delay, "attempts": attempts}
    try:
        atomic_json(Path(root) / META, m)
    except OSError:
        pass


def ready_state(h, binding, mode="auto"):
    """A live identity is not a ready native runtime; name the real screen instead of claiming started."""
    address = binding["address"]
    try:
        t = h.checked(binding)
    except (HCError, Conflict) as e:
        return {"state": "unavailable", "address": address, "reason": str(e)[:300]}
    status = (t.get("status") or {}).get("state")
    # HC can report idle while a native startup modal is still on the screen.
    # An idle status alone is not sufficient evidence of readiness.
    prompt = native_prompt(h, address)
    if prompt or status not in ("idle", "done"):
        return {"state": "waiting_for_native_readiness", "address": address, "prompt": prompt,
                "reason": "native Chief is " + (prompt or str(status or "unreported"))}
    return {"state": "started", "address": address, "mode": mode}


def start_chief(s, h, attempts, replace_ended=False):
    p = s.profile()
    # Only the user's own request puts a new Chief in the place of one whose terminal is over.
    replace = bool(replace_ended and p["binding"] and terminal_ended(h, p["binding"]))
    if replace and p["mode"] != "stopped":
        p = s.set_mode("stopped")
    if p["binding"] and p["mode"] != "stopped":
        r = ready_state(h, p["binding"], p["mode"])
        if r["state"] == "started":
            r["state"] = "running"
        return r
    for _ in range(attempts):
        try:
            # start reuses the bound or chief-labelled controller and launches from the profile only when none exists.
            from .runtime_catalog import bindings
            selected = "runtime:chief" if "chief" in bindings(s.root) else CHIEF_PROFILE
            r = start(s, h, None, selected, None, True, replace)
        except (Conflict, HCError) as e:
            return {"state": "blocked", "reason": str(e)[:300]}
        if r.get("state") == "started":
            return ready_state(h, s.profile()["binding"])
        time.sleep(1)
    return {"state": r.get("state", "blocked"), "address": r.get("address"), "prompt": native_prompt(h, r.get("address")),
            "reason": "native Chief not ready; inspect the hc terminal, then repeat the same handoff"}


RETRYING = re.compile(r"^\s*\S\s+(\S.*?) \S retrying in \S+ \S attempt \d+/\d+", re.M)


def native_retry(h, address):
    """Claude Code waits out a model that does not answer and reports no error; only its status line says so.

    Returns the health to show, or None when it is not waiting."""
    try:
        screen = h.call("read", address, "--json").get("text", "")
    except HCError:
        return None
    found = RETRYING.findall("\n".join(screen.splitlines()[-40:]))
    return None if not found else "chief runtime rate limited" if "rate limit" in found[-1].lower() else "chief runtime retrying"


def native_prompt(h, address):
    """Name the start dialog on the waiting Chief's screen, or None when it shows none we know."""
    try:
        screen = h.call("read", address, "--json").get("text", "") if address else ""
    except HCError:
        return None
    return next((code for text, code in DIALOGS if text in screen), None)


def show_in_herdr(h, address, space, tab):
    """Keep the Chief across hc loss and label it so the Herdr App can find and take it over; repeat-safe."""
    try:
        h.call("keep", address, "--json")
        h.call("label", address, "--json", "herdr.space=" + space, "herdr.tab=" + tab)
        return {"state": "labelled", "space": space, "tab": tab, "keep": True}
    except HCError as e:
        return {"state": "failed", "reason": str(e)[:300]}


def receipt(s, mid, event=None):
    """Queued -> delivered (wake started or claimed) -> processed (wake settled) -> replied (native Chief reply)."""
    ev = s.row("SELECT wake_id,settled FROM inbox WHERE id=?", (event or "group:" + mid,))
    if not ev:
        return {"id": mid, "state": "not_queued"}
    out = {"id": mid, "state": "queued", "wake": ev["wake_id"]}
    w = s.row("SELECT claimed,receipt FROM wakes WHERE id=?", (ev["wake_id"],)) if ev["wake_id"] else None
    # The Chief's own claim proves it read the wake; a transport receipt alone proves the input started.
    if w and (w["claimed"] or (decode(w["receipt"]) or {}).get("started") is True):
        out["state"] = "delivered"
    if ev["settled"]:
        out["state"] = "processed"
        if s.row("SELECT 1 FROM outbox WHERE id=?", ("wake:" + str(ev["wake_id"]),)):
            out["record"] = "outbox:wake:" + ev["wake_id"]
    reply = ev["wake_id"] and s.row("SELECT id FROM group_native WHERE kind='native_reply' AND relation=? ORDER BY created LIMIT 1",
                                    ("chief-wake:" + ev["wake_id"],))
    if reply:
        out.update(state="replied", reply="native:" + reply["id"])
    return out


def web_url(catalog):
    """The configured access entry: CHIEF_TIME_WEB_URL, else the address this catalog's serve recorded; never a guess."""
    if os.environ.get("CHIEF_TIME_WEB_URL"):
        return os.environ["CHIEF_TIME_WEB_URL"].rstrip("/")
    try:
        url = json.loads((Path(catalog) / WEB_ENTRY).read_text())["url"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return url.rstrip("/") if isinstance(url, str) and re.match(r"https?://", url) else None


def record_web_url(catalog, url):
    atomic_json(Path(catalog) / WEB_ENTRY, {"url": url, "pid": os.getpid(), "started": now()})


def web_access(catalog, name):
    """Report whether the stable link is reachable; the login capability is never part of it."""
    base = web_url(catalog)
    if not base:
        return {"link": None, "web": "not_configured",
                "note": "此 catalog 没有已配置的 Web 入口：设置 CHIEF_TIME_WEB_URL，或在用户 shell 运行 chief-time serve 后重试"}
    try:
        with urlopen(base + "/api/chief/v1/goals", timeout=2) as r:
            state = "open" if r.status == 200 else "unknown"
    except HTTPError as e:
        state = "login_required" if e.code == 401 else "unavailable"
    except (URLError, OSError):
        state = "unreachable"
    note = {"login_required": "首次打开 chief-time serve 打印的启动链接登录，之后用此链接",
            "unreachable": "Web 未运行：在用户 shell 运行 chief-time serve"}.get(state, "")
    return {"link": "%s/?thread=%s" % (base, name), "web": state, "note": note}


def summary(root, s, rid=None, mid=None, chief=None):
    m = meta(root)
    p = s.profile()
    out = {"thread": root.name, "profileId": p["id"], "project": m.get("project", ""), "title": m.get("title", ""),
           "source": m.get("source"), "chief": chief or {"state": p["health"], "mode": p["mode"],
                                                       "address": (p["binding"] or {}).get("address")},
           "chiefStart": m.get("chiefStart"), **web_access(root.parent, root.name)}
    if rid:
        out.update(request=rid, message=receipt(s, mid))
    return out


def handoff(catalog, h, body, chief_argv=None, herdr=None):
    catalog = Path(catalog)
    r = validate(body)
    key = "%s:%s" % (r["source"]["system"], r["source"]["conversation"])
    with catalog_lock(catalog):
        root = find(catalog, key)
        if r["thread"] and root and root.name != r["thread"]:
            raise Conflict("source already maps to Thread " + root.name)
        if not root:
            name = r["thread"] or "t-" + hashlib.sha256(key.encode()).hexdigest()[:10]
            if (catalog / name).exists():
                raise Conflict("Thread %s exists for another source" % name)
            root = create(catalog, name, r["project"], r["title"], key, chief_argv, r["pipeline"],
                          r["delegate"]["id"] if r["delegate"] else None)
            created = True
            if r["summary"]:
                atomic_json(root / META, {**meta(root), "summary": r["summary"]})
        else:
            existing = meta(root).get("pipeline") or {}
            if r["pipeline"] and r["pipeline"] != existing.get("id"):
                raise Conflict("existing Task keeps its original Pipeline; do not switch on handoff retry")
            created = False
    mid = message_id(root.name, r["requestId"])
    body_text = message(r)
    with closing(Store(root)) as s:
        group.human_only(s)
        old = s.row("SELECT body FROM group_inputs WHERE id=?", (mid,))
        if old and old["body"] != body_text:
            raise Conflict("requestId %s was already used with different content" % r["requestId"])
        d = r["delegate"]
        if d:
            if not s.row("SELECT 1 FROM todos WHERE id=?", (d["id"],)):
                s.create_todo(d["id"], d["goal"], d["acceptance"], d["allow"], auto=True, project=r["project"])
            elif [f(s.todo(d["id"])) for f in (lambda t: t["goal"], lambda t: t["acceptance"], lambda t: sorted(t["authority"]))] != [d["goal"], d["acceptance"], d["allow"]]:
                raise Conflict("Todo %s exists with different scope; change it with update" % d["id"])
        # Durable before the Chief exists: a start failure must not drop the takeover,
        # and the next start reads the same queued input.
        s.group_input(body_text, mid, require_binding=False)
        p = s.profile()
        if not (p["binding"] and p["mode"] != "stopped"):
            mark_start(root)
        chief = ensure_chief(s, h, herdr=herdr)
        cache = cite_artifacts(root, r["artifacts"], r["requestId"], todo_id=d["id"] if d else None, store=s)
        return {**summary(root, s, r["requestId"], mid, chief), "created": created, "artifactCache": cache}


def status(catalog, name, request_id=None):
    root = Path(catalog) / name
    if not valid_goal_name(name) or not (root / "chief.db").is_file():
        raise Conflict("unknown Thread")
    with closing(Store(root)) as s:
        return summary(root, s, request_id, message_id(name, request_id) if request_id else None)
