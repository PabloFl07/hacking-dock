---
name: verify-task
description: Verify a finished task against the acceptance criteria of its mini-spec and classify the failures. Use it when finishing any development task, before closing it, or when the user asks to check whether something is finished.
---

# Verify a task

## 1. Automatic checks

Run them and show the result:

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest
uv run pre-commit run --all-files
```

If any of them fails, the task is not finished.

## 2. Acceptance criteria

Find the mini-spec (`docs/drafts/features/<name>.md` or the one in the conversation). For **each** criterion:

| Criterion | How it was checked | Result |
|---|---|---|
| ... | specific test / command run / code review | ✅ / ❌ |

- Really check it: run the test or the command, do not assume it is met from reading the code.
- Also review the architecture rules in `CLAUDE.md` (core without typer/textual, cli/tui without logic, podman only through its module) and the style (no f-strings or ternaries).

## 3. Assumptions

List **every assumption** you had to make during development that was not in the mini-spec or in `docs/drafts/diseno.md`. Each one points to something unplanned.

## 4. Classification of failures and assumptions

| Type | What it means | Action |
|---|---|---|
| **Missing** | It was not specified | Add it to the mini-spec (and to the plan if it affects more) |
| **Ambiguous** | It allows several interpretations | Make it precise in the mini-spec |
| **Contradictory** | Two parts of the plan clash | Ask the user to decide and unify |
| **AI error** | It was clear and was not followed | Fix the code |

If the failure is in the mini-spec or the plan, **the document is corrected first and then the code**, and only with the user's approval.

## 5. Final report

End with:
- Table of criteria with their result.
- Classified assumptions.
- Proposed changes to `docs/drafts/diseno.md` or to the mini-spec, if any.
- Verdict: **finished** / **pending** <whatever is missing>.
