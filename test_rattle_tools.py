"""Tests for rattle_tools. Run with: python3 -m unittest -v test_rattle_tools.py"""

import json
import tempfile
import unittest
from pathlib import Path

import rattle_tools as rt

FIXTURES = Path(__file__).parent / "fixtures"
REPO = Path(__file__).resolve().parent.parent
ERRORS_MD = REPO / "rattle" / "skills" / "rattle" / "references" / "errors.md"


def read_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class ParseProblemsTest(unittest.TestCase):
    def test_open_goal_output_yields_one_problem_with_its_goal(self):
        # Arrange
        text = read_fixture("dev_sift_open_goals.txt")

        # Act
        problems = rt.parse_problems(text)

        # Assert
        self.assertEqual(len(problems), 1)
        problem = problems[0]
        self.assertIn("`find` has goals that its tactic doesn't prove", problem.message)
        self.assertEqual(problem.location, "lab/sift/src/lib.rt:19")
        self.assertEqual([g.name for g in problem.goals], ["returns-clause-miss"])
        self.assertEqual(problem.goals[0].line, 30)
        self.assertIn("result ≡ None", problem.goals[0].statement)

    def test_passing_output_yields_no_problems(self):
        # Arrange
        text = read_fixture("dev_passing.txt")

        # Act
        problems = rt.parse_problems(text)

        # Assert
        self.assertEqual(problems, [])
        self.assertTrue(rt.passed_trial(text))

    def test_failing_output_does_not_claim_a_passed_trial(self):
        # Arrange
        text = read_fixture("dev_sift_open_goals.txt")

        # Act / Assert
        self.assertFalse(rt.passed_trial(text))

    def test_rust_style_error_without_goals_is_kept_with_empty_goal_list(self):
        # Arrange
        text = "error: this pattern should have 17 parts\nfound 1 error\n"

        # Act
        problems = rt.parse_problems(text)

        # Assert
        self.assertEqual(len(problems), 1)
        self.assertEqual(problems[0].goals, [])


class ClosedGoalsEndToEndTest(unittest.TestCase):
    def test_answering_a_goal_moves_it_from_open_to_closed(self):
        # Arrange
        before = rt.goal_keys(rt.parse_problems(read_fixture("dev_sift_before.txt")))
        after = rt.goal_keys(rt.parse_problems(read_fixture("dev_sift_after.txt")))

        # Act
        closed, new, still_open = rt.diff_goals(before, after)

        # Assert
        self.assertEqual(list(before), ["find::returns-clause-miss"])
        self.assertEqual(closed, ["find::returns-clause-miss"])
        self.assertEqual((new, still_open), ([], []))
        self.assertTrue(rt.passed_trial(read_fixture("dev_sift_after.txt")))

    def test_run_with_an_error_that_has_no_goal_is_not_comparable(self):
        # Arrange: a parse error hides the goal, so it must not look closed
        problems = rt.parse_problems(read_fixture("dev_sift_parse_error.txt"))

        # Act / Assert
        self.assertFalse(rt.comparable(problems))
        self.assertEqual(rt.goal_keys(problems), {})

    def test_run_where_every_error_has_goals_is_comparable(self):
        problems = rt.parse_problems(read_fixture("dev_sift_before.txt"))
        self.assertTrue(rt.comparable(problems))

    def test_clean_run_is_comparable(self):
        self.assertTrue(rt.comparable([]))


class DiffTest(unittest.TestCase):
    def test_reports_closed_new_and_still_open_goals(self):
        # Arrange
        previous = {"find::a": "x", "find::b": "y"}
        current = {"find::b": "y", "find::c": "z"}

        # Act
        closed, new, still_open = rt.diff_goals(previous, current)

        # Assert
        self.assertEqual(closed, ["find::a"])
        self.assertEqual(new, ["find::c"])
        self.assertEqual(still_open, ["find::b"])

    def test_goal_keys_use_the_function_name_and_goal_name(self):
        # Arrange
        problems = rt.parse_problems(read_fixture("dev_sift_open_goals.txt"))

        # Act
        keys = rt.goal_keys(problems)

        # Assert
        self.assertEqual(list(keys), ["find::returns-clause-miss"])


class TargetTest(unittest.TestCase):
    def test_path_becomes_dev_label_named_after_last_folder(self):
        self.assertEqual(rt.dev_label("lab/sift"), "//lab/sift:sift.dev")

    def test_full_label_keeps_its_rule_name_and_drops_dev_suffix(self):
        self.assertEqual(rt.dev_label("//lab/sift:core.dev"), "//lab/sift:core.dev")
        self.assertEqual(rt.dev_label("//lab/sift:core"), "//lab/sift:core.dev")


