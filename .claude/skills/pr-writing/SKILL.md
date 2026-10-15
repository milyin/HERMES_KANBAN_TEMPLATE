---
name: pr-writing
description: Rules for writing PR descriptions, issue bodies, review comments and commit messages so a stranger can follow them. Load before drafting or editing any of those, and before posting with `gh pr create`, `gh issue create`, `gh pr comment` or `git commit`.
---

# Writing PRs, issues, comments and commit messages

Applies to every PR description, issue body, review comment and commit message
written in this workspace.

**Why:** the reader is not the person who just had the design conversation with
you. It is usually someone with surface knowledge of the area and no time to
investigate. Everything that only resolves from inside the writer's head — a
pronoun whose antecedent the writer can see, a term defined three sections ago,
a justification for behaviour nobody questioned — silently costs the reader the
point being made. Every rule below was earned by a specific complaint, not
taken from a style guide.

## Procedure

**Nothing is posted or committed until steps 2 to 4 have run on the text being
posted.** That applies to an edit as much as to a first draft: a two-word fix
can strand a definition, and several fixes in this workspace introduced worse
defects than the ones they repaired.

1. Write the text.
2. Reread it once as a stranger, top to bottom, in order, against the rules
   below. Most of these failures are invisible when rereading only the part
   just edited.
3. Run the two mechanical passes in *Passes that must not be done by feel*.
4. Fix what they found, then **run step 3 again on the fixed text.** A repair
   that replaces one undefined term with another is the single most common
   failure here; the second run is what catches it.

Only then post. If a reviewer's comment prompted the edit, answer the comment
from the reread rather than from memory of what was written.

## Passes that must not be done by feel

Rules applied by feel fire only where a problem is already suspected, so they
catch what was previously complained about and miss the rest — a word stared at
all day stops reading as jargon. Both passes below take seconds and are the only
versions of rules 4, 5, 16 and 17 that catch what the writer does not already
know is wrong.

**Pass A — every term is introduced before it is used.** List every identifier,
file name, flag, proper noun **and every ordinary word the text uses as a term
of art**, and check each is introduced where it first appears.

The second half is the half that gets skipped. *Wire value*, *row*, *part*,
*recipe*, *job*, *site* are all common English words carrying precise local
meanings, and none of them looks like jargon on the page. Enumerate what the
text *uses as a term*, not what *looks technical*.

**Pass B — definitions form a DAG.** Where the text defines several terms, check
that no definition uses a term defined later, and that none is defined in terms
of itself. Two real failures this catches, neither visible on a reread: *Row*
defined as "one **recipe** for one crossing" while *recipe* was never defined,
and a *Direction* entry citing a pairing introduced two entries below it.

For a vocabulary of more than three terms, script it — compare each term's first
use against its definition position — rather than eyeballing the order.

## Clarity

1. **Every pronoun has exactly one possible referent.** If two nouns precede an
   *it*, *this*, *that* or *which*, repeat the noun. (Broke on: "the pipeline
   leaves **it** off", "**which** is where it matters".)
2. **Name the actor in every clause about behaviour.** No "it reaches this job",
   no "is defaulted to on" — say what does the thing.
3. **Contrast things in the same terms.** Two conditions, or two status codes,
   never one of each: "a 404 and an unreachable server" reads as one thing said
   twice.
4. **Introduce an identifier's kind, not only its name.** What is it an input
   of; is it a branch, a tag, a number. A flag belongs to a named command.
5. **Define jargon on first use, in one clause** — "Single Abstract Method (SAM)
   interface", "boxes (allocates a heap wrapper)". Covers generic parameters,
   generated helper names, bare issue numbers and project jargon.
   **Exception: never explain Rust concepts.** The audience across this
   workspace is Rust developers, including in the JVM-facing repositories, whose
   readers are maintainers rather than newcomers. Write `crate`, `crates.io`,
   `cargo install`, `TOML`, `Cargo.lock` bare. The expansion runs one way only:
   JVM, project-internal and generated names get defined, Rust vocabulary does
   not.
6. **When several components are mentioned, state how they relate.** Which
   calls which, which contains which, which runs first. Give the shape once, up
   front, rather than leaving the reader to rebuild it from scattered mentions —
   reconstructing a topology is work the writer skipped. This is part of
   providing context, not an optional diagram.

## Level

7. **Explain the decision and its consequence, not the mechanism.** Status
   codes, exit codes and message strings are noise unless the reader must
   recognise them on screen.
8. **Do not justify what the reader already expects.** Explain the surprising
   part only. A check that fails when it fails needs no defence.
9. **Prefer compactness.** If a detail can be stated accurately in common terms,
   do not unfold the mechanism behind it. "It installs a Rust helper from
   crates.io before it can run `gh`" carries the point; the import chain that
   causes it belongs in the issue, not in every place that mentions it. Unfold
   only when the reader has to act on the specifics.
10. **Do not narrate the development history.** The reader needs the change as
    it stands, not the path to it: no earlier revisions, no approach tried and
    reverted, no note about what a previous draft claimed. Where a rejected
    alternative genuinely matters, state it as a present design decision — "this
    is not worked around here, because…" — not as a story about what happened.

## Length and structure

11. **One idea per sentence.** If clauses joined by *since* or *because* both
    carry content, split them.
12. **Match the size of an illustration to the thing it illustrates.** An
    example of a term is a noun phrase, not a paragraph.
13. **A forward reference must resolve before the reader meets anything
    mistakable for its target.** Broke on: "two further checks" followed by a
    bolded paragraph that is not a check.
14. **After restructuring, reread from the top.** A rewritten section can orphan
    a definition a later section still depends on.
15. **Cut a sentence that restates the one before it.** "There are two of them —
    there will only ever be two" following a definition that already listed both
    adds nothing. Such sentences usually arrive by being carried over from a
    document where they argued something; in the new one they argue nothing.

## Defining terms

16. **One concept, one word — and one word, one concept.** Both directions
    fail. Two names for one thing (a type called `Assembly` whose own docs call
    it a *job*) makes a reader hunt for a distinction that is not there. One
    name for two things is worse, because it hides: *construct* meant both
    "assemble from parts" and "assemble from wire values", and the ambiguity sat
    in shipped doc comments until a reader named it.
17. **A definition may not use a term the text has not defined yet**, and may
    not be defined in terms of itself. Pass B is how this is checked, not
    memory.
18. **Precision beats tidiness in a definition.** "A wire value is not a Rust
    value" is clean and false — `*mut c_char` and `jlong` are Rust types. The
    true version is longer: a wire value *is* a Rust value, one whose type has
    an exact counterpart in the target language's FFI. Take the longer true one.
19. **Anchor an abstract definition in a concrete instance.** "One smaller value
    that a larger one is built from" left a reader asking what *value* meant and
    why values have sizes. "If a source struct `Sample` holds a `KeyExpr` and a
    `ZBytes`, those two are its parts" does not.
20. **Mark examples as examples.** A bare colon-list reads as a
    definition-by-enumeration. "For example" plus a repeated *or* costs four
    words and removes the ambiguity — unless the list really is exhaustive, in
    which case say that.
21. **Give the vocabulary its own section** when a document defines more than
    about four terms, ordered so each depends only on those above it. Scattered
    definitions cannot be checked and are re-found by search.
