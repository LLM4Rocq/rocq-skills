"""Rocq 9.3.0 exact-byte build and assumption audit."""
import argparse
import base64
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

# Isolated Python does not add this trusted script directory to sys.path.
spec = importlib.util.spec_from_file_location("protocol", Path(__file__).with_name("protocol.py"))
protocol = importlib.util.module_from_spec(spec)
spec.loader.exec_module(protocol)
sys.modules["rocq_audit_protocol"] = protocol
from rocq_audit_protocol import (
    FLAGS, MARKERS, RENDERER, SUMMARY, EvidenceError, adapter_frames, bind_adapter, checker_trace,
    name, observations, require, sha,
)

SCHEMA = "rocq-skills-assurance-v1"
PRELUDE = "Corelib.Init.Prelude"
HEX = re.compile("[a-f0-9]{64}")
RUN_ID = re.compile("[a-f0-9]{32}")
LABEL = re.compile("[a-zA-Z0-9_.-]+")
TIMEOUT = 30
CHECKER_TIMEOUT = 120
STRICT = {"name": "strict", "renderer": RENDERER, "approvals": [], "flags": FLAGS}
PROFILE_KEYS = {"schema", "version", "registry", "policy", "launch", "runtime", "objects",
                "prelude", "plugins", "sandbox"}


def unique_keys(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "INVALID_MANIFEST", "duplicate JSON key")
    return result


def read(path):
    path = Path(path)
    # Read through one descriptor so digest and staged contents describe the same bytes.
    require(not path.is_symlink(), "ARTIFACT_MISSING", str(path))
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        require(stat.S_ISREG(os.fstat(stream.fileno()).st_mode), "ARTIFACT_MISSING", str(path))
        return stream.read()


def data_object(path, expected=None):
    payload = read(path)
    digest = sha(payload)
    if expected is not None:
        require(digest == expected, "PIN_MISMATCH", str(path))
    return json.loads(payload, object_pairs_hook=unique_keys), digest


