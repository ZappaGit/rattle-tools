"""Helpers for the Rattle prove loop described in rattle/skills/rattle/SKILL.md.

Subcommands:
  dev TARGET [--only PREFIX] [--facts]   run `bazel run //PKG:NAME.dev`, list open goals, diff against last run
  explain MESSAGE | -                    match a message against the table in references/errors.md
  verify TARGET [--root DIR]             `bazel build` of the crate; its exit code is the only verdict
  new NAME [--dir PATH]                  scaffold a crate with the five files from SKILL.md

`.dev` gives no verdict. Only `bazel build` does, so this tool never reports a pass as proof.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

ERROR_PREFIX = "error: "
FOUND_RE = re.compile(r"^found \d+ errors?$")
LOCATION_RE = re.compile(r"^\s*--> (.+?):(\d+):\d+$")
GOAL_RE = re.compile(r"^\s+goal (\S+), line (\d+) : (.*)$")
BACKTICK_RE = re.compile(r"`([^`]+)`")
NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
ERRORS_MD = Path(__file__).resolve().parent.parent / "rattle" / "skills" / "rattle" / "references" / "errors.md"
TAIL_LINES = 25
MIN_WORD = 4
MAX_HINTS = 3
PASS_MARK = "passes its trial"


@dataclass
class Goal:
    name: str
    line: int
    statement: str


@dataclass
class Problem:
    message: str
    location: str | None = None
    goals: list[Goal] = field(default_factory=list)
    body: list[str] = field(default_factory=list)


@dataclass
class Match:
    seen: str
    cause: str
    write: str
    score: int


def parse_problems(text: str) -> list[Problem]:
    """Splits antt's `error:` blocks into problems, each with its open goals."""
    problems: list[Problem] = []
    current: Problem | None = None
    for line in text.splitlines():
        if line.startswith(ERROR_PREFIX):
            current = Problem(message=line[len(ERROR_PREFIX):])
            problems.append(current)
        elif FOUND_RE.match(line):
            current = None
        elif current is not None:
            _absorb(current, line)
    return problems


def _absorb(problem: Problem, line: str) -> None:
    problem.body.append(line)
    location = LOCATION_RE.match(line)
    if location and problem.location is None:
        problem.location = f"{location.group(1)}:{location.group(2)}"
    goal = GOAL_RE.match(line)
    if goal:
        problem.goals.append(Goal(goal.group(1), int(goal.group(2)), goal.group(3).strip()))


def passed_trial(text: str) -> bool:
    return any(PASS_MARK in line for line in text.splitlines())


def subject_of(problem: Problem) -> str:
    named = BACKTICK_RE.search(problem.message)
    return named.group(1) if named else problem.message


def goal_keys(problems: list[Problem]) -> dict[str, str]:
    """Maps `function::goal` to its statement. Keys avoid line numbers, which move as code is edited."""
    return {
        f"{subject_of(problem)}::{goal.name}": goal.statement
        for problem in problems
        for goal in problem.goals
    }


def comparable(problems: list[Problem]) -> bool:
    """A run is comparable only if every error names its goals. Otherwise a goal may have vanished
    because checking stopped early, not because it was proved."""
    return all(problem.goals for problem in problems)


def diff_goals(previous: dict[str, str], current: dict[str, str]) -> tuple[list[str], list[str], list[str]]:
    closed = sorted(set(previous) - set(current))
    new = sorted(set(current) - set(previous))
    still_open = sorted(set(current) & set(previous))
    return closed, new, still_open


def rule_label(target: str) -> str:
    """`lab/sift`, `//lab/sift` and `//lab/sift:sift.dev` all name the rule `//lab/sift:sift`."""
    if target.startswith("//"):
        package, _, rule = target[2:].partition(":")
        rule = rule or package.rsplit("/", 1)[-1]
    else:
        package = target.strip("/")
        rule = package.rsplit("/", 1)[-1]
    return f"//{package}:{rule.removesuffix('.dev')}"


