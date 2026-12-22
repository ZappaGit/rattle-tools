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
SNIPPET_RE = re.compile(r"^\d*\s*\|")
NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
ERRORS_MD = Path(__file__).resolve().parent.parent / "rattle" / "skills" / "rattle" / "references" / "errors.md"
SKILL_MD = Path(__file__).resolve().parent.parent / "rattle" / "skills" / "rattle" / "SKILL.md"
TAIL_LINES = 25
MIN_WORD = 4
MAX_HINTS = 3
MIN_SCORE = 0.3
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
    score: float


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


def explain(message: str, markdown: str, min_score: float = MIN_SCORE) -> list[Match]:
    """Ranks the rows of errors.md by the share of the message's words that they contain (0 to 1).

    Returns at most MAX_HINTS rows, and nothing at all unless the best row reaches min_score.
    """
    query = _words(message)
    if not query:
        return []
    scored = []
    for seen, cause, write in _table_rows(markdown):
        score = round(len(query & _words(seen)) / len(query), 2)
        if score > 0:
            scored.append(Match(seen, cause, write, score))
    ranked = sorted(scored, key=lambda match: -match.score)
    if not ranked or ranked[0].score < min_score:
        return []
    return [match for match in ranked if match.score >= min_score][:MAX_HINTS]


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


def _best_write(message: str, errors_md: str) -> str | None:
    matches = explain(message, errors_md)
    return matches[0].write if matches else None


def _hint_lines(message: str, errors_md: str) -> list[str]:
    write = _best_write(message, errors_md)
    return [f"  hint (errors.md): {write}"] if write else []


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


@dataclass
class Comparison:
    comparable: bool
    had_state: bool
    closed: list[str]
    new: list[str]
    still_open: list[str]


def compare_runs(state_file: Path, problems: list[Problem]) -> Comparison:
    """Compares with the last comparable run. A run that isn't comparable neither reports nor saves."""
    if not comparable(problems):
        return Comparison(False, state_file.is_file(), [], [], [])
    had_state = state_file.is_file()
    previous = load_state(state_file)
    current = goal_keys(problems)
    closed, new, still_open = diff_goals(previous, current)
    save_state(state_file, current)
    return Comparison(True, had_state, closed, new, still_open)


def comparison_lines(comparison: Comparison) -> list[str]:
    if not comparison.comparable:
        return ["Diff skipped: an error has no goal, so a missing goal proves nothing. Fix that error and rerun."]
    return diff_lines(comparison.closed, comparison.new, comparison.still_open, comparison.had_state)


def facts_of(problem: Problem) -> list[str]:
    """Best effort: the lines between the error header and its first goal, without the source snippet."""
    facts = []
    for line in problem.body:
        if GOAL_RE.match(line):
            break
        stripped = line.strip()
        if stripped and not stripped.startswith("-->") and not SNIPPET_RE.match(stripped):
            facts.append(stripped)
    return facts


def dev_payload(target: str, problems: list[Problem], comparison: Comparison, log: str, errors_md: str) -> dict:
    """The JSON that `dev --json` prints. `.dev` never gives a verdict, so `verdict` is always false."""
    open_goals = [
        {
            "id": f"{subject_of(problem)}::{goal.name}",
            "function": subject_of(problem),
            "goal": goal.name,
            "facts": facts_of(problem),
            "file": problem.location.rsplit(":", 1)[0] if problem.location else None,
            "line": goal.line,
            "hint": _best_write(problem.message, errors_md),
        }
        for problem in problems
        for goal in problem.goals
    ]
    return {
        "target": target,
        "verdict": False,
        "comparable": comparison.comparable,
        "open": open_goals,
        "closed": comparison.closed,
        "new": comparison.new,
        "still_open": comparison.still_open,
        "log": log,
    }


def explain_payload(matches: list[Match]) -> list[dict]:
    return [{"seen": m.seen, "cause": m.cause, "write": m.write, "score": m.score} for m in matches]


def say(as_json: bool, text: str) -> None:
    """Human messages go to stderr when stdout must hold only JSON."""
    print(text, file=sys.stderr if as_json else sys.stdout)


def emit_json(payload: object) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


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
    if args.json:
        emit_json(summary)
        return summary["exit_code"]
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
    state_file = state_dir() / f"{_state_name(label)}.json"
    log_file = state_file.with_suffix(".last.log")
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log_file.write_text(output, encoding="utf-8")
    if not problems and not passed_trial(output):
        return _dev_failed_to_run(args, label, output, result.returncode, str(log_file))

    errors_md = ERRORS_MD.read_text(encoding="utf-8")
    comparison = compare_runs(state_file, problems)
    if args.json:
        emit_json(dev_payload(args.target, problems, comparison, str(log_file), errors_md))
    else:
        for line in summary_lines(problems, args.facts, errors_md):
            print(line)
        for line in comparison_lines(comparison):
            print(line)
        print(f"Full log: {log_file}")
    if not problems:
        say(args.json, f"Sin metas abiertas en .dev. Veredicto: ejecuta `rattle_tools.py verify {_crate_args(args)}`")
        return 0
    say(args.json, "`.dev` gives no verdict. Run `bazel build` when the goals are answered.")
    return 1


def _dev_failed_to_run(args: argparse.Namespace, label: str, output: str, exit_code: int, log: str) -> int:
    tail = "\n".join(output.splitlines()[-TAIL_LINES:])
    message = f"`bazel run {label}` ended without a trial result (exit {exit_code}). Output above."
    if args.json:
        print(tail, file=sys.stderr)
        emit_json({"target": args.target, "verdict": False, "error": message, "exit_code": exit_code, "log": log})
    else:
        print(tail)
        print(message)
    return 2


