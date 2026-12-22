# rattle-tools

A small helper for the prove loop of [Rattle](https://github.com/anthropics/rattle), as described in `rattle/skills/rattle/SKILL.md`. It uses only the Python standard library (3.10+) and does not modify the Rattle tree.

## Setup

Rattle's compiler and proofs are built by Bazel, so the crates you write live in a Bazel workspace that depends on Rattle. This repository keeps that workspace in `lab/`, which is ignored by git:

```sh
mkdir lab   # then create lab/MODULE.bazel, lab/.bazelrc and lab/.bazelversion, copied from rattle/rattle
```

`lab/MODULE.bazel` declares `bazel_dep(name = "rattle")` with `local_path_override(module_name = "rattle", path = "../../rattle/rattle")`, and registers the same Rust toolchain as Rattle, because a root module must register its own toolchain. Bazel only reads the Rattle tree.

## Usage

```sh
R=path/to/rattle-tools/rattle_tools.py   # wherever you cloned this repository

# Scaffold a crate (the five files of SKILL.md, read from the skill) inside the lab workspace
python3 $R new sift --dir lab                    # add --skill PATH to use another SKILL.md

# Iterate: run the crate's .dev target and list its open goals
python3 $R dev sift --root lab
python3 $R dev sift --root lab --only find --facts   # only functions starting with "find"; show what each goal may use

# Look up a message in references/errors.md
python3 $R explain "open \`returns\` after \`.filter(..).count()\`"
some_command 2>&1 | python3 $R explain -
python3 $R explain "..." --min-score 0.5   # stricter: default 0.3
```

## `dev` and `verify`

- `dev` is for iterating. It runs `.dev`, which checks the crate's contracts quickly and does not give a verdict.
- `verify` is the verdict. It runs `bazel build //PKG:NAME` and passes Bazel's exit code through. Only exit code 0 is a pass.

```sh
python3 $R verify sift --root lab   # Verdict: PASS (bazel build exit 0).
```

## JSON for agents

`dev`, `verify` and `explain` accept `--json`. Stdout then holds exactly one JSON object; human messages go to stderr.

- `dev --json`: `{"target", "verdict": false, "comparable", "open": [{"id", "function", "goal", "facts", "file", "line", "hint"}], "closed", "new", "still_open", "log"}`. `id` is `function::goal`. `verdict` is always `false` because `.dev` gives no verdict. `comparable` is `false` when an error has no goal, in which case `closed`, `new` and `still_open` are empty.
- `verify --json`: `{"target", "verdict", "exit_code", "log"}`.
- `explain --json`: a list of `{"seen", "cause", "write", "score"}`.

If `dev` cannot run Bazel at all, `--json` prints `{"target", "verdict": false, "error", "exit_code", "log"}` and exits with 2.

## What `dev` does

- Runs `bazel run //PKG:NAME.dev` (`-- --only PREFIX` when `--only` is given).
- Prints each error from antt with its open goals, and a hint from `errors.md` when a row matches.
- Compares with the last comparable run of the same target: goals closed, new, and still open. Goals are identified as `function::goal`, not by line number, so edits that move lines do not confuse the comparison.
- Stores the full log in `~/.cache/rattle-tools/`.
- If an error has no goal, the run is not comparable: a goal can disappear because checking stopped early, so nothing is reported as closed and the state is not saved.

`.dev` **gives no verdict**. The tool says so: the verdict is `bazel build` exiting with 0.

Exit codes of `dev`: `0` no open goals, `1` open goals or errors, `2` Bazel failed before any check ran (the last lines of its output are printed).

## Tests

```sh
cd rattle-tools
python3 -m unittest -v test_rattle_tools.py
```

The fixtures in `fixtures/` are real Bazel output, captured from a crate in the lab workspace:

| File | Content |
|---|---|
| `dev_sift_before.txt` | one open goal, `find::returns-clause-miss` |
| `dev_sift_after.txt` | the same crate after answering that goal; the trial passes |
| `dev_sift_parse_error.txt` | an error with no goal (a misplaced `from` line) |
| `dev_passing.txt` | a crate that passes its trial |

The tests check that answering the goal moves it from open to closed. If the antt output format changes, recapture the fixtures first.

## Limitations

- `explain` scores each row by the share of the message's words it contains (0 to 1), shows at most three rows, and shows none when the best row is below `--min-score` (default 0.3). Word overlap is still only a guess, so check a hint before you apply it.
- `new` reads its templates from the "A whole crate" section of SKILL.md. If that section changes shape, `new` fails with a message that names what is missing; it never falls back to copies.

## Reproducibility

- The fixtures were captured against Rattle commit `3237c1496bb7566637d2bacf51c67d8c984d4e56` (`git -C rattle/rattle rev-parse HEAD`), with Python 3.10.12 and Bazel 9.3.1.
- The fixtures contain no absolute paths, so the tests do not depend on where the repository is checked out.

## Using it with Claude Code

Add this to the `CLAUDE.md` of a Rattle project:

```markdown
## Rattle proofs

- Iterate with `python3 <path>/rattle_tools.py dev <crate> --root <workspace> --json`. Work through `open`, using `facts` and `hint`.
- The only verdict is `python3 <path>/rattle_tools.py verify <crate> --root <workspace>`. Trust its exit code, not `dev`.
- Never weaken a contract or a `requires`, and never add `proved = False`, `unproved` or `axioms`, unless the user asks. If a claim cannot be proved, say which goal is still open and why.
```

## License and attribution

Apache-2.0, see [LICENSE](LICENSE). The templates and hints are based on `skills/rattle` from https://github.com/anthropics/rattle (Apache-2.0, Copyright 2026 Anthropic PBC). See [NOTICE](NOTICE).