def dev_label(target: str) -> str:
    """`lab/sift` and `//lab/sift:sift` both name `//lab/sift:sift.dev`."""
    return f"{rule_label(target)}.dev"


def verify_command(target: str) -> list[str]:
    return ["bazel", "build", rule_label(target)]


def verify_summary(target: str, exit_code: int, log: str) -> dict:
    """The verdict is Bazel's own: `bazel build` exiting with 0 is the only pass."""
    return {"target": target, "verdict": exit_code == 0, "exit_code": exit_code, "log": log}


def find_workspace(start: Path) -> Path:
    for folder in [start, *start.parents]:
        if (folder / "MODULE.bazel").is_file():
            return folder
    raise SystemExit(f"No MODULE.bazel above {start}. Run from inside the Bazel workspace or pass --root.")


def _words(text: str) -> set[str]:
    return {word for word in re.findall(r"[a-z][a-z\-]*", text.lower()) if len(word) >= MIN_WORD}


def _table_rows(markdown: str) -> list[list[str]]:
    rows = []
    for line in markdown.splitlines():
        if not line.startswith("| ") or line.startswith("|---") or line.startswith("| Seen"):
            continue
        cells = line.replace("\\|", "\x00").strip().strip("|").split("|")
        if len(cells) == 3:
            rows.append([cell.strip().replace("\x00", "|") for cell in cells])
    return rows


def explain(message: str, markdown: str) -> list[Match]:
    """Ranks the rows of errors.md by how many words they share with the message."""
    query = _words(message)
    scored = []
    for seen, cause, write in _table_rows(markdown):
        score = len(query & _words(seen))
        if score >= min(2, len(query)) and score > 0:
            scored.append(Match(seen, cause, write, score))
    return sorted(scored, key=lambda match: -match.score)[:MAX_HINTS]


def summary_lines(problems: list[Problem], facts: bool, errors_md: str) -> list[str]:
    lines: list[str] = []
    for problem in problems:
        where = f"  ({problem.location})" if problem.location else ""
        lines.append(f"error: {problem.message}{where}")
        if facts:
            lines.extend(f"    {line}" for line in problem.body if line.strip())
        for goal in problem.goals:
            lines.append(f"  goal {goal.name}, line {goal.line}:")
            lines.append(f"    {goal.statement}")
        if problem.goals:
            lines.extend(_hint_lines(problem.message, errors_md))
    return lines


def _hint_lines(message: str, errors_md: str) -> list[str]:
    matches = explain(message, errors_md)
    if not matches:
        return []
    best = matches[0]
    return [f"  hint (errors.md): {best.write}"]


def diff_lines(closed: list[str], new: list[str], still_open: list[str], had_state: bool) -> list[str]:
    if not had_state:
        return ["First run for this target: nothing to compare against."]
    return [f"Since last run: {len(closed)} closed, {len(new)} new, {len(still_open)} still open."]


def load_state(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("open", {})


def save_state(path: Path, open_goals: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"open": open_goals}, ensure_ascii=False, indent=2), encoding="utf-8")


def state_dir() -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return base / "rattle-tools"


