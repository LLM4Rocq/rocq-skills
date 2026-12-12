# Local Rocq assumption assurance (experimental)

Use the Rocq 9.3.0 native toolchain and OCaml findlib to build the
version-matched adapter. The current isolation profile uses Bubblewrap
and the Linux x86-64 system loader under `/usr/lib`. Run the build
from the Rocq Skills checkout root.

```sh
bash plugins/rocq/lib/assurance/build_adapter.sh /absolute/path/to/new-adapter-directory
```

Run the original entry point by an explicit path with one regular `.v` file
or directory. The launcher requires a slash in its invocation path (`$0`)
and locates the driver after resolving that path with `/usr/bin/realpath`.
A command such as `bash check_axioms.sh` passes a bare script name and is
refused. Ordinary shell command lookup can supply a path containing a slash.

```sh
bash "$ROCQ_SCRIPTS/check_axioms.sh" PROJECT_SCOPE \
  --manifest REQUEST.json --profile TRUSTED_PROFILE.json \
  --profile-sha256 TRUSTED_PROFILE_SHA256 --run-id FRESH_32_HEX_DIGITS
```

Choose a fresh invocation ID at the caller. Obtain the profile pin and
the admission registry from the reviewing authority outside the project.
Review each exact source with its direct imports and approved plugins
before adding it to the registry. The profile has read-only access to
staged artifacts and writable access to a private output directory.
The OS, host runtime, reviewing authority, caller and verifier are
trusted. Keep the host copies of all inputs under the authority's
control throughout a run.

## Request and profile

Set `schema` to `rocq-skills-assurance-v1` in the request, admission
registry and profile. Use the exact fields listed for each object.
Reject duplicate keys. Use canonical absolute host paths for trusted
pins and the project root. Use qualified Rocq library and target names.
A `Pin` is an object with `path` and lowercase `sha256` keys.

| File or object | Fields |
|---|---|
| Request | `schema`, `root`, `mode` (`inventory`, `target` or `both`), `build` (ordered source entries), `targets` (target name to visible declaring library), `inventory_denominator` (`known` or `unknown`), `policy` (name) |
| Source entry | `source` (relative source path with basename matching the library), `library`, `sha256`, ordered `imports` (explicit direct library names, including Prelude if imported explicitly) and `plugins` (explicit plugin package names) |
| Admission registry | `schema`, `version` (`9.3.0`), `sources` (reviewed source entries without the relative source path) |
| Profile | `schema`, `version` (`9.3.0`), `registry` (Pin), `policy` (Pin or null for strict), `launch` ([] or explicitly pinned `["-impredicative-set"]`), `runtime` (staged relative path to Pin), `objects` (external library to Pin extended with its independently specified `imports`), `prelude` (exact transitive Prelude set including Prelude), `plugins` (allowed named packages), `sandbox` (Pin) |
| Policy | `name`, `renderer`, `flags` (all nine booleans) and `approvals` (list of `name`, `library`, `type_sha256` and `object_sha256`) |

Pin the native `bin/rocq`, `bin/rocqchk`, `lib/rocq-runtime/META`,
`lib/rocq-skills/audit_93.cmxs`, `lib/rocq-runtime/rocqworker` and the toolchain's runtime META and
native plugin files required for the approved profile. Pin the
Bubblewrap executable and the complete admissible external `.vo`
closure. The driver constructs flat physical directories for logical
parents and records the ordered `-Q` setup. The driver loads the
adapter before requiring Prelude. Project objects are freshly compiled
from staged approved sources and recursively checked with the native
checker. An object alongside an original source does not enter the
trusted load map.

Strict rejects every authenticated in-scope compiled `AX_OR_ADM`
including ordinary and generated admissions. A named alternative
authorizes only independently approved exact names, type hashes and
object digests. The initial type renderer
`rocq-9.3-monomorphic-type-v1` uses a bounded kernel representation with
explicit name, relevance and binder-index fields. An unavailable
representation is a membership gap when it could affect the policy.
Use an approved renderer/object pairing. The audit covers stored terms
and selected flags under the profile. Unsupported inventory shapes,
unavailable proof terms, unaccounted primitive registrations and
unsupported theory settings produce scoped gaps.

## Consume the verdict

Inventory covers compiled declarations owned by the selected files.
Target mode follows the stored closure of explicit qualified constants.
Specify both scopes when the workflow requires both guarantees. Native
`Print Assumptions`, MCP results and the lexical admission analyzer are
advisory for this gate.

Read the single JSON record on stdout and preserve stderr and the real
process exit. Check the schema, invocation ID, normalized request
(including scope and targets), manifest, profile, registry and policy
hashes, launch options and report mode against values recorded by the
caller. The enforcing gate accepts a validated complete `PASS` with
exit 0. The companion validator takes the report path, caller's
pre-recorded binding JSON and real process status.

```sh
python3 -I -B plugins/rocq/lib/assurance/accept_report.py audit.json caller-bindings.json "$audit_exit"
```

Use exactly these top-level caller binding fields. Set `request` to the
manifest object with `scope` set to the canonical absolute source file
or directory passed to the launcher. Include `run_id`, `manifest_sha256`, `profile_sha256`,
`registry_sha256`, `policy_sha256`, `launch`, `report_only`, `policy`,
`runtime` and `pinned_artifacts`. Set `pinned_artifacts` to a mapping of
external logical names to digests from the trusted profile's `objects`.
Derive these values before launching the producer and use the default
policy contents in strict mode.
The validator compares these trusted values and checks the scoped typed
evidence. The producer checks native observations and fresh artifact
integrity.

A complete `FAIL` exits 1. With `--report-only`, a complete
`FAIL` exits 0 and retains its witnesses. A partial `FAIL`, an
`INCONCLUSIVE` or an `EMPTY` result exits 2 in either mode. Treat
interruption, mismatched binding or absent output as an operational
failure. Review report-only results by their semantic verdict and
coverage.
