---
name: write-tests
description: Write or review the project's tests with the Case/Affects/How format and the right level of the pyramid. Use it whenever you are going to create, modify or review tests, or when the user asks for tests for a task.
---

# Write tests

## 1. Choose the level

Each test goes at the **lowest level able to detect its Case**:

| Level | When | What is simulated | Location |
|---|---|---|---|
| Unit | The failure is in the logic of a unit | **Everything external**: the module that wraps `podman`/`subprocess`, clock, randomness. Files go in `tmp_path` | `tests/unit/` |
| Integration | The failure only appears when our own modules talk to each other | **Only infrastructure** (podman, disk, network). Our own code is never simulated | `tests/integration/` |
| System | The failure only appears when going through a complete flow | Nothing. Uses real Podman → mark `@pytest.mark.podman` | `tests/system/` |
| Acceptance | Checking an acceptance criterion of the mini-spec | Nothing | `tests/acceptance/` |

A failure that can be detected lower down is not tested higher up. Most tests should be unit tests.

## 2. Mandatory format

Each test has this docstring:

```python
def test_create_rejects_engagement_without_authorization():
    """An engagement is not created if the authorization data is missing.

    Case: the CLI starts a container without a recorded authorization.
    Affects: core.engagement.create
    How: engagement.yaml without the `authorization` block; create is called and
        MissingAuthorizationError is expected without any call to podman.
    """
```

- **First line:** behavior observable from outside, in one sentence. It does not describe the implementation.
- **Case:** the plausible failure it detects. It is the most important field.
- **Affects:** modules or functions covered (not lines).
- **How:** input data and steps of the scenario.

If you cannot write a **realistic Case**, the test is not needed: do not write it.

## 3. Rules

- **Deterministic:** fix dates, randomness and identifiers (simulate the clock).
- **Independent:** no test depends on another. Use `tmp_path` for any file.
- **One test = one behavior.**
- **Minimal data** in unit tests; realistic in system and acceptance tests.
- **Always fictitious data:** documentation IPs (`192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`), `example.com` or `.test` domains, made-up names. Never data from a real engagement.
- Unit tests **never** run `podman`. Only those of `process` launch processes, short ones and with the Python interpreter itself.
- Same style as the rest of the code: no f-strings and no ternaries.
- Parametrized cases (`pytest.mark.parametrize`): one docstring for the whole set, with one line per field.

## 4. Reviewing existing tests

When reviewing, apply this table and propose the changes:

| Sign | Diagnosis | Action |
|---|---|---|
| A realistic Case cannot be written | It detects no plausible failure | Delete |
| Same Case and same Affects in two tests | Duplicates | Merge or parametrize |
| Same How with a different Case | May be valid | Review |
| Affects too broad | Imprecise | Split or narrow down |
| "Unit" test that touches the disk outside `tmp_path`, the network or podman | It is not a unit test | Simulate or move to integration |
| Integration test that simulates our own modules | It does not test the integration | Use the real modules |

## 5. When finished

Run `uv run pytest` and `uv run ruff check tests/` and show the result.