def _state_name(label: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", label).strip("_")


def _comparison(state_file: Path, problems: list[Problem]) -> list[str]:
    """Compares with the last comparable run. A run that isn't comparable neither reports nor saves."""
    if not comparable(problems):
        return ["Diff skipped: an error has no goal, so a missing goal proves nothing. Fix that error and rerun."]
    had_state = state_file.is_file()
    previous = load_state(state_file)
    current = goal_keys(problems)
    closed, new, still_open = diff_goals(previous, current)
    save_state(state_file, current)
    return diff_lines(closed, new, still_open, had_state)


def _workspace(args: argparse.Namespace) -> Path:
    return find_workspace(Path(args.root).resolve() if args.root else Path.cwd().resolve())


def _crate_args(args: argparse.Namespace) -> str:
    """The arguments that name the crate again, for a command to copy."""
    return f"{args.target} --root {args.root}" if args.root else args.target


def run_verify(args: argparse.Namespace) -> int:
    label = rule_label(args.target)
    result = subprocess.run(verify_command(args.target), cwd=_workspace(args), capture_output=True, text=True, check=False)
    output = result.stdout + result.stderr
    log_file = state_dir() / f"{_state_name(label)}.build.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log_file.write_text(output, encoding="utf-8")
    summary = verify_summary(args.target, result.returncode, str(log_file))
    if not summary["verdict"]:
        print("\n".join(output.splitlines()[-TAIL_LINES:]))
    print(f"Verdict: {'PASS' if summary['verdict'] else 'FAIL'} (bazel build exit {summary['exit_code']}).")
    print(f"Full log: {log_file}")
    return summary["exit_code"]


def run_dev(args: argparse.Namespace) -> int:
    workspace = _workspace(args)
    label = dev_label(args.target)
    command = ["bazel", "run", label]
    if args.only:
        command += ["--", "--only", args.only]
    result = subprocess.run(command, cwd=workspace, capture_output=True, text=True, check=False)
    output = result.stdout + result.stderr
    problems = parse_problems(output)
    if not problems and not passed_trial(output):
        print("\n".join(output.splitlines()[-TAIL_LINES:]))
        print(f"`bazel run {label}` ended without a trial result (exit {result.returncode}). Output above.")
        return 2

    state_file = state_dir() / f"{_state_name(label)}.json"
    log_file = state_file.with_suffix(".last.log")
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log_file.write_text(output, encoding="utf-8")

    for line in summary_lines(problems, args.facts, ERRORS_MD.read_text(encoding="utf-8")):
        print(line)
    for line in _comparison(state_file, problems):
        print(line)
    print(f"Full log: {log_file}")
    if not problems:
        print(f"Sin metas abiertas en .dev. Veredicto: ejecuta `rattle_tools.py verify {_crate_args(args)}`")
        return 0
    print("`.dev` gives no verdict. Run `bazel build` when the goals are answered.")
    return 1


def scaffold(name: str, target: Path) -> None:
    if not NAME_RE.match(name):
        raise ValueError(f"'{name}' must be lowercase letters, digits and underscores, starting with a letter")
    if target.exists():
        raise FileExistsError(f"{target} already exists")
    for relative, text in TEMPLATES.items():
        path = target / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text.replace("{name}", name), encoding="utf-8")


def run_new(args: argparse.Namespace) -> int:
    target = Path(args.dir) / args.name if args.dir else Path.cwd() / args.name
    scaffold(args.name, target)
    print(f"Created {target}. Next: cd to the workspace and run `python3 rattle-tools/rattle_tools.py dev {args.name}`.")
    return 0


def run_explain(args: argparse.Namespace) -> int:
    message = sys.stdin.read() if args.message == "-" else args.message
    matches = explain(message, ERRORS_MD.read_text(encoding="utf-8"))
    if not matches:
        print("No row in errors.md shares words with that message. Search the page by a few plain words.")
        return 1
    for match in matches:
        print(f"Seen:  {match.seen}\nCause: {match.cause}\nWrite: {match.write}\n")
    return 0


IMPORTS = """from Prim.Native.Nat use suc, zero
from RattleGenerated.Prelude use
    Bool, Err, List, None, Ok, Option, Result, Some, [], bit_and, bit_or, bit_xor, cond, drop, eqb, false,
    inl, inr, leb, length, ltb, max, min, not, pos, refl, take, true, ℕ, ℤ, ⊤, ◌%◌, ◌&&◌, ◌*◌, ◌*ℤ◌, ◌++◌,
    ◌+◌, ◌+ℤ◌, ◌-◌, ◌-ℤ◌, ◌/◌, ◌<◌, ◌<ℤ◌, ◌>◌, ◌^◌, ◌||◌, ◌↔◌, ◌∷◌, ◌≡◌, ◌≢◌, ◌≤◌, ◌≤ℤ◌, ◌≥◌, ◌⊎◌
from Rattle.core.specs.Lemmas.Unsafe.Elements use
    at_back, at_bound, at_front, at_set, at_set_other, at_set_same, at_take, drop_next, has_some,
    swap_permutes, take_next
from native.List use
    elements, get_elem?, get_elem?-eq-get_or, get_elem?-eq-none, get_or, lengths, replicate, set
from std.List use Perm, append-nil, append_assoc, map, reverse
use std.List.Perm
from std.Path use ap, subst, sym, ◌∙◌
"""

