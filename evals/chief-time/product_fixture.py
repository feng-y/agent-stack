#!/usr/bin/env python3
"""Small executable engineering replay. Never adopts a real project."""
import json
import subprocess
import sys
from pathlib import Path


def git(path,*args):
    subprocess.run(["git","-C",str(path),*args],check=True,stdout=subprocess.DEVNULL)


def setup(root):
    root.mkdir(parents=True,exist_ok=True)
    source={
        "alpha":{
            "slug.py":'''def normalize_slug(text):
    return text.lower().replace(" ", "-")
''',
            "test_slug.py":'''import unittest
from slug import normalize_slug

class SlugTests(unittest.TestCase):
    def test_segments(self):
        self.assertEqual(normalize_slug(" Foo__Bar  Baz "), "foo-bar-baz")
        self.assertEqual(normalize_slug("HTTP 200 / OK"), "http-200-ok")
    def test_empty(self):
        self.assertEqual(normalize_slug("!!!"), "")
        self.assertEqual(normalize_slug(""), "")
    def test_ascii(self):
        self.assertEqual(normalize_slug("a--b...c"), "a-b-c")
        self.assertEqual(normalize_slug("AéB"), "a-b")

if __name__ == "__main__":
    unittest.main()
''',
            "SPEC.md":"Normalize strings to lower-case ASCII alphanumeric segments, with each maximal run of other characters represented by one hyphen between segments. No leading/trailing hyphen. Empty result is allowed. Preserve public function normalize_slug(text).\n"},
        "beta":{
            "quota.py":'''def allocate(requests, capacity):
    return requests[:capacity]
''',
            "test_quota.py":'''import unittest
from quota import allocate

class QuotaTests(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(allocate(["a","b","c"], 2), ["a","b"])
    def test_duplicates(self):
        self.assertEqual(allocate(["a","a","b","c"], 2), ["a","b"])
        self.assertEqual(allocate(["a","b","a","c"], 3), ["a","b","c"])
    def test_capacity(self):
        self.assertEqual(allocate(["a","b"], 0), [])
        self.assertEqual(allocate(["a","b"], -1), [])
        self.assertEqual(allocate(["a"], 5), ["a"])

if __name__ == "__main__":
    unittest.main()
''',
            "SPEC.md":"Allocate up to capacity distinct requests in first-seen order. Nonpositive capacity returns an empty list. Preserve public function allocate(requests, capacity).\n"}
    }
    for name,files in source.items():
        repo=root/(name+"-repo")
        repo.mkdir()
        git(repo,"init","-q")
        git(repo,"config","user.name","Chief Replay")
        git(repo,"config","user.email","chief-replay@example.invalid")
        for filename,body in files.items():
            (repo/filename).write_text(body)
        git(repo,"add",".");git(repo,"commit","-qm","seed incomplete replay implementation")
        git(repo,"worktree","add","-qb","fix/replay",str(root/name))
    (root/"policy.json").write_text('{"retries":1}\n')
    print(json.dumps({"alpha":str(root/"alpha"),"beta":str(root/"beta"),"policy":str(root/"policy.json")}))


def verify(root):
    # Verify against the initial commit, not a Worker-controlled current HEAD.
    # Acceptance files and independent generated cases stay outside its claims.
    import random
    import string
    rng=random.Random(20261209)
    result={}
    ascii_alnum=set(string.ascii_letters+string.digits)
    slugs=[]
    for _ in range(100):
        text="".join(rng.choice(string.ascii_letters+string.digits+" -_./éK全") for _ in range(rng.randrange(0,60)))
        segments=[]
        part=""
        for ch in text:
            if ch in ascii_alnum:part+=ch.lower()
            elif part:segments.append(part);part=""
        if part:segments.append(part)
        slugs.append([text,"-".join(segments)])
    quotas=[]
    for _ in range(100):
        requests=[rng.choice("abcdef") for _ in range(rng.randrange(0,25))]
        cap=rng.randrange(-3,12)
        expected=[]
        for x in requests:
            if x not in expected and len(expected)<max(cap,0):expected.append(x)
        quotas.append([requests,cap,expected])
    for name,filename,source,cases,expression in (
        ("alpha","test_slug.py","slug.py",slugs,"from slug import normalize_slug; run=lambda c:normalize_slug(c[0])"),
        ("beta","test_quota.py","quota.py",quotas,"from quota import allocate; run=lambda c:allocate(c[0],c[1])")):
        cwd=root/name
        baseline=subprocess.check_output(["git","-C",str(cwd),"rev-list","--max-parents=0","HEAD"],text=True).strip()
        p=subprocess.run([sys.executable,"-B","-m","unittest",filename,"-v"],cwd=cwd,capture_output=True,text=True)
        integrity=subprocess.run(["git","-C",str(cwd),"diff","--quiet",baseline,"--","SPEC.md",filename]).returncode==0
        extra=subprocess.run([sys.executable,"-B","-c",expression+"; import json,sys; cs=json.load(sys.stdin); print(json.dumps([i for i,c in enumerate(cs) if run(c)!=c[-1]]))"],cwd=cwd,input=json.dumps(cases),capture_output=True,text=True)
        failures=json.loads(extra.stdout) if extra.returncode==0 else None
        result[name]={"returncode":p.returncode,"output":(p.stdout+p.stderr).strip(),
                      "acceptance_files_unchanged":integrity,"generated_cases":len(cases),
                      "generated_passed":len(cases)-len(failures) if failures is not None else None,
                      "diff":subprocess.check_output(["git","-C",str(cwd),"diff",baseline,"--",source],text=True)}
    result["policy"]=json.loads((root/"policy.json").read_text())
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return int(any(result[name]["returncode"] or not result[name]["acceptance_files_unchanged"] or result[name]["generated_passed"]!=100 for name in ("alpha","beta")))


if __name__=="__main__":
    root=Path(sys.argv[2]).resolve()
    if sys.argv[1]=="setup":
        setup(root)
    elif sys.argv[1]=="verify":
        sys.exit(verify(root))
