---
name: grill-me
description: Questioning before development. Use it before starting any development task, or when the user says "grill me", "question me" or asks to settle decisions before programming. It resolves in rounds what docs/drafts/diseno.md does not decide and ends in a mini-spec.
---

# Questioning before development

Goal: that you do not make decisions on your own. Before writing code, every decision the plan does not cover for this task is settled with the user.

## 1. Preparation (no questions yet)

1. Read `docs/drafts/diseno.md` and the parts that affect the task. If `docs/drafts/features/<task>.md` exists, read it too.
2. Read the existing code the task is going to touch.
3. Make an internal list of the decisions the task needs and discard **all those the plan already settles**. Never ask about something already decided; if you use it, cite it ("according to §7, …").

## 2. Rounds of questions

- Ask **3–5 questions per round**, from most to least important.
- Each question has:
  - the minimum context needed to understand it,
  - 2–3 options when there are any,
  - **your recommendation** and why, in one line.
- Prioritize what is expensive to change later: data model, interfaces between modules, file formats, public command names.
- After each round, incorporate the answers and generate the next one only with what is still open.

### How to treat the answers

- If the user says **"I don't know"**, do not turn it into your recommendation: propose how to settle it (a throwaway prototype, measuring, leaving it as an open decision).
- If an answer **contradicts the plan**, point it out and ask whether `docs/drafts/diseno.md` should be updated.
- What cannot be decided by talking (how it feels to use, how the TUI looks) is marked to be settled with a throwaway prototype.
- If you go past **4 rounds**, the task is too big: propose splitting it and doing one questioning per part.

## 3. Closing: mini-spec

When no relevant open decisions are left, write the mini-spec:

```markdown
# <Task name>

## Decisions made
- ...

## Acceptance criteria
- (each one checkable: measurable threshold, Given/When/Then scenario,
  automated test or verifiable checklist)

## Out of scope
- ...

## Open decisions
- <decision> → how and when it will be settled
```

- Small task: show the mini-spec in the conversation.
- Feature or something worth keeping: save it in `docs/drafts/features/<name>.md`.
- If any decision affects more than this task, propose the specific change in `docs/drafts/diseno.md` and apply it only if the user approves it.

An acceptance criterion that cannot be checked without argument is not finished: rewrite it.

Do not start programming until the user approves the mini-spec.
