"""Validate the report for one enforcing invocation at the caller's boundary."""
import importlib.util
import json
import re
import sys
from pathlib import Path

BINDINGS = {"run_id", "request", "manifest_sha256", "profile_sha256", "registry_sha256",
            "policy_sha256", "launch", "report_only", "policy", "runtime"}
KEYS = BINDINGS | {"pinned_artifacts"}
PRELUDE = "Corelib.Init.Prelude"
spec = importlib.util.spec_from_file_location("rocq_skills_audit", Path(__file__).with_name("audit.py"))
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


def unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate report key")
    return result


def load(text):
    if not text.endswith("\n") or len(text.splitlines()) != 1:
        raise ValueError("expected one complete JSON record")
    return json.loads(text, object_pairs_hook=unique_keys)


def valid_unit_evidence(mode, subject, root, unit, artifacts, policy):
    records = unit["records"]
    if not isinstance(records, list):
        return False
    if mode == "inventory":
        owned = unit["owned"]
        if not isinstance(owned, dict) or type(unit["declaration_count"]) is not int:
            return False
        if (unit["declaration_count"] != len(owned)
                or not set(owned.values()) <= {"CONSTANT", "INDUCTIVE_BLOCK"}
                or not all(audit.name(ident, True) and ident.startswith(root + ".") for ident in owned)):
            return False
        names = set(owned)
    else:
        views = unit["views"]
        if not isinstance(views, list) or not all(
                isinstance(view, list) and len(view) == 2 and view[0] in {"canonical", "visible"}
                and audit.name(view[1], True) for view in views):
            return False
        if ({tag for tag, _ in views} != {"canonical", "visible"}
                or ["visible", subject] not in views):
            return False
        names = {name for tag, name in views if tag == "canonical"}
    observed = set()
    for record in records:
        library = record["library"]
        key = (record["kind"], record["name"])
        if key in observed:
            return False
        observed.add(key)
        if (record["name"] not in names or library not in unit["libraries"]
                or record["artifact"] != artifacts[library]
                or record["kind"] not in {"AX_OR_ADM", "INDICES", "PRIMITIVE"}):
            return False
        if record["kind"] == "AX_OR_ADM":
            representation = record["type_representation"]
            if (not isinstance(representation, str) or not representation
                    or audit.sha(representation.encode()) != record["type_sha256"]):
                return False
            verdict, entries = audit.decide(record, policy)
            if verdict != "ALLOWED" or record["policy"] != verdict or record["policy_entries"] != entries:
                return False
    return True


