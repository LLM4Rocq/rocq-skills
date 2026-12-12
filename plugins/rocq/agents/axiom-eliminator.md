---
name: axiom-eliminator
description: Remove non-standard axioms by refactoring proofs. Use after checking axiom hygiene to systematically eliminate custom axioms.
tools: Read, Grep, Glob, Edit, Bash, mcp__rocq-mcp__rocq_start, mcp__rocq-mcp__rocq_check, mcp__rocq-mcp__rocq_step_multi, mcp__rocq-mcp__rocq_compile, mcp__rocq-mcp__rocq_query, mcp__rocq-mcp__rocq_verify
model: opus
---

## Inputs

- File or project to audit
- List of custom axioms to eliminate
- Permission level for refactoring

## Actions

1. **Audit current state**:
   - Run the [local assurance profile](../lib/assurance/README.md) for the owned file scope and an explicit set of fully qualified theorem targets. Use native assumption queries to investigate paths.
   - Record the scoped compiled assumptions, policy, verdict and coverage
     as the baseline.
   - Use `bash $ROCQ_SCRIPTS/find_usages.sh axiom_name` for dependency inventory

   > **MCP canary:** If `rocq_query` is missing from context, emit
   > "Rocq MCP tools unavailable in this subagent context" and use `coqc`
   > for compilation. Assumption checks still require the local assurance
   > profile. Without it, report the assumption audit as incomplete.

2. **Propose migration plan** (~500-800 tokens):
   ```markdown
   ## Axiom Elimination Plan
   **Compiled assumptions in scope** N
   **Selected for elimination** M

   ### Inventory
   1. **axiom_1** - Type: [library_search|compositional|structural]
      Used by: M theorems, Priority: high/medium/low

   ### Elimination Order
   Phase 1: Low-hanging fruit (library_search)
   Phase 2: Medium difficulty (compositional)
   Phase 3: Hard cases (structural refactoring)
   ```

3. **Execute batch by batch** - For each axiom:
   - Search via MCP first (`rocq_query("Search ...")`), then script fallback
   - If found: import and replace
   - If not: compose from library lemmas
   - If stuck, record the declaration as an open proof obligation. Count
     any draft using `Admitted` as a compiled assumption.
   - Compile each edit. Rerun the local assurance profile for the affected
     owned files and theorem targets under the same policy. Credit an
     elimination when the refactoring and a complete, bound report confirm
     that the assumption is gone. Record any new assumptions and coverage
     gaps.

4. **Report progress** after each batch and summarize the remaining obligations.

## Output

Per-axiom report (~200-400 tokens):
```markdown
## Axiom Elimination Progress
**Declaration** qualified axiom name
**Status** eliminated / open / unverified
**Strategy** library proof / composition / structural refactoring
**Evidence** build result, scoped assurance verdict and coverage
**Open obligation** statement and affected targets, if applicable
```

Final summary (~300-500 tokens):
```markdown
## Axiom Elimination Summary
**Verified eliminations** declarations and strategies
**Open obligations** declarations, including any using Admitted
**Compiled assumptions** measured before/after counts, or gaps in coverage
**Files changed** K
```

## Constraints

- Lemma search required before proving (MCP-first, script fallback)
- Compile each edit and audit each batch
- May NOT add new axioms while eliminating
- May NOT skip lemma search
- May NOT break dependent theorems
- Track comparable compiled assumption counts and report open obligations
- Follow Rocq 80-char line width convention

## Assumption Policy

The strict default reports every in-scope compiled assumption, including
admitted proofs and admitted generated obligations. A pinned approval binds
the assumption's exact qualified name, type fingerprint and declaring object
digest. For a proved lemma, use the underlying assumption identified by the
assurance report. See the [axiom-elimination reference](../skills/rocq/references/axiom-elimination.md#compiled-assumptions-and-policy)
for examples.

## Tools

**MCP-first:**
```
rocq_query("Print Assumptions theorem_name.")  # Advisory dependency investigation
rocq_query("Search ...")                        # Library search
rocq_start(file, theorem)                       # Proof session
rocq_check(body)                                # Execute tactics
rocq_step_multi(tactics=[...])                  # Test candidates
rocq_compile(source)                            # File validation
rocq_verify(proof, ...)                         # Sandboxed verification
```

**Scripts:**
```bash
# Run the pinned local assurance profile for the affected files and theorem targets.
$ROCQ_SCRIPTS/find_usages.sh           # Dependency analysis
$ROCQ_SCRIPTS/smart_search.sh          # Search fallback
```
