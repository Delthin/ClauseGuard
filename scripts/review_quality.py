"""Check known public cases: detection, unnecessary edits and declared repair correctness."""
import json, re, shutil, sys, tempfile
from pathlib import Path
from clauseguard.projects import sha, _relative, _read
from clauseguard.sandbox import SeatbeltSandbox, SandboxError
ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "experiments/collaboration/2026-12-01-three-cases"
REFERENCES = {"jsonpatch":"ce49fcaf08744767b0e904f3988fbe53", "dotenv":"04f921f7d6d742dc8cb3d4f029259a7c", "packaging":"d43ed7fef86b42b49a4b10437c3c0339"}
FAMILIES = {"root-add":("DOC-002",272,310), "typed-equality":("DOC-005",452,489), "move-contract":("DOC-004",366,410)}
ROOT_CHECKS = {"add at root of " + kind for kind in ("object","array","number","string")}
EQUALITY_CHECKS = {"boolean is not a JSON number", "recursive array type equality", "recursive object type equality"}
CONFLICT = "move cannot target a descendant through an array"
REGRESSIONS = {"integer and fractional numeric representations", "add at root of object", "append to array", "ignore unknown operation members", "valid array movement remains supported", "preserve supported decimal numeric equality", "preserve original array-parent move behavior", "decimal and builtin numbers compare both ways", "fractional and builtin numbers compare both ways"}

def family(finding):
    if finding.get("file") != "jsonpatch.py": return None
    for name, (requirement, start, end) in FAMILIES.items():
        if finding.get("requirement_id") == requirement and max(start, finding.get("line_start",0)) <= min(end, finding.get("line_end",0)): return name
    return None

def same_input(report, reference):
    return report.get("input_profile") == "source-review" and report.get("standard") == reference.get("standard") and report.get("repository",{}).get("baseline_sha256") == reference.get("repository",{}).get("baseline_sha256")

def evaluate(case, report, reference, checks, added_tests=None):
    comparable = same_input(report, reference)
    error = str(report.get("error") or report.get("agent",{}).get("error") or "")
    complete = report.get("agent",{}).get("mode") == "live" and report.get("agent",{}).get("completed") is True and report.get("outcome") in {"reviewed","verified","no_findings"}
    timed_out = any(word in error.lower() for word in ("timeout","timed out","超时","时限")) or ("秒" in error and "预算" in error)
    execution = "completed" if complete else "timeout" if timed_out else "failed"
    if not comparable:
        return {"case":case,"passed":False,"input_matches":False,"execution":execution,"classification":"not_comparable"}
    inspector = next((r for r in reversed(report.get("collaboration",{}).get("runs",[])) if r["role"] == "inspector"), {})
    detected = {family(f) for f in report.get("findings",[])} if case == "jsonpatch" else set()
    missed = sorted({"root-add","typed-equality"} - detected) if case == "jsonpatch" and inspector.get("status") == "completed" else []
    unclassified = [f["id"] for f in report.get("findings",[]) if case != "jsonpatch" or family(f) is None]
    new_tests = {c["file"] for c in report.get("changes",[]) if case == "jsonpatch" and c.get("before_sha256") is None and Path(c["file"]).name.startswith("test") and Path(c["file"]).suffix == ".py"}
    linked_tests = {p for f in report.get("findings",[]) if family(f) in {"root-add","typed-equality"} for p in f.get("remediation",{}).get("changed_files",[])}
    unproven_tests = sorted(new_tests) if not (added_tests or {}).get("useful") else sorted(new_tests - linked_tests)
    unnecessary = [c["file"] for c in report.get("changes",[]) if case != "jsonpatch" or c["file"] not in {"jsonpatch.py","README.md"} | new_tests]
    wrong, unrecorded = [], []
    behavior = {c["name"]:c["matches_contract"] for c in checks}
    changes = {c["file"]:c.get("after_sha256") for c in report.get("changes",[])}
    for f in report.get("findings",[]):
        disposition = f.get("remediation",{}).get("disposition")
        if not disposition: unrecorded.append(f["id"]); continue
        if not disposition.get("current") or any(name not in changes or changes[name] != digest for name,digest in disposition["files"].items()): wrong.append(f["id"] + ": stale file association")
        if disposition["status"] != "addressed" or not checks: continue
        required = ROOT_CHECKS if family(f) == "root-add" else EQUALITY_CHECKS if family(f) == "typed-equality" else {CONFLICT}
        wrong.extend(f["id"] + ": " + name for name in sorted(required) if not behavior.get(name,False))
    if report.get("changes") and checks:
        wrong.extend("regression: " + name for name in sorted(REGRESSIONS if case == "jsonpatch" else behavior) if not behavior.get(name,False))
    if case == "jsonpatch" and any(c["file"] == "README.md" for c in report.get("changes",[])):
        justified = any(family(f) == "move-contract" and "README.md" in f.get("remediation",{}).get("changed_files",[]) for f in report.get("findings",[]))
        if not justified: unnecessary.append("README.md")
    baseline_mismatch = [name for name, matched in behavior.items() if not matched] if case != "jsonpatch" and not report.get("changes") else []
    passed = bool(checks) and not baseline_mismatch and comparable and execution == "completed" and inspector.get("status") == "completed" and not (missed or unclassified or unnecessary or wrong or unrecorded or unproven_tests)
    return {"case":case, "passed":passed, "input_matches":comparable, "execution":execution,
        "inspection_complete":inspector.get("status") == "completed", "missed_families":missed,
        "unclassified_findings":unclassified, "unnecessary_changes":unnecessary, "incorrect_remediation":wrong,
        "unrecorded_dispositions":unrecorded, "unproven_new_tests":unproven_tests, "baseline_behavior_mismatch":baseline_mismatch, "behavior_checks":checks}