def complete_evidence(report, expected, components):
    request = expected["request"]
    policy = report["policy"]
    flags = policy["flags"]
    if (policy["name"] != request["policy"] or flags.keys() != audit.FLAGS.keys()
            or not all(type(value) is bool for value in flags.values())):
        return False

    artifacts = report["artifacts"]
    sources = report["sources"]
    runtime = report["runtime"]
    required_runtime = {"bin/rocq", "bin/rocqchk", "lib/rocq-runtime/rocqworker",
                        "lib/rocq-skills/audit_93.cmxs"}
    if not required_runtime <= runtime.keys():
        return False
    commands = report["commands"]
    if (not isinstance(commands, list) or not all(type(item["id"]) is int for item in commands)
            or [item["id"] for item in commands] != list(range(1, len(commands) + 1))):
        return False
    commands = {item["id"]: item for item in commands}
    snapshots = components["environment"]["units"]["environment"]["snapshots"]
    units = {f"{mode}:{subject}": (mode, subject, unit, subject if mode == "inventory"
                                   else request["targets"][subject])
             for mode in ("inventory", "target")
             for subject, unit in components[mode]["units"].items()}
    if snapshots.keys() != units.keys() | {"environment:"}:
        return False

    project = {entry["library"]: entry for entry in request["build"]}
    required_artifacts = set()
    for key, snapshot in snapshots.items():
        command = snapshot["command"]
        query = commands[command]
        check = commands[command - 1]
        observed = snapshot["flags"]
        loaded = snapshot["artifacts"]
        if (type(command) is not int or query["stage"] != "query"
                or type(query["exit"]) is not int or query["exit"] != 0
                or check["stage"] != "recursive-check" or type(check["exit"]) is not int or check["exit"] != 0
                or check["checked"] != loaded or PRELUDE not in loaded
                or observed != flags or not all(type(value) is bool for value in observed.values())):
            return False
        required_artifacts.update(loaded)
        if key in units:
            mode, subject, unit, root = units[key]
            lineage = set(unit["lineage"])
            if (unit["command"] != command or unit["libraries"] != loaded
                    or root not in loaded or not set(loaded) <= lineage
                    or not valid_unit_evidence(mode, subject, root, unit, artifacts, policy)):
                return False
            required_artifacts.update(lineage)

    for library in required_artifacts:
        artifact = artifacts[library]
        parent, basename = library.rsplit(".", 1)
        path = f"/audit/objects/{parent}/{basename}"
        if (artifact["loaded_path"] != path + ".vo"
                or not re.fullmatch("[0-9a-f]{64}", artifact["sha256"])):
            return False
        if library in project:
            source = sources[library]
            original = str(Path(request["root"]) / project[library]["source"])
            if (artifact["origin"] != "fresh" or source["path"] != original
                    or source["sha256"] != project[library]["sha256"]
                    or source["staged_path"] != path + ".v"):
                return False
        elif (artifact["origin"] != "pinned"
              or artifact["sha256"] != expected["pinned_artifacts"].get(library)):
            return False
    return True


def accepted(report, expected, process_exit):
    if (expected.keys() != KEYS or expected["report_only"] is not False
            or any(report.get(key) != expected[key] for key in BINDINGS)
            or report.get("report_only") is not False or process_exit != 0
            or type(report.get("exit")) is not int or report["exit"] != 0
            or report.get("schema") != "rocq-skills-assurance-v1"
            or report.get("verdict") != "PASS" or report.get("complete") is not True
            or report.get("diagnostics") != []):
        return False
    components = report["components"]
    if components.keys() != {"environment", "inventory", "target"}:
        return False
    request = expected["request"]
    mode = request["mode"]
    if mode not in {"both", "inventory", "target"}:
        return False
    for name, component in components.items():
        required = name == "environment" or mode in {name, "both"}
        if component["required"] is not required or component["diagnostics"] != []:
            return False
        units = component["units"]
        if not required:
            if (units or component["complete"] is not True or component["verdict"] != "EMPTY"
                    or type(component["N"]) is not int or component["N"] != 0
                    or component["verdict_coverage"] is not None
                    or component["examination_coverage"] is not None):
                return False
            continue
        count = len(units)
        if (not count or component["complete"] is not True or component["verdict"] != "PASS"
                or any(type(component[key]) is not int or component[key] != count
                       for key in ("N", "verdict_coverage", "examination_coverage"))
                or not all(unit["verdict"] == "PASS" and unit["complete"] is True
                           and unit["diagnostics"] == [] and unit["witnesses"] == [] for unit in units.values())):
            return False
        if name == "inventory":
            scope = Path(request["scope"])
            root = Path(request["root"])
            files = {item["library"] for item in request["build"]
                     if (root / item["source"]).is_relative_to(scope)}
            if units.keys() != files:
                return False
        if name == "target" and units.keys() != request["targets"].keys():
            return False
    return complete_evidence(report, expected, components)


if __name__ == "__main__":
    try:
        report_path, context_path, status = sys.argv[1:]
        result = accepted(load(Path(report_path).read_text()),
                          json.loads(Path(context_path).read_text(), object_pairs_hook=unique_keys),
                          int(status))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        result = False
    sys.exit(0 if result else 2)