class SkillError(Exception):
    """The skill file does not have the section or the file blocks that the templates need."""


WHOLE_CRATE_HEADING = "## A whole crate"
IMPORTS_MARKER = "from Prim.Native.Nat use"
IMPORTS_PLACEHOLDER = "-- the imports above"
CRATE_FILES = ["BUILD.bazel", "src/lib.rt", "specs/Lib.antt", "proofs/Lib.antt", "proofs/Invariants.antt"]
FILE_MARKER_RE = re.compile(r"^`([\w./-]+)`", re.MULTILINE)
FENCE_RE = re.compile(r"```[a-z]*\n(.*?)```", re.DOTALL)


def _whole_crate_section(skill: str) -> str:
    start = skill.find(WHOLE_CRATE_HEADING)
    if start < 0:
        raise SkillError(f"No '{WHOLE_CRATE_HEADING}' section in the skill file.")
    end = skill.find("\n## ", start + len(WHOLE_CRATE_HEADING))
    return skill[start:] if end < 0 else skill[start:end]


def read_templates(skill: str) -> dict[str, str]:
    """Reads the five crate files from the 'A whole crate' section of SKILL.md.

    Each file's template is the first code block after its path line. The shared import block
    replaces the '-- the imports above' placeholder, as the skill instructs. Names stay as
    written ('sift'); scaffold() renames them.
    """
    section = _whole_crate_section(skill)
    blocks = [(match.start(), match.group(1)) for match in FENCE_RE.finditer(section)]
    imports = next((text for _, text in blocks if IMPORTS_MARKER in text), None)
    if imports is None:
        raise SkillError(f"No import block ('{IMPORTS_MARKER} ...') in the '{WHOLE_CRATE_HEADING}' section.")
    templates: dict[str, str] = {}
    for marker in FILE_MARKER_RE.finditer(section):
        block = next((text for start, text in blocks if start > marker.start()), None)
        if block is not None and marker.group(1) in CRATE_FILES:
            templates[marker.group(1)] = block.replace(IMPORTS_PLACEHOLDER, imports.rstrip("\n"))
    missing = [name for name in CRATE_FILES if name not in templates]
    if missing:
        raise SkillError(f"No template for {', '.join(missing)} in the '{WHOLE_CRATE_HEADING}' section.")
    return templates


def scaffold(name: str, target: Path, templates: dict[str, str]) -> None:
    if not NAME_RE.match(name):
        raise ValueError(f"'{name}' must be lowercase letters, digits and underscores, starting with a letter")
    if target.exists():
        raise FileExistsError(f"{target} already exists")
    for relative in CRATE_FILES:
        path = target / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(re.sub(r"\bsift\b", name, templates[relative]), encoding="utf-8")


def run_new(args: argparse.Namespace) -> int:
    skill_path = Path(args.skill) if args.skill else SKILL_MD
    try:
        templates = read_templates(skill_path.read_text(encoding="utf-8"))
    except OSError as error:
        raise SystemExit(f"Cannot read the skill file {skill_path}: {error}. Pass --skill PATH.")
    except SkillError as error:
        raise SystemExit(f"{error} Check the file {skill_path} or pass --skill PATH.")
    target = Path(args.dir) / args.name if args.dir else Path.cwd() / args.name
    scaffold(args.name, target, templates)
    print(f"Created {target}. Next: cd to the workspace and run `python3 rattle-tools/rattle_tools.py dev {args.name}`.")
    return 0


def run_explain(args: argparse.Namespace) -> int:
    message = sys.stdin.read() if args.message == "-" else args.message
    matches = explain(message, ERRORS_MD.read_text(encoding="utf-8"), args.min_score)
    if args.json:
        emit_json(explain_payload(matches))
        return 0 if matches else 1
    if not matches:
        print("Sin coincidencia fiable: ninguna fila de errors.md llega al umbral. Busca en la página por unas pocas palabras.")
        return 1
    for match in matches:
        print(f"Seen:  {match.seen}\nCause: {match.cause}\nWrite: {match.write}\n")
    return 0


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
    dev.add_argument("--json", action="store_true", help="print one JSON object on stdout")
    dev.set_defaults(func=run_dev)

    verify = commands.add_parser("verify", help="the verdict: bazel build of the crate, exit code passed through")
    verify.add_argument("target", help="lab/sift or //lab/sift:sift")
    verify.add_argument("--root", help="Bazel workspace (default: nearest MODULE.bazel above the current folder)")
    verify.add_argument("--json", action="store_true", help="print one JSON object on stdout")
    verify.set_defaults(func=run_verify)

    explain_cmd = commands.add_parser("explain", help="match a message against references/errors.md")
    explain_cmd.add_argument("message", help="the message text, or - to read stdin")
    explain_cmd.add_argument("--json", action="store_true", help="print one JSON object on stdout")
    explain_cmd.add_argument("--min-score", type=float, default=MIN_SCORE, help="threshold from 0 to 1 (default 0.3)")
    explain_cmd.set_defaults(func=run_explain)

    new = commands.add_parser("new", help="scaffold a crate with the five files from SKILL.md")
    new.add_argument("name", help="crate name, e.g. sift")
    new.add_argument("--dir", help="parent folder (default: current folder)")
    new.add_argument("--skill", help="path to SKILL.md (default: the one in this repository)")
    new.set_defaults(func=run_new)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
