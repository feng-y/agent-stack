"""Tasks a Bot hands down, what comes back to it, and the workspace's own Bots, which a person can talk to as well.

A Bot only proposes. The person's click on its card is what the Bots process writes down; this Core takes it from there,
makes the Task the way the page would, starts it, and tells the Bot once when it has ended. The Core calls the Bots
process and never the other way round, so that process holds nothing that can reach a Task.
"""
import json
from pathlib import Path
import threading

from . import apps, channels, pipeline

STATE = ".bot-tasks.json"  # Tasks whose end was told. Losing it only tells again, which the Bots process takes once.


def source(bot, request):
    return "bot:%s:%s" % (bot, request)


class BotTasks:
    def __init__(self, catalog, apps_host):
        self.catalog, self.apps = Path(catalog), apps_host
        self.stop_event, self.thread = threading.Event(), None
        self.given = None  # what the running Bots process was last given

    def _own(self, method, path, body=None):
        answer = self.apps.own(method, path, body)
        if not answer or answer[0] != 200:
            raise apps.Unavailable("the Bots process refused %s: %r" % (path, answer))
        return answer[1]

    def _make(self, wanted):
        """The Task of one agreed card. The request is the Task's name, so asking twice is one Task."""
        from . import web_api
        name = "task-" + wanted["request"]
        if not channels.find(self.catalog, wanted["channel"]):
            return self._own("POST", "bot-tasks/made", {"request": wanted["request"], "error": "这个项目没有在这台机器上登记"})
        scope = wanted.get("scope", "develop")
        try:
            web_api.register_workbench_task(self.catalog, {
                "requestId": wanted["request"], "title": wanted["title"], "project": wanted["channel"], "channel": wanted["channel"],
                "goal": wanted["goal"], "acceptance": wanted["acceptance"], "scope": scope,
                "pipeline": pipeline.default_for(self.catalog)}, source=source(wanted["bot"], wanted["request"]),
                material=wanted.get("material", ""))
        except (web_api.ApiError, web_api.Conflict, KeyError) as e:
            return self._own("POST", "bot-tasks/made", {"request": wanted["request"], "error": str(e) or "Hoopoe 没有接受这个 Task"})
        if scope == "observe":
            return self._own("POST", "bot-tasks/made", {"request": wanted["request"], "thread": name})
        problem = ""
        try:
            # Started before the Bot is told: a Core that dies in between starts it again, which changes nothing.
            began = web_api.start_chief(self.catalog, name)
            # A start that was refused comes back as an answer, not as an error.
            if began.get("state") not in ("started", "running", "waiting_for_native_readiness"):
                problem = began.get("reason") or began.get("state") or "主控没有启动"
        except (web_api.ApiError, web_api.Conflict, OSError) as e:
            problem = str(e)
        self._own("POST", "bot-tasks/made", {"request": wanted["request"], "thread": name})
        if problem:
            self._own("POST", "bot-tasks/report", {"thread": name, "state": "not_started", "text": "Task 已登记，但没有启动：" + problem})

    def _told(self):
        try:
            return set(json.loads((self.catalog / STATE).read_text()))
        except (OSError, ValueError, TypeError):
            return set()

    @staticmethod
    def _closed(root, summary):
        """Every Todo is completed or cancelled and nothing is asked, whatever its Chief is doing."""
        from contextlib import closing
        from . import web_api
        if (summary.get("counts") or {}).get("asks"):
            return False
        with closing(web_api.open_store(root)) as s:
            statuses = [r["status"] for r in s.rows("SELECT status FROM todos")]
        return bool(statuses) and all(x in web_api.TERMINAL for x in statuses)

    def _report(self):
        """Only Tasks a Bot made, and only their end. What waits for the person is already in Hoopoe's own inbox."""
        from . import handoff, web_api
        from .deployment import atomic_json
        from .views import goal_roots
        told = self._told()
        for root in goal_roots(self.catalog):
            if root.name in told or not str(handoff.meta(root).get("source") or "").startswith("bot:"):
                continue
            summary = web_api.thread_summary(root)
            # A Chief stays on after its work is accepted or cancelled until the person stops it.
            done = summary.get("workStatus") == "completed"
            if not (summary["ended"] or done or self._closed(root, summary)):
                continue
            # What the Chief last wrote was written before the person accepted, so the outcome is said first, by this Core.
            last = summary["chiefConclusion"] or summary["conclusion"]
            text = ("Task 已完成，验收已通过。" if done else "Task 已结束，没有完成（被取消或停掉了）。") + ("\n主控在这之前写下的结论：" + last if last else "")
            self._own("POST", "bot-tasks/report", {"thread": root.name, "state": "ended", "text": text, "wake": True})
            told.add(root.name)
            atomic_json(self.catalog / STATE, sorted(told))

    def _give(self):
        """The published version of each workspace Bot, whenever one changed or the Bots process is another one."""
        from . import workspace_bots
        now = [(row["slug"], next((v for v in reversed(row["versions"]) if v["state"] == "published"), None)) for row in workspace_bots.rows(self.catalog)]
        bots, process = [(slug, v) for slug, v in now if v], self.apps.child and self.apps.child.pid
        if self.given == (process, bots):
            return
        for slug, v in bots:
            self._own("POST", "bot-tasks/bot", {"id": slug, "name": v["name"], "files": {"SOUL.md": v["job"], **v.get("files", {})}})
        self._own("POST", "bot-tasks/bots", {"ids": [slug for slug, _ in bots]})
        self.given = (process, bots)

    def tick(self):
        for wanted in self._own("GET", "bot-tasks"):
            self._make(wanted)
        self._report()
        self._give()

    def start(self):
        if self.thread is not None:
            return
        def run():
            while not self.stop_event.is_set():
                try:
                    self.tick()
                except apps.Unavailable:
                    pass  # no Bots process yet, or it is restarting; the requests stay written down there
                except Exception as e:  # one bad Task must not end the loop for the others
                    print("hoopoe-core: bot tasks: %s" % e, flush=True)
                self.stop_event.wait(5)
        self.thread = threading.Thread(target=run, name="hoopoe-bot-tasks", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=2)
