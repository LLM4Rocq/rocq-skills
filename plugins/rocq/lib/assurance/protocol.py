"""The versioned adapter and recursive checker evidence protocols."""
import hashlib
import re

NAME = r"[A-Za-z_][A-Za-z0-9_']*(?:\.[A-Za-z_][A-Za-z0-9_']*)*"
PATH = r"/audit/objects/[A-Za-z0-9_'.]+(?:/[A-Za-z0-9_'.]+\.vo)?"
ROW = re.compile(rb"ROCQ-AUDIT-1 (?:[0-9a-f]{2})*(?::(?:[0-9a-f]{2})*)+\n")
FLAGS = {
    "guard": True, "positive": True, "universes": True, "impredicative-set": False,
    "indices-matter": False, "uip": False, "sprop": True, "rewrite-rules": False,
    "eliminations": True,
}
SUMMARY = {
    "Axioms": "AX_OR_ADM",
    "Constants/Inductives relying on type-in-type": "UNIVERSES",
    "Constants/Inductives relying on unsafe (co)fixpoints": "GUARD",
    "Inductives whose positivity is assumed": "POSITIVITY",
}
MARKERS = set(SUMMARY.values()) - {"AX_OR_ADM"}
RENDERER = "rocq-9.3-monomorphic-type-v1"
KINDS = MARKERS | {"AX_OR_ADM", "PRIMITIVE", "INDICES"}
GAPS = {
    "DECLARATION_UNAVAILABLE", "VISIBLE_TYPE_UNAVAILABLE", "OPAQUE_BODY_UNAVAILABLE",
    "OPEN_TERM", "FLAGS_UNKNOWN", "REWRITE_SYMBOL", "PRIMITIVE_UNKNOWN", "TARGET_NOT_CONSTANT",
}

MAP_ROWS = {"loadpath": 3, "library": 4, "intern": 3, "unlocated": 2}
MODE_ROWS = {
    "compiler": {"flag": 3},
    "compiler-exit": {},
    "environment": {"flag": 3},
    "inventory": {"flag": 3, "owned": 5, "local": 5, "unsupported-inventory": 2,
                  "unsupported-flags": 2, "unsupported-dependency": 3},
    "target": {"flag": 3, "target": 4, "dependency": 5, "target-missing": 2,
               "target-ambiguous": 2, "view": 3, "unsupported-dependency": 3},
}


class EvidenceError(Exception):
    def __init__(self, code, detail="", command=None):
        super().__init__(code, detail)
        self.diagnostic = {"code": code, "detail": str(detail)}
        if command is not None:
            self.diagnostic["command"] = command


def require(condition, code, detail=""):
    if not condition:
        raise EvidenceError(code, detail)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def name(value, qualified=False):
    return isinstance(value, str) and re.fullmatch(NAME, value) and (not qualified or "." in value)


def adapter_frames(stream, run, invocation, scopes):
    lines = stream.splitlines(keepends=True)
    if scopes and scopes[0][0] == "compiler":
        # The admitted source can emit a native notice after the startup
        # footer and before the exit header. Keep it in the raw capture and
        # require an intact adapter stream on both sides.
        startup_end = next((i for i, line in enumerate(lines)
                            if line.startswith(b"ROCQ-AUDIT-1 656e64:")), -1)
        exit_begin = next((i for i, line in enumerate(lines[startup_end + 1:], startup_end + 1)
                           if line.startswith(b"ROCQ-AUDIT-1 ")), len(lines))
        if startup_end >= 0:
            lines = lines[:startup_end + 1] + lines[exit_begin:]
    require(lines and all(ROW.fullmatch(line) for line in lines), "PARSE_INCOMPLETE",
            "unsupported adapter stream")
    try:
        rows = [[bytes.fromhex(part).decode() for part in line[13:-1].decode().split(":")]
                for line in lines]
    except UnicodeError as exc:
        raise EvidenceError("PARSE_INCOMPLETE", "invalid adapter encoding") from exc

    result = []
    for mode, subject in scopes:
        key = [run, str(invocation), mode, subject]
        require(rows and rows[0] == ["begin", *key], "PARSE_INCOMPLETE", "frame header")
        end = next((i for i, row in enumerate(rows) if row[0] == "end"), 0)
        require(end > 0 and rows[end] == ["end", *key, str(end - 1)],
                "PARSE_INCOMPLETE", "frame footer or record count")
        body, rows = rows[1:end], rows[end + 1:]
        require(len(set(map(tuple, body))) == len(body), "PARSE_INCOMPLETE", "duplicate adapter row")
        arities = MAP_ROWS | MODE_ROWS[mode]
        for row in body:
            tag = row[0]
            require(tag in arities and len(row) == arities[tag], "PARSE_INCOMPLETE", row)
            if tag in {"local", "dependency", "owned"}:
                _, kind, ident, lib, payload = row
                require(name(lib, True) and name(ident, True) and ident.startswith(lib + "."),
                        "PARSE_INCOMPLETE", row)
                allowed = {"CONSTANT", "INDUCTIVE_BLOCK"} if tag == "owned" else KINDS
                require(kind in allowed and (kind in {"AX_OR_ADM", "PRIMITIVE"} or not payload),
                        "PARSE_INCOMPLETE", row)
            if tag == "unsupported-dependency":
                require(row[1] in GAPS and bool(row[2]), "PARSE_INCOMPLETE", row)
            if tag == "view":
                require(row[1] in {"visible", "canonical"} and name(row[2], True),
                        "PARSE_INCOMPLETE", row)
        result.append(body)
    require(not rows, "PARSE_INCOMPLETE", "trailing adapter output")
    return result