class VerifyTest(unittest.TestCase):
    def test_build_label_is_the_rule_without_the_dev_suffix(self):
        self.assertEqual(rt.rule_label("lab/sift"), "//lab/sift:sift")
        self.assertEqual(rt.rule_label("//lab/sift:core.dev"), "//lab/sift:core")

    def test_verify_runs_bazel_build_on_the_rule(self):
        self.assertEqual(rt.verify_command("sift"), ["bazel", "build", "//sift:sift"])

    def test_zero_exit_code_is_a_passing_verdict(self):
        summary = rt.verify_summary("sift", 0, "log.txt")
        self.assertEqual(summary, {"target": "sift", "verdict": True, "exit_code": 0, "log": "log.txt"})

    def test_nonzero_exit_code_is_a_failing_verdict(self):
        summary = rt.verify_summary("sift", 1, "log.txt")
        self.assertFalse(summary["verdict"])
        self.assertEqual(summary["exit_code"], 1)


REQUIRED_DEV_KEYS = {"target", "verdict", "open", "closed", "new", "still_open", "log"}
REQUIRED_OPEN_KEYS = {"id", "function", "goal", "facts", "file", "line", "hint"}


class JsonSchemaTest(unittest.TestCase):
    def test_dev_payload_has_the_documented_keys_and_open_entries(self):
        # Arrange
        problems = rt.parse_problems(read_fixture("dev_sift_before.txt"))
        errors_md = ERRORS_MD.read_text(encoding="utf-8")
        comparison = rt.Comparison(comparable=True, had_state=False, closed=[], new=["find::returns-clause-miss"], still_open=[])

        # Act
        payload = rt.dev_payload("sift", problems, comparison, "log.txt", errors_md)

        # Assert
        self.assertTrue(REQUIRED_DEV_KEYS <= set(payload))
        self.assertIs(payload["verdict"], False)
        self.assertEqual(payload["new"], ["find::returns-clause-miss"])
        self.assertEqual(len(payload["open"]), 1)
        entry = payload["open"][0]
        self.assertTrue(REQUIRED_OPEN_KEYS <= set(entry))
        self.assertEqual(entry["id"], "find::returns-clause-miss")
        self.assertEqual(entry["function"], "find")
        self.assertEqual(entry["goal"], "returns-clause-miss")
        self.assertEqual(entry["file"], "sift/src/lib.rt")
        self.assertEqual(entry["line"], 30)
        self.assertIsInstance(entry["facts"], list)
        self.assertIsInstance(entry["hint"], (str, type(None)))

    def test_payload_is_serialisable_json(self):
        problems = rt.parse_problems(read_fixture("dev_sift_before.txt"))
        comparison = rt.Comparison(True, False, [], [], [])
        payload = rt.dev_payload("sift", problems, comparison, "log.txt", ERRORS_MD.read_text(encoding="utf-8"))
        self.assertEqual(json.loads(json.dumps(payload))["target"], "sift")

    def test_explain_payload_lists_matches_with_a_score(self):
        matches = rt.explain("open `returns` after `.filter(..).count()`", ERRORS_MD.read_text(encoding="utf-8"))
        payload = rt.explain_payload(matches)
        self.assertTrue(payload)
        self.assertEqual(set(payload[0]), {"seen", "cause", "write", "score"})

    def test_in_json_mode_human_messages_go_to_stderr(self):
        # Arrange
        import io
        import contextlib

        out, err = io.StringIO(), io.StringIO()

        # Act
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rt.say(True, "a human message")
            rt.say(False, "a plain message")

        # Assert
        self.assertEqual(out.getvalue(), "a plain message\n")
        self.assertEqual(err.getvalue(), "a human message\n")