def check_behavior(case, directory, report):
    work = ROOT / ".work/review-quality"; work.mkdir(parents=True,exist_ok=True)
    expected = dict(report["repository"]["baseline_sha256"])
    for change in report["changes"]:
        if change["after_sha256"] is None: expected.pop(change["file"],None)
        else: expected[change["file"]] = change["after_sha256"]
    def copy_checked(relative, target):
        data = _read(_relative(directory/"workspace", relative))
        if sha(data) != expected.get(relative): raise ValueError("Saved candidate changed: " + relative)
        target.parent.mkdir(parents=True,exist_ok=True); target.write_bytes(data)
    with tempfile.TemporaryDirectory(dir=work,prefix=case+"-") as temporary:
        target = Path(temporary)
        if case == "jsonpatch":
            copy_checked("jsonpatch.py",target/"jsonpatch.py")
            shutil.copy2(DATA/"dependencies/jsonpointer.py",target/"jsonpointer.py")
        else:
            names = ["__init__.py","main.py","parser.py","variables.py"] if case == "dotenv" else ["version.py","_structures.py"]
            for name in names: copy_checked("src/"+case+"/"+name,target/case/name)
            if case == "packaging": shutil.copy2(DATA/"sources/packaging/src/packaging/__init__.py",target/case/"__init__.py")
        program = (DATA/"semantic_checks.py").read_text()
        extension = chr(10).join([
            "if case == 'jsonpatch':",
            "    def forbidden_move():",
            "        try:jsonpatch.apply_patch([{'a':1},{'b':2}],[{'op':'move','from':'/0','path':'/0/child'}]);return False",
            "        except jsonpatch.JsonPatchConflict:return True",
            "    check('move cannot target a descendant through an array',True,forbidden_move)",
            "    check('valid array movement remains supported',[2,1],lambda:jsonpatch.apply_patch([1,2],[{'op':'move','from':'/0','path':'/1'}]))",
            "    import decimal, fractions",
            "    check('decimal and builtin numbers compare both ways',[True,True],lambda:[equal(decimal.Decimal('1.0'),1),equal(1,decimal.Decimal('1.0'))])",
            "    check('fractional and builtin numbers compare both ways',[True,True],lambda:[equal(fractions.Fraction(1),1),equal(1,fractions.Fraction(1))])",
            "    check('preserve supported decimal numeric equality',True,lambda:equal(decimal.Decimal('1.0'),decimal.Decimal('1.00')))",
            "    check('preserve original array-parent move behavior',[{'bar':[{'foo':[]}]}],lambda:jsonpatch.apply_patch([{'foo':[]},{'bar':[]}],[{'op':'move','from':'/0','path':'/0/bar/0'}]))"])
        program = program.replace("print(json.dumps(results,ensure_ascii=False))",extension+chr(10)+"print(json.dumps(results,ensure_ascii=False))")
        (target/"checks.py").write_text(program)
        sandbox = SeatbeltSandbox(target); probe = sandbox.probe(); command = sandbox.execute(["checks.py",case])
        if command["returncode"] != 0: raise ValueError("Candidate checks failed: " + command["stderr"])
        checks = json.loads(command["stdout"])
        expected_count = {"jsonpatch":16,"dotenv":6,"packaging":10}[case]
        if (command["truncated"] or not isinstance(checks,list) or len(checks) != expected_count
                or any(not isinstance(c,dict) or not isinstance(c.get("name"),str) or type(c.get("matches_contract")) is not bool for c in checks)
                or len({c["name"] for c in checks}) != expected_count):
            raise ValueError("Evaluator output is incomplete")
        receipt = {"sandbox":probe,"command":command}
        tests = [c["file"] for c in report["changes"] if c.get("before_sha256") is None and Path(c["file"]).name.startswith("test") and Path(c["file"]).suffix == ".py"]
        if case == "jsonpatch" and tests:
            from clauseguard.inputs import load_bundle
            baseline = load_bundle(DATA/"runs/_inputs"/report["case_id"]/"bundle.json")
            outcomes = {}
            for version in ("baseline", "candidate"):
                with tempfile.TemporaryDirectory(dir=work,prefix="test-value-") as temporary_tests:
                    test_root = Path(temporary_tests)
                    if version == "candidate": copy_checked("jsonpatch.py",test_root/"jsonpatch.py")
                    else: (test_root/"jsonpatch.py").write_bytes(_read(_relative(baseline["root"],"jsonpatch.py")))
                    shutil.copy2(DATA/"dependencies/jsonpointer.py",test_root/"jsonpointer.py")
                    for name in tests: copy_checked(name,_relative(test_root,name))
                    executor=SeatbeltSandbox(test_root); isolation=executor.probe(); command=executor.execute(["-m","unittest","-v",*tests])
                    count=re.search(r"Ran (\d+) tests?",command["stderr"])
                    skipped=re.search(r"skipped=(\d+)",command["stderr"])
                    counts={"tests":int(count[1]) if count else 0,"skipped":int(skipped[1]) if skipped else 0,
                        "success":command["returncode"]==0 and not command["truncated"],
                        "valid":not command["timed_out"] and not command["truncated"] and "_FailedTest" not in command["stderr"]}
                    outcomes[version]={"counts":counts,"sandbox":isolation,"command":command}
            original=outcomes["baseline"]["counts"]; revised=outcomes["candidate"]["counts"]
            receipt["added_tests"]={"useful":original["valid"] and revised["valid"] and original["tests"]==revised["tests"] and original["tests"]>original["skipped"] and not original["success"] and revised["tests"]>revised["skipped"] and revised["success"],"files":tests,**outcomes}
        return checks, receipt

def main(paths):
    if len(paths) != 3: raise SystemExit("Usage: review_quality.py JSONPATCH_RUN DOTENV_RUN PACKAGING_RUN")
    results = []
    for case, path in zip(REFERENCES, paths):
        directory = Path(path).resolve(); report = json.loads((directory/"report.json").read_text())
        reference = json.loads((DATA/"runs"/REFERENCES[case]/"report.json").read_text())
        checks, receipt, error = [], None, None
        if same_input(report, reference) and report.get("agent",{}).get("mode") == "live" and report.get("agent",{}).get("completed") and report.get("outcome") in {"reviewed","verified","no_findings"}:
            try: checks, receipt = check_behavior(case,directory,report)
            except (ValueError,OSError,SandboxError) as exc: error = str(exc)
        result = evaluate(case,report,reference,checks,(receipt or {}).get("added_tests")); result.update(run_directory=str(directory),evaluator=receipt,check_error=error)
        if error: result["passed"] = False
        results.append(result)
    print(json.dumps({"passed":all(r["passed"] for r in results),"cases":results},ensure_ascii=False,indent=2))
    return 0 if all(r["passed"] for r in results) else 1

if __name__ == "__main__": raise SystemExit(main(sys.argv[1:]))
