# Axiom Elimination

Reference for systematically eliminating custom axioms in Rocq proofs.

## Compiled Assumptions and Policy

The strict default reports all in-scope compiled assumptions, including
admitted proofs and admitted generated obligations. A pinned approval binds the
assumption's exact qualified name, type fingerprint and declaring object
digest. Use the assumption identified by the assurance report when creating
an approval for a dependency of a proved lemma.

These Stdlib 9.2.0 examples show the distinction.

| Proved lemma | Qualified assumption it depends on |
| --- | --- |
| `NNPP` | `Stdlib.Logic.Classical_Prop.classic` |
| `functional_extensionality` | `Stdlib.Logic.FunctionalExtensionality.functional_extensionality_dep` |

Eliminate or explicitly justify each assumption disallowed by the selected
policy.

## Verification

### Via MCP
```
rocq_query("Print Assumptions theorem_name.")
```

### Via Script
```bash
bash "$ROCQ_SCRIPTS/check_axioms.sh" FILE.v --manifest REQUEST --profile PROFILE --profile-sha256 PROFILE_SHA --run-id INVOCATION_ID
```

### Manual Check
```coq
Print Assumptions my_theorem.
(* Inspect the native assumption dependencies of my_theorem. *)
```

## Elimination Workflow

### Phase 1: Audit
1. Run the [local assurance profile](../../../lib/assurance/README.md) for the owned files and fully qualified theorem targets. Use `Print Assumptions` only to investigate dependency paths.
2. Collect every assumption that the selected policy reports
3. Build dependency graph

### Phase 2: Document Plan
```markdown
## Axiom Elimination Plan
**Compiled assumptions in scope** N
**Selected for elimination** M

1. **axiom_1** — library_search (exists in stdlib)
2. **axiom_2** — compositional (combine existing lemmas)
3. **axiom_3** — structural (needs helper lemma)
```

### Phase 3: Search Library
For each axiom, search for an existing proof:
```
rocq_query("Search (statement_of_axiom).")
rocq_query("SearchPattern (pattern_of_axiom).")
```

### Phase 4: Eliminate
For each axiom (in dependency order, bottom-up):

1. **Simple (library exists):**
   ```coq
   (* Before *)
   Axiom add_comm : forall n m, n + m = m + n.
   
   (* After *)
   Require Import Arith.
   (* Use Nat.add_comm directly *)
   ```

2. **Compositional (combine lemmas):**
   ```coq
   (* Before *)
   Axiom my_fact : forall n, P n -> Q n.
   
   (* After *)
   Lemma my_fact : forall n, P n -> Q n.
   Proof. intros. apply lemma1. apply lemma2. assumption. Qed.
   ```

3. **Structural (needs refactoring):**
   - Extract helper lemma
   - Restructure proof to avoid needing the axiom

When a proof is still missing, report the declaration as an open proof
obligation. A draft using `Admitted` still contributes a compiled assumption
under the strict policy.

## Handling Dependencies

Always eliminate bottom-up: if axiom B depends on axiom A, eliminate A first.

```
axiom A ← axiom B ← theorem C
          ↑
     eliminate first
```

## Progress Tracking

After each batch, compile the edits with `rocq_compile` and run the
[local assurance profile](../../../lib/assurance/README.md) for the affected
owned files and fully qualified theorem targets under the same policy.
Compare complete, bound reports for the same scope. Credit an elimination
when the refactoring and the report confirm the assumption is gone.
Record any new assumptions, open obligations and coverage gaps.

## Common Pitfalls

**Don't:**
- Add new axioms while eliminating old ones
- Skip the library search step
- Break dependent theorems
- Eliminate axioms that the user intentionally added

**Do:**
- Search exhaustively before manual proving
- Audit after each batch
- Track comparable compiled assumption counts and open obligations
- Ask before removing intentional axioms

## When to Keep Axioms

Rare but acceptable cases (require user approval):
- Axioms representing external system assumptions
- Axioms that are intentionally left abstract
- Axioms for performance (avoiding expensive computation)