TEMPLATES = {
    "BUILD.bazel": 'load("@rattle//bazel:rules.bzl", "rattle_library")\n\n'
    'rattle_library(name = "{name}", deps = ["@rattle//library/std"])\n',
    "src/lib.rt": """#![targets("x86_64-linux")]

ghost { from native.List use get_elem? as item_at };

#[total]
pub fn small(items: &[u32], limit: u32) -> Vec<u32>
    ensures { result ≡ specs.below limit items.now }
{
    let mut kept = Vec::new();
    for &x in items {
        if x < limit {
            kept.push(x);
        }
    }
    kept
}

#[total]
pub fn find(items: &[u32], key: u32) -> Option<usize>
    ensures hit { (i : ℕ) → result ≡ Some i → item_at items.now i ≡ Some key }
    ensures miss { result ≡ None → (i : ℕ) → item_at items.now i ≢ Some key }
{
    let mut i = 0;
    while i < items.len() {
        if items[i] == key {
            return Some(i);
        }
        i += 1;
    }
    None
}
""",
    "specs/Lib.antt": "-- the imports above\n\n" + IMPORTS + """
abbrev pub below : ℕ → List ℕ → List ℕ
below _ [] = []
below limit (x ∷ rest) = cond (ltb x limit) [ x ] [] ++ below limit rest
""",
    "proofs/Invariants.antt": """from RattleGenerated.Prelude use ThisTarget
mod invariants ⦃this_target : ThisTarget⦄ where

from Rattle.{name}.crate.given use find-given, small-given
from Rattle.{name}.specs use below
""" + IMPORTS + """
abbrev pub small {𝓁} : small-given {𝓁, _}
small = record {
  loop-x = λ now. now.kept ++ below now.limit now.x-iterator ≡ below now.limit now.items.now;
}

abbrev pub find {𝓁} : find-given {𝓁, _}
find = record {
  loop-i = λ now. (j : ℕ) → j < now.i → get_elem? now.items.now j ≢ Some now.key;
  loop-i-measure = λ now. length now.items - now.i;
}
""",
    "proofs/Lib.antt": """from RattleGenerated.Prelude use ThisTarget
mod proofs ⦃this_target : ThisTarget⦄ where

from Rattle.core.specs.Lemmas.Auto use auto
""" + IMPORTS + """
pub ruleset default_tactic = (auto, append-nil, append_assoc)
""",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rattle_tools", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)

    dev = commands.add_parser("dev", help="run a crate's .dev target and list open goals")
    dev.add_argument("target", help="lab/sift or //lab/sift:sift")
    dev.add_argument("--only", help="check only functions whose names start with PREFIX")
    dev.add_argument("--facts", action="store_true", help="also print what each goal may use")
    dev.add_argument("--root", help="Bazel workspace (default: nearest MODULE.bazel above the current folder)")
    dev.set_defaults(func=run_dev)

    verify = commands.add_parser("verify", help="the verdict: bazel build of the crate, exit code passed through")
    verify.add_argument("target", help="lab/sift or //lab/sift:sift")
    verify.add_argument("--root", help="Bazel workspace (default: nearest MODULE.bazel above the current folder)")
    verify.set_defaults(func=run_verify)

    explain_cmd = commands.add_parser("explain", help="match a message against references/errors.md")
    explain_cmd.add_argument("message", help="the message text, or - to read stdin")
    explain_cmd.set_defaults(func=run_explain)

    new = commands.add_parser("new", help="scaffold a crate with the five files from SKILL.md")
    new.add_argument("name", help="crate name, e.g. sift")
    new.add_argument("--dir", help="parent folder (default: current folder)")
    new.set_defaults(func=run_new)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
