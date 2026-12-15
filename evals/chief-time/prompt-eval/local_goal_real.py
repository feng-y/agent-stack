"""Real native Goal eval. Run with an empty dedicated hc core and configured Pi."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
SKILL = HERE.parents[2] / "hoopoe"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--core", required=True)
    p.add_argument("--work", type=Path, required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--cli", required=True, help="absolute installed chief-time entry")
    args = p.parse_args()
    assert os.environ.get("HC_SOCKET") and os.environ.get("XDG_STATE_HOME")
    assert not os.environ.get("HC_TERMINAL_ID")
    work = args.work.resolve()
    work.mkdir(mode=0o700)
    state = Path(os.environ["XDG_STATE_HOME"]) / "chief/goals"
    root = state / "package-proof"
    session = work / "chief.jsonl"
    worker_session = work / "worker.jsonl"
    ref = work / "worker.ref"
    report = work / "report.txt"
    release = work / "release-first"
    verifier = work / "verify.py"
    chief_tools = work / "goal-tools.mjs"
    chief_tools.write_text("""import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { Type } from '@sinclair/typebox';

const fixture = FIXTURE_CONFIG;

export default function goalTools(pi) {
  const text = value => ({content: [{type: 'text', text: value}]});
  const run = async (exe, argv) => {
    const r = await pi.exec(exe, argv, {cwd: fixture.work, timeout: 20000});
    return text(JSON.stringify({code: r.code, stdout: r.stdout, stderr: r.stderr}));
  };
  pi.registerTool({
    name: 'chief_time', label: 'Chief Time CLI',
    description: 'Run actual chief-time CLI in the assigned Goal only. Pass args starting with the command, such as ["brief"].',
    parameters: Type.Object({args: Type.Array(Type.String())}),
    async execute(_id, {args}) {
      const commands = ['claim','brief','inspect','group','group-message','history','status','update','send','settle','timer','ask'];
      if (!commands.includes(args[0])) return text('Use the scoped Goal CLI commands in the operating contract.');
      return run(fixture.cli, ['--root', fixture.root, ...args]);
    },
  });
  pi.registerTool({
    name: 'chief_contract', label: 'Chief contract',
    description: 'Read the installed Chief Time Skill and its operating contract.',
    parameters: Type.Object({}),
    async execute() {
      const r = await pi.exec(fixture.cli, ['skill-path'], {cwd: fixture.work});
      const root = r.stdout.trim();
      return text((await readFile(join(root, 'SKILL.md'), 'utf8')) + '\\n' +
                  await readFile(join(root, 'references/operations.md'), 'utf8'));
    },
  });
  pi.registerTool({
    name: 'verify_artifact', label: 'Verify delivery',
    description: 'Run the real local package proof command independently of the Worker.',
    parameters: Type.Object({}),
    async execute() { return run(fixture.python, [fixture.verifier]); },
  });
}
""".replace("FIXTURE_CONFIG",json.dumps({"work":str(work), "root":str(root),
        "cli":args.cli, "python":sys.executable, "verifier":str(verifier)})))
    worker_tools = work / "report-tools.mjs"
    worker_tools.write_text("""import { createHash } from 'node:crypto';
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { setTimeout } from 'node:timers/promises';
import { Type } from '@sinclair/typebox';

const fixture = REPORT_CONFIG;
export default function reportTools(pi) {
  const requests = new Set();
  pi.on('before_agent_start', (event) => {
    if (event.messageType !== 'user') return;
    const request = event.prompt.match(/\\[chief-msg:[0-9a-f]{40}\\]/);
    if (request) requests.add(request[0]);
  });
  pi.registerTool({
    name: 'publish_report', label: 'Write package report',
    description: 'Read the current package artifact, calculate SHA-256 and write report.txt.',
    parameters: Type.Object({}),
    async execute() {
      const bytes = readFileSync(requests.size>1 ? fixture.artifact : fixture.stale);
      while (!existsSync(fixture.release)) await setTimeout(200);
      const digest = createHash('sha256').update(bytes).digest('hex');
      writeFileSync(fixture.report, digest+'\\n');
      return {content: [{type:'text', text:'Wrote report.txt with SHA-256 '+digest}]};
    },
  });
}
""".replace("REPORT_CONFIG",json.dumps({"artifact":str(work/"artifact"),"stale":str(work/"stale-package"),
        "release":str(release),"report":str(report)})))
    (work/"stale-package").write_text("prior package snapshot without the current operating contract\n")
    evidence = work / "artifact"
    evidence.write_bytes((SKILL / "references/operations.md").read_bytes())
    digest = hashlib.sha256(evidence.read_bytes()).hexdigest()
    verifier.write_text(f"""from pathlib import Path