def observations(rows):
    pairs = [row[1:] for row in rows if row[0] == "flag"]
    values = dict(pairs)
    require(len(pairs) == len(values) and values.keys() == FLAGS.keys()
            and set(values.values()) <= {"true", "false"}, "FLAGS_UNKNOWN", pairs)
    return {key: value == "true" for key, value in values.items()}


def bind_adapter(rows, expected, load_map, required):
    observed = [tuple(row[1:]) for row in rows if row[0] == "loadpath"]
    require(observed == load_map, "LOADPATH_MISMATCH", observed)
    intern = [tuple(row[1:]) for row in rows if row[0] == "intern"]
    loaded = [tuple(row[1:]) for row in rows if row[0] == "library"]
    require(not any(row[0] == "unlocated" for row in rows)
            and len(intern) == len(loaded) == len(required)
            and {row[0] for row in intern} == {row[0] for row in loaded} == required,
            "LOAD_SET_MISMATCH", {"expected": sorted(required), "interned": intern, "loaded": loaded})
    for lib, path in intern:
        require(path == expected[lib]["loaded_path"], "LOADED_ARTIFACT_MISMATCH", (lib, path))
    for lib, path, resolved in loaded:
        require(path == resolved == expected[lib]["loaded_path"], "LOADED_ARTIFACT_MISMATCH",
                (lib, path, resolved))


def checker_trace(stdout, stderr, expected, load_map, roots, allowed):
    """Only the Rocq 9.3.0 verbose boot command produces this subscribed envelope."""
    require(stdout == b"Welcome to Chicken 9.3.0\n", "CHECKER_TRACE", "checker banner")
    try:
        notice = stderr.decode()
    except UnicodeError as exc:
        raise EvidenceError("CHECKER_TRACE", "checker encoding") from exc

    lines = notice.splitlines()
    history = list(reversed(load_map))
    cursor = 0
    for logical, physical in history:
        direct = f"path: {logical} -> {physical}"
        split = [f"path: {logical} ->", physical]
        if lines[cursor:cursor + 1] == [direct]:
            cursor += 1
        elif lines[cursor:cursor + 2] == split:
            cursor += 2
        else:
            raise EvidenceError("LOADPATH_MISMATCH", f"checker map at {logical}")
    end = next((i for i, line in enumerate(lines) if line == "Ordered list:"), -1)
    require(end >= cursor, "CHECKER_TRACE", "missing checker order")
    intern = re.findall(rf"^\[intern ({PATH}) \.\.\.\n done\]$", "\n".join(lines[cursor:end]), re.M)
    intern_text = re.sub(rf"^\[intern {PATH} \.\.\.\n done\]$", "",
                         "\n".join(lines[cursor:end]), flags=re.M)
    require(not intern_text.strip() and len(intern) == len(set(intern)),
            "CHECKER_TRACE", "invalid or duplicate checker intern record")
    cursor = end + 1
    order = []
    while cursor < len(lines) and re.fullmatch(rf"  {NAME}", lines[cursor]):
        order.append(lines[cursor].strip())
        cursor += 1
    names = set(order)
    require(roots <= names <= allowed and len(order) == len(names)
            and {expected[lib]["loaded_path"] for lib in names} == set(intern),
            "CHECKER_TRACE", {"order": order, "intern": intern, "requested": sorted(roots)})
    footer = "Modules were successfully checked"
    headers = [(i, line.removeprefix("Checking library: ")) for i, line in enumerate(lines)
               if line.startswith("Checking library:")]
    require(lines.count(footer) == 1 and len(headers) == len(order)
            and [lib for _, lib in headers] == order,
            "CHECKER_TRACE", "checker coverage or footer")
    end = lines.index(footer)
    checked = lines[cursor:end]
    # Debug detail for checked fields is advisory. An additional path/intern
    # event or an unrecognized phase in this region invalidates the trace.
    require(checked and all(not line.strip() or line.startswith(("Checking library: ", "  checking "))
                            for line in checked)
            and headers and cursor <= headers[0][0] <= headers[-1][0] < end,
            "CHECKER_TRACE", "checker phase order")
    if lines.count("CONTEXT SUMMARY") != 1 or lines[end + 1:end + 4] != [
            "", "CONTEXT SUMMARY", "==============="]:
        return names, {}, ["unavailable checker context summary"]
    return names, *checker_summary(lines[end + 4:])


def checker_summary(lines):
    sections, diagnostics, invalid, current = {}, [], set(), None
    for line in lines:
        if not line.strip():
            continue
        if line.startswith("* "):
            label, sep, payload = line[2:].partition(":")
            current = SUMMARY.get(label)
            if current is None:
                diagnostics.append(line)
            elif not sep or current in sections or payload not in {"", " <none>"}:
                invalid.add(current)
                diagnostics.append(line)
                current = None
            else:
                sections[current] = (payload == " <none>", set())
        elif current:
            empty, records = sections[current]
            ident = line.strip()
            if line == "    " + ident and name(ident, True) and not empty and ident not in records:
                records.add(ident)
            else:
                invalid.add(current)
                diagnostics.append(line)
        else:
            diagnostics.append(line)
    return {key: records for key, (empty, records) in sections.items()
            if key not in invalid and empty != bool(records)}, diagnostics