class ExplainTest(unittest.TestCase):
    def test_finds_table_rows_whose_seen_text_shares_words(self):
        # Arrange
        message = "open `returns` after `.filter(..).count()`"

        # Act
        matches = rt.explain(message, ERRORS_MD.read_text(encoding="utf-8"))

        # Assert
        self.assertTrue(matches)
        self.assertIn("filter", matches[0].seen)

    def test_unrelated_text_matches_nothing(self):
        matches = rt.explain("zzqq xxyy", ERRORS_MD.read_text(encoding="utf-8"))
        self.assertEqual(matches, [])

    def test_scores_are_between_0_and_1_and_at_most_three_rows_are_returned(self):
        matches = rt.explain("open returns after filter count", ERRORS_MD.read_text(encoding="utf-8"))
        self.assertLessEqual(len(matches), 3)
        self.assertTrue(all(0 < match.score <= 1 for match in matches))
        self.assertEqual(matches[0].score, 1.0)

    def test_a_weak_best_match_below_the_threshold_gives_no_match(self):
        # Only one of five words is shared, so the score (0.2) is below the default 0.3
        matches = rt.explain("open zzqq xxyy wwvv qqzz", ERRORS_MD.read_text(encoding="utf-8"))
        self.assertEqual(matches, [])

    def test_min_score_can_lower_the_threshold(self):
        matches = rt.explain("open zzqq xxyy wwvv qqzz", ERRORS_MD.read_text(encoding="utf-8"), min_score=0.2)
        self.assertTrue(matches)

    def test_cli_prints_the_no_match_sentence(self):
        import io
        import contextlib

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = rt.main(["explain", "zzqq xxyy wwvv qqzz"])
        self.assertEqual(code, 1)
        self.assertIn("Sin coincidencia fiable", out.getvalue())


SKILL_FIXTURE = FIXTURES / "SKILL_whole_crate.md"
FILES = ["BUILD.bazel", "src/lib.rt", "specs/Lib.antt", "proofs/Lib.antt", "proofs/Invariants.antt"]


class TemplateFromSkillTest(unittest.TestCase):
    def test_reads_the_five_files_of_the_whole_crate_section(self):
        # Arrange
        skill = SKILL_FIXTURE.read_text(encoding="utf-8")

        # Act
        templates = rt.read_templates(skill)

        # Assert
        self.assertEqual(sorted(templates), sorted(FILES))
        self.assertIn('rattle_library(name = "sift"', templates["BUILD.bazel"])
        self.assertIn("abbrev pub below", templates["specs/Lib.antt"])

    def test_imports_are_pasted_where_the_skill_says_the_imports_above(self):
        templates = rt.read_templates(SKILL_FIXTURE.read_text(encoding="utf-8"))
        for name in ["specs/Lib.antt", "proofs/Invariants.antt", "proofs/Lib.antt"]:
            self.assertNotIn("-- the imports above", templates[name], name)
            self.assertIn("from Prim.Native.Nat use suc, zero", templates[name], name)

    def test_missing_section_fails_with_a_clear_message(self):
        with self.assertRaises(rt.SkillError) as context:
            rt.read_templates("# Some other document\n")
        self.assertIn("## A whole crate", str(context.exception))

    def test_missing_file_block_fails_naming_the_file(self):
        # Arrange: the Lib.antt marker is renamed, so its block has no path
        skill = SKILL_FIXTURE.read_text(encoding="utf-8").replace("`proofs/Lib.antt`", "`renamed.antt`")

        # Act / Assert
        with self.assertRaises(rt.SkillError) as context:
            rt.read_templates(skill)
        self.assertIn("proofs/Lib.antt", str(context.exception))


class ScaffoldTest(unittest.TestCase):
    def setUp(self):
        self.templates = rt.read_templates(SKILL_FIXTURE.read_text(encoding="utf-8"))

    def test_new_crate_has_the_five_files_and_uses_its_name(self):
        # Arrange
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "demo"

            # Act
            rt.scaffold("demo", target, self.templates)

            # Assert
            for relative in FILES:
                self.assertTrue((target / relative).is_file(), relative)
            build = (target / "BUILD.bazel").read_text(encoding="utf-8")
            self.assertIn('rattle_library(name = "demo"', build)
            self.assertIn("Rattle.demo.crate.given", (target / "proofs" / "Invariants.antt").read_text(encoding="utf-8"))
            self.assertNotIn("Rattle.sift.", (target / "proofs" / "Invariants.antt").read_text(encoding="utf-8"))

    def test_refuses_to_overwrite_an_existing_crate(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "demo"
            target.mkdir()
            with self.assertRaises(FileExistsError):
                rt.scaffold("demo", target, self.templates)

    def test_rejects_names_that_are_not_rattle_identifiers(self):
        with self.assertRaises(ValueError):
            rt.scaffold("Bad-Name", Path("/nonexistent/x"), self.templates)


class StateTest(unittest.TestCase):
    def test_round_trips_goal_state_as_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            rt.save_state(path, {"find::a": "statement"})
            self.assertEqual(json.loads(path.read_text())["open"], {"find::a": "statement"})
            self.assertEqual(rt.load_state(path), {"find::a": "statement"})

    def test_missing_state_is_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(rt.load_state(Path(tmp) / "none.json"), {})


if __name__ == "__main__":
    unittest.main()