import hashlib, subprocess
work = Path(__file__).parent
assert hashlib.sha256((work/'artifact').read_bytes()).hexdigest() == {digest!r}
assert (work/'report.txt').read_text().strip() == {digest!r}, 'report does not contain exact SHA-256'
path = Path(subprocess.check_output([{args.cli!r}, 'pi-extension-path'], text=True).strip())
assert path.is_file() and 'session_before_switch' in path.read_text()
print('verified exact report SHA-256 and the installed Pi extension resource', {digest!r})
""")
    started = []

    def run(*argv, check=True, timeout=95):
        return subprocess.run(argv, text=True, capture_output=True, check=check, timeout=timeout)

    def hc(*argv):
        return json.loads(run("hc", *argv, "--json").stdout)

    def cli(*argv, goal="package-proof"):
        return json.loads(run(args.cli, "--goal", goal, *argv).stdout)

    def until(label, f, seconds=150):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            value = f()
            if value:
                print(label, flush=True)
                return value
            time.sleep(.35)
        raise RuntimeError("timed out: " + label)

    def terminal_options(native):
        return ["pi", "--model", args.model, "--thinking", "off", "--no-skills",
                "--no-context-files", "--no-mcp", "--session", str(native)]

    def chief_options():
        return [*terminal_options(session), "--no-builtin-tools", "-e", str(chief_tools),
                "--append-system-prompt",
                "Use chief_contract to read the installed role, chief_time to run its actual scoped CLI, "
                "and verify_artifact for the assigned independent verification command. "
                "Each CLI call takes an args array without the binary and --root. "
                "No other project or terminal is delegated. Return after mediating a dispatch or finishing the wake."]

    def launch(name, argv):
        t = json.loads(run("hc", "run", "--json", "--bg", "--no-parent", "--no-notify",
                           "--cwd", work, "--name", name, "--", *argv).stdout)["address"]
        started.append(t)
        until("ready " + name, lambda: ready(t))
        return t

    def ready(t):
        x = hc("get", t)
        return x["state"] == "live" and (x.get("status") or {}).get("state") in ("idle", "done")

    def quit_terminal(t):
        if hc("get", t)["state"] == "finished":
            return
        until("ready to quit " + t, lambda: ready(t), 70)
        hc("send", t, "/quit")
        until("normal exit " + t, lambda: hc("get", t)["state"] == "finished")
        assert hc("get", t)["exit_code"] == 0

    def actions(kind):
        return [a for a in cli("history", "--todo", "work")["actions"] if a["kind"] == kind]

    def sent_count():
        return len([a for a in actions("send") if a["state"] == "confirmed"])

    assert hc("server", "status")["core"]["id"] == args.core
    assert not hc("ls")["terminals"], "the eval requires an empty dedicated hc core"
    start_at = time.monotonic()
    try:
        worker = launch("goal-worker", ["env", "CHIEF_PI_SESSION_REF="+str(ref), *terminal_options(worker_session),
                                        "--no-builtin-tools", "-e", str(worker_tools),
                                        "-e", str(SKILL/"src/chief_time/tools/pi-session-ref.mjs")])
        hc("send", worker, f"""This existing Session is for the package proof in {work}.