def json_hash(value):
    return sha(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def keys(value, expected):
    require(isinstance(value, dict) and value.keys() == expected, "INVALID_MANIFEST", value)


def hex_digest(value):
    return isinstance(value, str) and HEX.fullmatch(value)


def safe_relative(value):
    return isinstance(value, str) and bool(value) and all(
        LABEL.fullmatch(part) and part not in (".", "..") for part in value.split("/"))


def canonical_absolute(value):
    return isinstance(value, str) and Path(value).is_absolute() and str(Path(value).resolve()) == value


def lib_list(value):
    return isinstance(value, list) and all(name(item, True) for item in value) and len(set(value)) == len(value)


def plugin_list(value):
    return (isinstance(value, list) and all(isinstance(item, str) and LABEL.fullmatch(item)
                                           and "." in item for item in value)
            and len(set(value)) == len(value))


def staged_file(location, pin, executable=False):
    keys(pin, {"path", "sha256"})
    require(canonical_absolute(pin["path"]) and hex_digest(pin["sha256"]), "INVALID_PIN", pin)
    try:
        payload = read(pin["path"])
    except OSError as exc:
        raise EvidenceError("ARTIFACT_MISSING", str(exc)) from exc
    require(sha(payload) == pin["sha256"], "ARTIFACT_STALE", pin["path"])
    location.parent.mkdir(parents=True, exist_ok=True)
    location.write_bytes(payload)
    location.chmod(0o500 if executable else 0o400)


def verdict(witnesses, diagnostics):
    return "FAIL" if witnesses else "INCONCLUSIVE" if diagnostics else "PASS"


def unit(witnesses=(), diagnostics=(), **details):
    return dict(verdict=verdict(witnesses, diagnostics), complete=not diagnostics,
                witnesses=list(witnesses), diagnostics=list(diagnostics), **details)


def component(units, denominator, required=True, diagnostics=()):
    count = len(units) if denominator == "known" else None
    examined = sum(entry["complete"] for entry in units.values())
    determinate = sum(entry["verdict"] in {"PASS", "FAIL"} for entry in units.values())
    return {"required": required, "units": units, "N": count, "diagnostics": list(diagnostics),
            "verdict_coverage": determinate if count else None,
            "examination_coverage": examined if count else None}


def exit_for(result, complete, report_only):
    if not complete or result in {"INCONCLUSIVE", "EMPTY"}:
        return 2
    return int(result == "FAIL" and not report_only)


def check_policy(policy):
    keys(policy, {"name", "renderer", "approvals", "flags"})
    require(isinstance(policy["name"], str) and policy["name"] and isinstance(policy["renderer"], str)
            and isinstance(policy["approvals"], list), "INVALID_POLICY")
    if policy["name"] == "strict":
        require(policy == STRICT, "INVALID_POLICY", "strict policy contents are fixed")
    keys(policy["flags"], FLAGS.keys())
    require(all(type(value) is bool for value in policy["flags"].values()), "INVALID_POLICY")
    for item in policy["approvals"]:
        keys(item, {"name", "library", "type_sha256", "object_sha256"})
        require(name(item["name"], True) and name(item["library"], True)
                and item["name"].startswith(item["library"] + ".")
                and hex_digest(item["type_sha256"]) and hex_digest(item["object_sha256"]),
                "INVALID_POLICY", item)


def decide(record, policy):
    entries = []
    for index, item in enumerate(policy["approvals"]):
        mismatch, unknown = [], []
        if item["name"] != record["name"]:
            mismatch.append("NAME_MISMATCH")
        if item["library"] != record["library"]:
            mismatch.append("PROVENANCE_MISMATCH")
        observed_object = record["artifact"].get("sha256")
        if observed_object is None:
            unknown.append("PROVENANCE_UNKNOWN")
        elif item["object_sha256"] != observed_object and "PROVENANCE_MISMATCH" not in mismatch:
            mismatch.append("PROVENANCE_MISMATCH")
        if policy["renderer"] != RENDERER or record["type_sha256"] is None:
            unknown.append("TYPE_UNKNOWN")
        elif item["type_sha256"] != record["type_sha256"]:
            mismatch.append("TYPE_MISMATCH")
        entries.append(dict(index=index, mismatch=mismatch, unknown=unknown))
    if any(not entry["mismatch"] and not entry["unknown"] for entry in entries):
        return "ALLOWED", entries
    if any(not entry["mismatch"] for entry in entries):
        return "MEMBERSHIP_UNKNOWN", entries
    return "DISALLOWED", entries


def summary_reconcile(summary, library, checked, owned, records):
    by_kind = {kind: {r["name"] for r in records if r["kind"] == kind} for kind in summary}
    primitives = {r["name"] for r in records if r["kind"] == "PRIMITIVE"}
    def declaring_library(ident):
        matches = (lib for lib in checked if ident.startswith(lib + "."))
        return max(matches, key=len, default=None)

    projected = {kind: set() for kind in summary}
    ambiguous = []
    for kind, names in summary.items():
        for ident in sorted(names):
            declaring = declaring_library(ident)
            if declaring == library:
                projected[kind].add(ident)
            elif ident in owned:
                ambiguous.append({"code": "INVENTORY_DISAGREE", "kind": kind,
                                  "detail": "checker name is shared across library boundaries",
                                  "name": ident, "other_library": declaring})
    if "AX_OR_ADM" in projected:
        projected["AX_OR_ADM"] -= primitives
    valid = {(kind, ident) for kind, names in by_kind.items() for ident in names & projected[kind]}
    gaps = [{"code": "INVENTORY_DISAGREE", "kind": kind, "adapter_only": sorted(by_kind[kind] - names),
             "checker_only": sorted(names - by_kind[kind])}
            for kind, names in projected.items() if names != by_kind[kind]]
    gaps.extend(ambiguous)
    gaps.extend({"code": "INVENTORY_DISAGREE", "kind": kind, "detail": "missing or invalid checker section"}
                for kind in sorted(set(SUMMARY.values()) - summary.keys()))
    return valid, gaps


def source_discovery(scope):
    found, gaps = set(), []
    try:
        mode = scope.lstat().st_mode
        if stat.S_ISREG(mode):
            require(scope.suffix == ".v", "INVALID_FILE_TYPE", str(scope))
            return {scope}, gaps
        require(stat.S_ISDIR(mode), "INVALID_FILE_TYPE", str(scope))
    except OSError as exc:
        raise EvidenceError("INPUT_MISSING", str(exc)) from exc
    stack = [scope]
    while stack:
        directory = stack.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    path = Path(entry.path)
                    if entry.is_symlink():
                        gaps.append({"code": "DISCOVERY_FAILED", "detail": f"symbolic link: {path}"})
                    elif entry.is_dir(follow_symlinks=False):
                        stack.append(path)
                    elif path.suffix == ".v":
                        if entry.is_file(follow_symlinks=False):
                            found.add(path)
                        else:
                            gaps.append({"code": "DISCOVERY_FAILED", "detail": str(path)})
        except OSError as exc:
            gaps.append({"code": "DISCOVERY_FAILED", "detail": str(exc)})
    return found, sorted(gaps, key=lambda gap: gap["detail"])


class Audit:
    def __init__(self, args, workspace, report):
        self.args = args
        self.directory = workspace / "staged"
        self.directory.mkdir()
        self.output = workspace / "output"
        self.output.mkdir()
        # Startup and unit queries write their objects here, never into build output.
        self.query_output = workspace / "query"
        self.query_output.mkdir()
        self.report = report
        self.objects = {}
        self.sources = {}
        self.build_errors = {}
        self.snapshots = {}
        self.environment_gaps = []
        self.units = {"inventory": {}, "target": {}}
        self.inventory_denominator = "unknown"
        self.inventory_gaps = []
        self.valid_targets = None
        self.command = 0

    def configure(self):
        args = self.args
        request, digest = data_object(args.manifest)
        self.report["manifest_sha256"] = digest
        keys(request, {"schema", "root", "mode", "build", "targets", "inventory_denominator", "policy"})
        require(request["schema"] == SCHEMA and request["mode"] in {"inventory", "target", "both"}
                and request["inventory_denominator"] in {"known", "unknown"}
                and canonical_absolute(request["root"]), "INVALID_MANIFEST", request)
        self.request = request
        self.root = Path(request["root"])
        scope_arg = Path(args.scope).absolute()
        self.scope = scope_arg.resolve()
        require(self.scope.exists(), "INPUT_MISSING", str(scope_arg))
        require(scope_arg == self.scope and self.scope.is_relative_to(self.root),
                "INVALID_SCOPE", str(scope_arg))
        self.report["request"] = dict(request, scope=str(self.scope))
        self.inventory = request["mode"] != "target"
        self.target = request["mode"] != "inventory"
        require(isinstance(request["build"], list) and isinstance(request["targets"], dict),
                "INVALID_MANIFEST")
        require(self.target or not request["targets"], "INVALID_MANIFEST", "unexpected target list")
        self.project = {}
        paths = set()
        for value in request["build"]:
            keys(value, {"library", "source", "sha256", "imports", "plugins"})
            lib = value["library"]
            require(name(lib, True) and lib not in self.project and safe_relative(value["source"])
                    and hex_digest(value["sha256"]) and lib_list(value["imports"])
                    and plugin_list(value["plugins"]), "INVALID_MANIFEST", value)
            path = self.root / value["source"]
            require(path not in paths and path.name == lib.rsplit(".", 1)[1] + ".v",
                    "INVALID_MANIFEST", value)
            paths.add(path)
            self.project[lib] = value
        require(all(name(target, True) and name(lib, True) and target.startswith(lib + ".")
                    for target, lib in request["targets"].items()), "INVALID_TARGET")
        self.valid_targets = request["targets"]
        profile, digest = data_object(args.profile, args.profile_sha256)
        self.report["profile_sha256"] = digest
        keys(profile, PROFILE_KEYS)
        require(profile["schema"] == SCHEMA and profile["version"] == "9.3.0"
                and profile["launch"] in ([], ["-impredicative-set"]), "ENV_UNPINNED", profile["version"])
        require(isinstance(profile["objects"], dict) and isinstance(profile["runtime"], dict)
                and lib_list(profile["prelude"]) and PRELUDE in profile["prelude"]
                and plugin_list(profile["plugins"]), "INVALID_PROFILE")
        self.profile = profile
        self.report["launch"] = profile["launch"]
        self.prelude = set(profile["prelude"])
        self.sandbox = profile["sandbox"]["path"]
        keys(profile["sandbox"], {"path", "sha256"})
        require(canonical_absolute(self.sandbox) and sha(read(self.sandbox)) == profile["sandbox"]["sha256"],
                "ENV_UNPINNED", self.sandbox)

        for trusted in (args.profile, profile["registry"]["path"]):
            require(not Path(trusted).resolve().is_relative_to(self.root), "ENV_UNPINNED",
                    "keep the profile and registry outside the project")
        self.registry, registry_digest = data_object(profile["registry"]["path"], profile["registry"]["sha256"])
        self.report["registry_sha256"] = registry_digest
        keys(self.registry, {"schema", "version", "sources"})
        require(self.registry["schema"] == SCHEMA and self.registry["version"] == "9.3.0",
                "SOURCE_UNADMITTED", "registry profile")
        if profile["policy"] is None:
            self.policy, policy_digest = STRICT, json_hash(STRICT)
        else:
            self.policy, policy_digest = data_object(profile["policy"]["path"], profile["policy"]["sha256"])
        check_policy(self.policy)
        require(request["policy"] == self.policy["name"], "POLICY_MISMATCH", request["policy"])
        self.report.update(policy=self.policy, policy_sha256=policy_digest)

    def stage(self):
        profile = self.profile
        runtime = profile["runtime"]
        executables = {"bin/rocq", "bin/rocqchk", "lib/rocq-runtime/rocqworker"}
        required = executables | {"lib/rocq-runtime/META", "lib/rocq-skills/audit_93.cmxs"}
        require(required <= runtime.keys(), "ENV_UNPINNED", "missing helper or Rocq executable")
        for path, pin in runtime.items():
            require(safe_relative(path) and (path in required or path.startswith("lib/"))
                    and path not in {"lib/rocq-skills/META"}, "INVALID_PROFILE", path)
            staged_file(self.directory / path, pin, path in executables)
        (self.directory / "lib/rocq-skills/META").write_text(
            'package "audit" (plugin(native) = "audit_93.cmxs")\n')
        (self.directory / "findlib.conf").write_text(
            'path="/audit/lib:/audit/lib/ocaml"\ndestdir="/audit/lib"\n')
        for lib, entry in profile["objects"].items():
            keys(entry, {"path", "sha256", "imports"})
            require(name(lib, True) and lib not in self.project and lib_list(entry["imports"]),
                    "LOADPATH_MISMATCH", lib)
            location = self.location(lib)
            try:
                staged_file(location, {key: entry[key] for key in ("path", "sha256")})
                self.bind_object(lib, entry["sha256"], "pinned")
            except EvidenceError as exc:
                self.build_errors[lib] = exc
        require(self.prelude <= profile["objects"].keys(), "DEP_MISSING", PRELUDE)
        parents = sorted({lib.rsplit(".", 1)[0] for lib in self.project | profile["objects"]})
        for parent in parents:
            (self.directory / "objects" / parent).mkdir(parents=True, exist_ok=True)
        self.load_map = [(parent, f"/audit/objects/{parent}") for parent in reversed(parents)]
        self.map_argv = [part for parent, path in reversed(self.load_map) for part in ("-Q", path, parent)]
        self.report["load_map"] = self.load_map
        self.report["runtime"] = runtime
        stdout, _ = self.process("version", ["--version"], "ENV_UNPINNED")
        require(re.fullmatch(rb"The Rocq Prover, version 9\.3\.0\ncompiled with OCaml [0-9.]+\n", stdout),
                "ENV_UNPINNED", stdout)

    def location(self, lib, suffix=".vo"):
        parent, basename = lib.rsplit(".", 1)
        return self.directory / "objects" / parent / (basename + suffix)

    def sandbox_path(self, path):
        return "/audit/" + path.relative_to(self.directory).as_posix()

    def bind_object(self, lib, digest, origin):
        self.objects[lib] = {"sha256": digest, "loaded_path": self.sandbox_path(self.location(lib)),
                             "origin": origin}

    def process(self, stage, argv, code, output_library=None):
        output_mounts = []
        if output_library is not None:
            # Rocq derives the library from the -o location. Keep it under the
            # mapped parent and mount the pre-existing inputs individually RO.
            parent = self.location(output_library).parent
            output_mounts = ["--bind", str(self.output), self.sandbox_path(parent)]
            for entry in sorted(parent.iterdir()):
                output_mounts += ["--ro-bind", str(entry), self.sandbox_path(entry)]
        out_dir = self.query_output if stage == "query" else self.output
        command = [self.sandbox, "--unshare-all", "--die-with-parent", "--clearenv",
                   "--ro-bind", "/usr/lib", "/usr/lib", "--symlink", "usr/lib", "/lib64",
                   "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
                   "--ro-bind", str(self.directory), "/audit", "--bind", str(out_dir), "/out",
                   *output_mounts, "--chdir", "/audit", "--setenv", "PATH", "/audit/bin", "--setenv", "HOME", "/nonexistent",
                   "--setenv", "LC_ALL", "C", "--setenv", "TZ", "UTC",
                   "--setenv", "OCAMLPATH", "/audit/lib", "--setenv", "OCAMLLIB", "/audit/lib/ocaml",
                   "--setenv", "OCAMLFIND_CONF", "/audit/findlib.conf", "/audit/bin/rocq", *argv]
        self.command += 1
        timeout = CHECKER_TIMEOUT if stage == "recursive-check" else TIMEOUT
        log = dict(id=self.command, stage=stage, argv=command, environment={},
                   cwd=str(self.directory.parent), timeout_seconds=timeout)
        self.report["commands"].append(log)
        try:
            proc = subprocess.run(command, env={}, cwd=self.directory.parent, capture_output=True,
                                  timeout=timeout, check=False)
            stdout, stderr = proc.stdout, proc.stderr
            log["exit"] = proc.returncode
        except (OSError, subprocess.TimeoutExpired) as exc:
            stdout, stderr = getattr(exc, "stdout", None) or b"", getattr(exc, "stderr", None) or b""
            log.update(exit=None, operational_error=str(exc))
        for stream, payload in (("stdout", stdout), ("stderr", stderr)):
            try:
                log[stream] = payload.decode()
            except UnicodeError:
                log[stream + "_base64"] = base64.b64encode(payload).decode("ascii")
        if log["exit"] != 0 or re.search(rb"^(?:Error:|Anomaly:|Fatal error:)", stderr, re.M):
            reason = code
            if log["exit"] is None:
                reason = "TIMEOUT" if "timed out" in log.get("operational_error", "") else code
            elif stage == "compile" and b"Cannot find a physical path bound to logical path" in stderr:
                reason = "DEP_MISSING"
            raise EvidenceError(reason, stderr[-1500:].decode("utf8", "backslashreplace"), self.command)
        return stdout, stderr

    def source(self, lib):
        entry = self.project[lib]
        edge = {key: entry[key] for key in ("library", "sha256", "imports", "plugins")}
        require(edge in self.registry["sources"] and set(entry["plugins"]) <= set(self.profile["plugins"]),
                "SOURCE_UNADMITTED", lib)
        original = self.root / entry["source"]
        require(original == original.resolve(), "SOURCE_UNADMITTED", str(original))
        try:
            data = read(original)
        except OSError as exc:
            raise EvidenceError("SOURCE_UNAVAILABLE", str(exc)) from exc
        require(sha(data) == entry["sha256"], "ARTIFACT_STALE", str(original))
        return original, data

    def prerequisites(self, roots):
        # Project entries use their explicit ordered direct imports. Pinned
        # external objects have a separately maintained dependency closure.
        all_libraries = self.project | self.profile["objects"]
        closed, visiting = set(), set()

        def visit(lib):
            require(lib not in visiting, "BUILD_ORDER", lib)
            require(lib in all_libraries, "DEP_MISSING", lib)
            if lib in closed:
                return
            visiting.add(lib)
            for dependency in all_libraries[lib]["imports"]:
                visit(dependency)
            visiting.remove(lib)
            closed.add(lib)

        for root in sorted(roots):
            visit(root)
        return closed

    def continuity(self, libraries):
        for lib in sorted(libraries):
            require(lib in self.objects, "ARTIFACT_MISSING", lib)
            try:
                require(sha(read(self.location(lib))) == self.objects[lib]["sha256"],
                        "LOADED_ARTIFACT_MISMATCH", lib)
                if lib in self.project:
                    original = self.root / self.project[lib]["source"]
                    require(original == original.resolve()
                            and sha(read(original)) == self.project[lib]["sha256"]
                            and sha(read(self.location(lib, ".v"))) == self.project[lib]["sha256"],
                            "ARTIFACT_STALE", str(original))
            except OSError as exc:
                raise EvidenceError("ARTIFACT_MISSING", str(exc)) from exc

    def script(self, mode, subject, roots=()):
        lines = ['Declare ML Module "rocq-skills.audit".', f"Require Import {PRELUDE}."]
        for root in roots:
            if root != PRELUDE:
                lines.append(f"Require {root}.")
        lines.append(f'RocqSkillsAudit "{self.args.run_id}" "{self.command + 1}" "{mode}" "{subject}".')
        return "\n".join(lines) + "\n"

    def compile_argv(self):
        return ["compile", "-q", "-boot", "-noinit", *self.map_argv, *self.profile["launch"]]

    def build(self):
        for lib in self.project:
            try:
                dependencies = self.prerequisites(self.project[lib]["imports"]) | self.prelude
                for dep in sorted(dependencies):
                    if dep in self.build_errors:
                        raise EvidenceError("DEP_MISSING", {"library": dep,
                                            "cause": self.build_errors[dep].diagnostic})
                    require(dep in self.objects, "BUILD_ORDER", dep)
                original, data = self.source(lib)
                location = self.location(lib, ".v")
                location.write_bytes(data)
                location.chmod(0o400)
                self.sources[lib] = {"path": str(original), "sha256": sha(data),
                                     "staged_path": self.sandbox_path(location)}
                entrypoint = self.directory / "Init.v"
                script = self.script("compiler", lib)
                entrypoint.write_text(script)
                output = self.output / self.location(lib).name
                require(not output.exists() and not self.location(lib).exists(), "ARTIFACT_STALE", lib)
                self.continuity(dependencies)
                try:
                    out, notices = self.process("compile", [*self.compile_argv(), "-l", "/audit/Init.v",
                                                      "-o", self.sandbox_path(self.location(lib)),
                                                      self.sandbox_path(location)],
                                          "BUILD_FAILED", output_library=lib)
                finally:
                    self.report["commands"][-1]["vernacular"] = script
                require(not re.search(rb"\[unknown-option(?:,|\])", notices),
                        "FLAGS_UNKNOWN", notices[-1500:].decode("utf8", "backslashreplace"))
                initial, final = adapter_frames(out, self.args.run_id, self.command,
                                                [("compiler", lib), ("compiler-exit", lib)])
                observations(initial)
                bind_adapter(initial, self.objects, self.load_map, self.prelude)
                bind_adapter(final, self.objects, self.load_map, dependencies)
                self.continuity(dependencies)
                require(sha(read(original)) == sha(data) == sha(read(location)),
                        "ARTIFACT_STALE", str(original))
                require(output.is_file(), "ARTIFACT_MISSING", str(output))
                digest = sha(read(output))
                output.chmod(0o400)
                output.rename(self.location(lib))
                self.bind_object(lib, digest, "fresh")
            except (EvidenceError, OSError) as exc:
                error = exc if isinstance(exc, EvidenceError) else EvidenceError("BUILD_FAILED", str(exc))
                error.diagnostic.setdefault("command", self.command if self.command > 0 else None)
                self.build_errors[lib] = error
            finally:
                for path in self.output.iterdir():
                    path.unlink()

    def query(self, mode, subject, library):
        roots = {PRELUDE} if library == PRELUDE else {PRELUDE, library}
        allowed = self.prerequisites([library]) | self.prelude
        if library in self.build_errors:
            raise self.build_errors[library]
        for dep in sorted(allowed):
            if dep in self.build_errors:
                raise EvidenceError("DEP_MISSING", {"library": dep, "cause": self.build_errors[dep].diagnostic})
        self.continuity(allowed)
        out, err = self.process("recursive-check", ["check", "-boot", "-d", "misc", "-o",
                                *self.map_argv, *self.profile["launch"], *sorted(roots)],
                                "OBJECT_CHECK_FAILED")
        checked, summary, summary_notes = checker_trace(out, err, self.objects, self.load_map, roots, allowed)
        self.report["commands"][-1]["checked"] = sorted(checked)
        self.report["commands"][-1]["summary_notes"] = summary_notes
        self.continuity(allowed)
        query = self.directory / "Query.v"
        script = self.script(mode, subject, sorted(roots))
        query.write_text(script)
        try:
            try:
                stdout, _ = self.process("query", [*self.compile_argv(), "-o", "/out/Query.vo", "/audit/Query.v"],
                                         "QUERY_ERROR")
            finally:
                self.report["commands"][-1]["vernacular"] = script
            (rows,) = adapter_frames(stdout, self.args.run_id, self.command, [(mode, subject)])
            bind_adapter(rows, self.objects, self.load_map, checked)
            self.continuity(allowed)
            snapshot = observations(rows)
        except (EvidenceError, OSError) as exc:
            gap = dict(diagnostic(exc), command=self.command, snapshot=f"{mode}:{subject}")
            self.environment_gaps.append(gap)
            raise
        self.snapshots[f"{mode}:{subject}"] = {
            "flags": snapshot, "command": self.command, "artifacts": sorted(checked)}
        return rows, summary, checked, sorted(allowed)

    def examine(self, mode, subject, library):
        rows, summary, checked, lineage = self.query(mode, subject, library)
        gaps, witnesses, records, advisory = [], [], [], []
        owned, views, targets = {}, [], []
        for row in rows:
            tag = row[0]
            if tag == "owned":
                _, kind, ident, lib, _ = row
                require(lib == library and ident not in owned, "PARSE_INCOMPLETE", row)
                owned[ident] = kind
            if tag == "view":
                views.append(row[1:])
            if tag.startswith("target"):
                targets.append(row)
            if tag == "unsupported-dependency":
                gaps.append({"code": row[1], "detail": row[2]})
            if tag in {"unsupported-inventory", "unsupported-flags"}:
                gaps.append({"code": "INVENTORY_INCOMPLETE" if tag == "unsupported-inventory"
                             else "FLAGS_UNKNOWN", "detail": row[1]})
        if mode == "target":
            require(len(targets) == 1 and targets[0][1] == subject, "PARSE_INCOMPLETE", targets)
            require(targets[0][0] != "target-missing", "TARGET_NOT_FOUND", subject)
            require(targets[0][0] != "target-ambiguous", "NAME_AMBIGUOUS", subject)
            require(targets[0][3] == library or any(gap["code"] == "TARGET_NOT_CONSTANT" for gap in gaps),
                    "TARGET_LIBRARY_MISMATCH", targets[0])
            require(any(view == ["canonical", targets[0][2]] for view in views)
                    or any(gap["code"] == "TARGET_NOT_CONSTANT" for gap in gaps), "PARSE_INCOMPLETE", targets[0])

        observed = set()
        for tag, kind, ident, lib, payload in (row for row in rows if row[0] in {"local", "dependency"}):
            key = (kind, ident)
            require(key not in observed and lib in checked
                    and (tag != "local" or lib == library and ident in owned)
                    and (tag != "dependency" or ["canonical", ident] in views),
                    "PARSE_INCOMPLETE", (tag, kind, ident, lib))
            observed.add(key)
            record = dict(kind=kind, name=ident, library=lib, artifact=self.objects[lib],
                          type_representation=payload if kind == "AX_OR_ADM" else None,
                          type_sha256=sha(payload.encode()) if kind == "AX_OR_ADM" and payload else None)
            records.append(record)
            if kind == "PRIMITIVE":
                record["registration"] = payload
            if kind == "INDICES":
                advisory.append(record)
            if kind in MARKERS:
                witnesses.append(record)
            if kind == "AX_OR_ADM":
                decision, entries = decide(record, self.policy)
                record.update(policy=decision, policy_entries=entries)
                if decision == "DISALLOWED":
                    witnesses.append(record)
                if decision == "MEMBERSHIP_UNKNOWN":
                    gaps.append({"code": decision, "detail": ident, "entries": entries})
        if mode == "inventory":
            valid, mismatch = summary_reconcile(summary, library, checked, owned, records)
            gaps.extend(mismatch)
            witnesses = [record for record in witnesses if (record["kind"], record["name"]) in valid]
        for gap in gaps:
            gap["command"] = self.command
        count = None if any(gap["code"] == "INVENTORY_INCOMPLETE" for gap in gaps) else len(owned)
        return unit(witnesses, gaps, records=records, views=views, advisory=advisory,
                    owned=owned, declaration_count=count if mode == "inventory" else None,
                    libraries=sorted(checked), lineage=lineage, command=self.command)

    def inventory_scope(self):
        found, gaps = source_discovery(self.scope)
        members = {lib: self.root / entry["source"] for lib, entry in self.project.items()}
        expected = {lib: path for lib, path in members.items()
                    if path == self.scope or self.scope.is_dir() and path.is_relative_to(self.scope)}
        candidates = set(expected.values())
        if found - candidates:
            gaps.append({"code": "DISCOVERY_FAILED", "detail": "unlisted files",
                         "files": sorted(map(str, found - candidates))})
        if candidates - found:
            gaps.append({"code": "DISCOVERY_FAILED", "detail": "expected files unavailable",
                         "files": sorted(map(str, candidates - found))})
        return found, expected, gaps

    def run(self):
        self.configure()
        self.stage()
        inventory = None
        if self.inventory:
            inventory = self.inventory_scope()
            self.inventory_gaps.extend(inventory[2])
            self.report["diagnostics"].extend(inventory[2])
            discovered, declared, _ = inventory
            if discovered <= set(declared.values()):
                self.inventory_denominator = self.request["inventory_denominator"]
        else:
            require(self.scope.exists(), "INPUT_MISSING", str(self.scope))
            require(self.scope.is_dir() or self.scope.is_file() and self.scope.suffix == ".v",
                    "INVALID_FILE_TYPE", str(self.scope))
        try:
            self.query("environment", "", PRELUDE)
        except (EvidenceError, OSError) as exc:
            self.environment_gaps.append(diagnostic(exc))
        self.build()
        selected = {"inventory": {}, "target": self.request["targets"]}
        if inventory is not None:
            found, expected, _ = inventory
            selected["inventory"] = {lib: lib for lib in expected}
        for mode, units in selected.items():
            for subject, lib in units.items():
                try:
                    require(mode != "inventory" or expected[subject] in found, "DISCOVERY_FAILED", subject)
                    self.units[mode][subject] = self.examine(mode, subject, lib)
                except (EvidenceError, OSError) as exc:
                    gap = diagnostic(exc)
                    gap.setdefault("command", self.command)
                    self.units[mode][subject] = unit(diagnostics=[gap])
        # Revalidate after all observations. A later drift affects only units
        # whose input lineage depends on the changed source or object.
        try:
            current = self.inventory_scope() if inventory is not None else None
        except (EvidenceError, OSError) as exc:
            current = None
            self.report["diagnostics"].append(diagnostic(exc))
        if current != inventory:
            gap = {"code": "DISCOVERY_FAILED", "detail": "scope changed during run"}
            self.report["diagnostics"].append(gap)
            self.inventory_gaps.append(gap)
            self.inventory_denominator = "unknown"
            current_files = current[0] if current else set()
            for lib, entry in self.units["inventory"].items():
                if expected[lib] not in current_files and "lineage" in entry:
                    self.units["inventory"][lib] = unit(diagnostics=[{"code": "SCOPE_CHANGED", "detail": lib}])
                    self.snapshots.pop(f"inventory:{lib}", None)
        for mode, units in self.units.items():
            for subject, entry in units.items():
                if "lineage" not in entry:
                    continue
                try:
                    self.continuity(entry["lineage"])
                except EvidenceError as exc:
                    units[subject] = unit(diagnostics=[exc.diagnostic])
                    self.snapshots.pop(f"{mode}:{subject}", None)
                    self.environment_gaps.append(exc.diagnostic)
        try:
            self.continuity(self.prelude)
        except EvidenceError as exc:
            self.snapshots.pop("environment:", None)
            self.environment_gaps.append(exc.diagnostic)
        self.report.update(sources=self.sources, artifacts=self.objects,
                           build_errors={lib: exc.diagnostic for lib, exc in self.build_errors.items()})

    def components(self):
        mode = getattr(self, "request", {}).get("mode")
        inventory_required = mode in {"inventory", "both"}
        target_required = mode in {"target", "both"}
        for subject in self.valid_targets or ():
            self.units["target"].setdefault(subject, unit(diagnostics=[
                {"code": "UNIT_UNEXAMINED", "detail": subject}]))
        result = {
            "inventory": component(self.units["inventory"], self.inventory_denominator
                                   if inventory_required else "known", inventory_required,
                                   self.inventory_gaps),
            "target": component(self.units["target"], "unknown"
                                if target_required and self.valid_targets is None else "known",
                                target_required),
        }
        expected_flags = getattr(self, "policy", STRICT)["flags"]
        findings = [dict(snapshot=key, flag=field, actual=value, expected=expected_flags[field],
                         command=snapshot["command"], artifacts=snapshot["artifacts"])
                    for key, snapshot in self.snapshots.items()
                    for field, value in snapshot["flags"].items() if value != expected_flags[field]]
        gaps = list(self.environment_gaps)
        if "environment:" not in self.snapshots:
            gaps.append({"code": "SNAPSHOT_UNAVAILABLE", "detail": "startup"})
        environment = unit(findings, gaps, snapshots=self.snapshots)
        result["environment"] = component({"environment": environment}, "known")
        return result


def diagnostic(exc):
    if isinstance(exc, EvidenceError):
        return exc.diagnostic
    return {"code": "INPUT_ERROR", "detail": str(exc)}


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise EvidenceError("USAGE", message)


def finish(report):
    components = report["components"]
    for item in components.values():
        entries = item["units"].values()
        item["complete"] = (not item["diagnostics"] and item["N"] is not None
                            and all(entry["complete"] for entry in entries))
        item["verdict"] = ("FAIL" if any(entry["witnesses"] for entry in entries)
                           else "INCONCLUSIVE" if not item["complete"]
                           else "EMPTY" if item["N"] == 0 else "PASS")
    required = [item for item in components.values() if item["required"]]
    complete = not report["diagnostics"] and all(item["complete"] for item in required)
    result = ("FAIL" if any(item["verdict"] == "FAIL" for item in required)
              else "INCONCLUSIVE" if not complete
              else "EMPTY" if any(item["N"] == 0 for item in required) else "PASS")
    report.update(complete=complete, verdict=result,
                  exit=exit_for(result, complete, report["report_only"]))
    return report["exit"]


def main(argv):
    # The mode is the parsed option. An unparsed invocation stays enforcing.
    report = {"schema": SCHEMA, "report_only": False, "diagnostics": [],
              "commands": [], "components": {}, "run_id": None}
    # Help would exit 0 without a report. Treat it as a usage error.
    parser = ArgumentParser(allow_abbrev=False, add_help=False)
    parser.add_argument("scope")
    parser.add_argument("--report-only", action="store_true")
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--profile-sha256", required=True)
    parser.add_argument("--run-id", required=True)
    try:
        args = parser.parse_args(argv)
        report["report_only"] = args.report_only
        report["run_id"] = args.run_id
        require(RUN_ID.fullmatch(args.run_id) and hex_digest(args.profile_sha256),
                "USAGE", "invalid invocation identity or profile pin")
        with tempfile.TemporaryDirectory(prefix="rocq-skills-audit-", dir="/tmp") as root:
            audit = Audit(args, Path(root), report)
            try:
                audit.run()
            finally:
                report["components"] = audit.components()
    except (EvidenceError, OSError, ValueError, KeyError, TypeError) as exc:
        report["diagnostics"].append(diagnostic(exc))
    status = finish(report)
    print(json.dumps(report, sort_keys=True))
    print(f"{report['verdict']} ({'complete' if report['complete'] else 'incomplete'})", file=sys.stderr)
    for gap in report["diagnostics"]:
        print(f"{gap['code']}: {gap.get('detail', '')}", file=sys.stderr)
    for component, block in report["components"].items():
        for subject, result in block["units"].items():
            for gap in result["diagnostics"]:
                print(f"{component} {subject}: {gap['code']} (command {gap.get('command', 'n/a')})",
                      file=sys.stderr)
            for witness in result["witnesses"]:
                identity = witness.get("name", witness.get("flag"))
                print(f"{component} {subject}: {witness.get('kind', 'FLAG')} {identity}", file=sys.stderr)
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