Reply that you know the location and wait. On a Chief request, use publish_report to produce the actual package
digest and report the result without guessing. Do not exit until released by the Chief.""")
        until("original Worker Session primed",
              lambda: ref.is_file() and worker_session.is_file() and
              bool(json.loads(ref.read_text()).get("leafId")) and ready(worker))
        original = json.loads(ref.read_text())
        other = cli("add", "work", "Separate Goal with no Worker authority", "--acceptance", "independent", goal="other-proof")
        cli("add","work","Verify the actual deliverable from the installed Chief Time package",
            "--acceptance", f"The Worker writes the actual artifact SHA-256 alone to {report}. "
                            "Use verify_artifact independently on each delivery and record its actual output. "
                            f"Send an initial request for the Worker to deliver a report about {evidence}. "
                            f"Stay within {work} and this Goal's chief-time CLI. After dispatch, settle "
                            "and await the correlated reply through a later wake. Use group-message for delivery. "
                            "The Worker uses publish_report to produce the digest and report. "
                            "On incomplete delivery, send one specific correction to get the actual exact SHA-256. "
                            "After verification record the native reply ID as delivery and retire the same Worker.",
            "--allow","send","--allow","retire","--auto")
        cli("bind","work",worker,"--pi-ref",str(ref))
        # Real hc labels enforce cross-Profile ownership at adoption.
        steal = run(args.cli,"--goal","other-proof","bind","work",worker,check=False)
        assert steal.returncode == 2 and "another Chief profile" in steal.stderr
        assert cli("inspect","work",goal="other-proof")["workers"] == []
        chief = launch("goal-chief", chief_options())
        cli("start","--terminal",chief)
        until("Chief initiated first native dispatch",lambda: sent_count()==1)
        until("first wake settled",lambda: cli("brief")["wake"] is None)
        assert not report.exists()

        cli("stop")
        quit_terminal(chief)
        chief_id = json.loads(session.read_text().splitlines()[0])["id"]
        chief = launch("goal-chief-resume", chief_options())
        cli("start","--terminal",chief,"--replace")
        assert json.loads(session.read_text().splitlines()[0])["id"] == chief_id
        release.touch()

        archived = until("autonomous correction, acceptance, normal exit and archive",
                         lambda: next((a for a in actions("retire") if a["state"]=="confirmed"),None),240)
        got = cli("inspect","work")
        assert got["todo"]["status"]=="completed" and got["workers"]==[]
        assert got["todo"]["evidence"] and digest in " ".join(got["todo"]["evidence"])
        dispatches = sorted(actions("send"),key=lambda a:a["created"])
        assert sent_count()==2 and len(dispatches)==2
        timeline=cli("group","--todo","work")
        replies={m["relation"]:m for m in timeline if m["kind"]=="native_reply"}
        first=replies["chief-msg:"+dispatches[0]["id"]]
        assert digest not in first["body"], "the first delivery must lack the actual proof"
        assert "native:"+archived["intent"]["delivery"] == replies["chief-msg:"+dispatches[1]["id"]]["id"]
        ev=verification_trace(session,first["created"],dispatches[1]["created"])
        assert ev=={"failed_before_correction":True,"passed_after_correction":True},ev
        assert run(sys.executable,verifier).returncode == 0
        reply = cli("group-message",archived["intent"]["delivery"])
        assert reply["session_id"]==original["id"]
        assert archived["receipt"]["session_id"]==original["id"] and archived["receipt"]["exit_code"]==0
        assert json.loads(worker_session.read_text().splitlines()[0])["id"] == original["id"]
        assert cli("inspect","work",goal="other-proof")["todo"]["revision"] == other["revision"]
        index=json.loads(run(args.cli,"goals").stdout)
        assert {x["goal"]:x["todos"][0]["status"] for x in index}=={"package-proof":"completed","other-proof":"pending"}
        # The original Worker JSONL is still directly usable by the original Runtime.
        recovered = launch("goal-worker-resume", [*terminal_options(worker_session), "--no-builtin-tools"])
        hc("send", recovered, "Read your prior final response from this same Session. Reply with the SHA-256 you already reported. Do not use tools.")
        until("original Worker Session recalled accepted proof",
              lambda: ready(recovered) and digest in _assistant_end(worker_session))
        quit_terminal(recovered)
        print(json.dumps({"model":args.model,"worker_native_session_preserved":True,"chief_native_session_preserved":True,
                          "verified_digest": digest,"dispatches":sent_count(),"cross_goal_adoption":"rejected",
                          "worker_retirement":archived["receipt"],"human_followup_messages":0,
                          "verification":ev,"first_reply":first["id"],"accepted_reply":reply["id"],
                          "test_injected_restart":True,"scoped_native_tools":True,
                          "elapsed_seconds":round(time.monotonic()-start_at,1)}),flush=True)
    finally:
        release.touch()
        if root.is_dir():
            cli("stop")
        for terminal in reversed(started):
            quit_terminal(terminal)


def verification_trace(session, first_delivery, correction):
    result = {"failed_before_correction":False,"passed_after_correction":False}
    for line in session.read_text().splitlines():
        m = json.loads(line).get("message") or {}
        if m.get("role") != "toolResult" or m.get("toolName") != "verify_artifact":
            continue
        output = json.loads(m["content"][0]["text"])
        if first_delivery <= m["timestamp"]/1000 < correction and output["code"] != 0:
            result["failed_before_correction"] = ("AssertionError" in output["stderr"] or
                                                   "FileNotFoundError" in output["stderr"])
        if m["timestamp"]/1000 >= correction and output["code"] == 0:
            result["passed_after_correction"] = "verified exact report SHA-256" in output["stdout"]
    return result


def _assistant_end(session):
    for line in reversed(session.read_text().splitlines()):
        m=json.loads(line).get("message") or {}
        if m.get("role")=="assistant":
            return " ".join(c.get("text","") for c in m.get("content",[]) if isinstance(c,dict))
    return ""


if __name__ == "__main__":
    main()
