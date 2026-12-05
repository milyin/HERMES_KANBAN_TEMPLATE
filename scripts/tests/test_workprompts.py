# Copyright (c) 2026

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import workprompts


def git(path, *args):
    return subprocess.run(
        ["git", "-C", str(path), "-c", "user.name=Test Operator", "-c", "user.email=ops@example.com",
         "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
        text=True, capture_output=True, check=True,
    ).stdout.strip()


class WorkpromptsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.path = self.root / "workprompts with spaces"

    def test_initialization_creates_exactly_four_neutral_committed_prompts(self):
        self.assertEqual(self.path, workprompts.initialize(self.path))
        head = workprompts.prompt_commit(self.path)
        self.assertEqual(sorted(f"{profile}/prompt.md" for profile in workprompts.PROFILES), git(self.path, "ls-files").splitlines())
        self.assertEqual("Hermes", git(self.path, "log", "-1", "--format=%an"))
        self.assertEqual("", git(self.path, "remote"))
        self.assertEqual("", git(self.path, "status", "--porcelain"))
        self.assertEqual(workprompts.DEFAULT_PROMPTS["developer"], workprompts.read_prompt(self.path, "developer"))
        self.assertEqual(self.path, workprompts.initialize(self.path))
        self.assertEqual(head, workprompts.prompt_commit(self.path))

    def test_edit_preserves_unrelated_staged_and_unstaged_files(self):
        workprompts.initialize(self.path)
        old = workprompts.prompt_commit(self.path)
        unrelated = self.path / "operator.md"
        unrelated.write_text("staged content\n")
        git(self.path, "add", "operator.md")
        unrelated.write_text("unstaged content\n")
        other = self.path / "scratch.md"
        other.write_text("untracked content\n")
        fact = "Check repeating queue failures."
        revision = workprompts.edit_memory(self.path, "reviewer", expected_commit=old,
                                           facts={"queue": fact}, escalations={})
        self.assertEqual(revision, workprompts.prompt_commit(self.path))
        self.assertEqual("reviewer/memory/queue.md", git(self.path, "diff", "--name-only", old, revision))
        self.assertEqual("operator.md", git(self.path, "diff", "--cached", "--name-only"))
        self.assertEqual("staged content", git(self.path, "show", ":operator.md"))
        self.assertEqual("unstaged content\n", unrelated.read_text())
        self.assertEqual("untracked content\n", other.read_text())
        self.assertEqual(fact, (self.path / "reviewer/memory/queue.md").read_text())
        self.assertEqual(workprompts.DEFAULT_PROMPTS["reviewer"], workprompts.read_prompt(self.path, "reviewer"))

    def test_initialize_adopts_existing_git_checkout_without_overwriting_local_files(self):
        self.path.mkdir()
        git(self.path, "init", "--initial-branch=main")
        prompt = self.path / "developer/prompt.md"
        prompt.parent.mkdir()
        prompt.write_text("Existing guidance\n")
        memory = self.path / "developer/memory/known-facts.md"
        memory.parent.mkdir()
        memory.write_text("Known facts\n")
        git(self.path, "add", "developer/prompt.md", "developer/memory/known-facts.md")
        git(self.path, "commit", "-m", "Record my developer prompt")
        old = workprompts.prompt_commit(self.path)
        prompt.write_text("Uncommitted operator edits\n")
        operator = self.path / "operator-notes.txt"
        operator.write_text("Staged separately\n")
        git(self.path, "add", operator.name)
        workprompts.initialize(self.path)
        self.assertEqual("Existing guidance\n", workprompts.read_prompt(self.path, "developer"))
        self.assertEqual("Uncommitted operator edits\n", prompt.read_text())
        self.assertEqual("Known facts\n", memory.read_text())
        self.assertEqual("operator-notes.txt", git(self.path, "diff", "--cached", "--name-only"))
        self.assertEqual(["architect/prompt.md", "coordinator/prompt.md", "reviewer/prompt.md"],
                         git(self.path, "diff", "--name-only", old, "HEAD").splitlines())

    def test_dirty_and_staged_target_block_without_overwriting_existing_text(self):
        workprompts.initialize(self.path)
        start = workprompts.prompt_commit(self.path)
        original = workprompts.edit_memory(self.path, "architect", expected_commit=start,
                                           facts={"direction": "Existing direction\n"}, escalations={})
        file = self.path / "architect/memory/direction.md"
        file.write_text("Private operator change\n")
        for stage in (False, True):
            with self.subTest(staged=stage):
                if stage:
                    git(self.path, "add", "architect/memory/direction.md")
                with self.assertRaisesRegex(ValueError, "local or staged changes"):
                    workprompts.edit_memory(self.path, "architect", expected_commit=original,
                                            facts={"direction": "New draft\n"}, escalations={})
                self.assertEqual("Private operator change\n", file.read_text())
                self.assertEqual(original, workprompts.prompt_commit(self.path))

    def test_worktree_edits_hidden_from_git_status_are_preserved(self):
        workprompts.initialize(self.path)
        start = workprompts.prompt_commit(self.path)
        revision = workprompts.edit_memory(self.path, "architect", expected_commit=start,
                                           facts={"direction": "Existing direction\n"}, escalations={})
        relative = "architect/memory/direction.md"
        git(self.path, "update-index", "--assume-unchanged", relative)
        fact = self.path / relative
        fact.write_text("A local edit hidden from status\n")
        self.assertEqual("", git(self.path, "status", "--porcelain", "--", relative))
        with self.assertRaisesRegex(ValueError, "local or staged changes"):
            workprompts.edit_memory(self.path, "architect", expected_commit=revision,
                                    facts={"direction": "Conflicting managed change\n"}, escalations={})
        self.assertEqual("A local edit hidden from status\n", fact.read_text())

    def test_concurrent_expected_edit_cannot_overwrite_committed_work(self):
        workprompts.initialize(self.path)
        old = workprompts.prompt_commit(self.path)
        ready = Barrier(2)

        def edit(text):
            ready.wait(timeout=10)
            try:
                return workprompts.edit_memory(self.path, "developer", expected_commit=old,
                                               facts={"fact": text}, escalations={})
            except ValueError as error:
                self.assertIn("profile memory or escalation changed", str(error))
                return None

        contents = ("First change", "Second change")
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = dict(zip(contents, pool.map(edit, contents)))
        self.assertEqual(1, sum(bool(value) for value in outcomes.values()))
        text = next(text for text, revision in outcomes.items() if revision)
        self.assertEqual(outcomes[text], workprompts.edit_memory(
            self.path, "developer", expected_commit=old, facts={"fact": text}, escalations={},
        ))
        self.assertEqual("2", git(self.path, "rev-list", "--count", "HEAD"))
        self.assertEqual("", git(self.path, "status", "--porcelain"))

    def test_native_git_concurrent_commit_causes_ref_conflict_before_writing_files(self):
        workprompts.initialize(self.path)
        old = workprompts.prompt_commit(self.path)
        original_git = workprompts._git

        def write_external_commit(path, *args, **kwargs):
            result = original_git(path, *args, **kwargs)
            if args[0] == "commit-tree":
                git(path, "commit", "--allow-empty", "-m", "Another operator commit")
            return result

        with patch.object(workprompts, "_git", side_effect=write_external_commit):
            with self.assertRaisesRegex(ValueError, "changed while preparing"):
                workprompts.edit_memory(self.path, "developer", expected_commit=old,
                                        facts={"fact": "Conflicting change\n"}, escalations={})
        self.assertEqual("Another operator commit", git(self.path, "log", "-1", "--format=%s"))
        self.assertFalse((self.path / "developer/memory/fact.md").exists())
        self.assertEqual("", git(self.path, "status", "--porcelain"))

    def test_rejects_other_names_and_refuses_to_replace_uncommitted_initial_prompt(self):
        with self.assertRaisesRegex(ValueError, "Invalid Hermes profile name"):
            workprompts.initialize(self.path, templates={"../escape": "Invalid"})
        self.assertFalse(self.path.exists())
        self.path.mkdir()
        git(self.path, "init", "--initial-branch=main")
        pending = self.path / "developer/prompt.md"
        pending.parent.mkdir()
        pending.write_text("Operator's work in progress\n")
        with self.assertRaisesRegex(ValueError, "existing developer/prompt.md"):
            workprompts.initialize(self.path)
        self.assertEqual("Operator's work in progress\n", pending.read_text())
        self.assertFalse((self.path / "reviewer/prompt.md").exists())
        with self.assertRaisesRegex(ValueError, "Invalid Hermes profile name"):
            workprompts.read_prompt(self.path, "developer.md")

    def test_custom_profile_can_edit_memory_without_a_prompt(self):
        workprompts.initialize(self.path)
        revision = workprompts.prompt_commit(self.path)
        profile = "field-test_2"
        self.assertEqual("", workprompts.read_prompt(self.path, profile, revision=revision, required=False))
        edited = workprompts.edit_memory(self.path, profile, expected_commit=revision,
                                         facts={"fact": "Custom profile guidance"}, escalations={})
        self.assertEqual({"fact": "Custom profile guidance"},
                         workprompts.read_memory(self.path, profile, edited)["facts"])
        self.assertEqual({}, workprompts.read_memory(self.path, "developer", edited)["facts"])

    def test_runtime_binding_persists_and_can_be_replaced_explicitly(self):
        workprompts.initialize(self.path)
        runtime = self.root / ".hermes-local"
        self.assertIsNone(workprompts.registered_repository(runtime))
        self.assertEqual(self.path, workprompts.register(runtime, self.path))
        self.assertEqual(self.path, workprompts.registered_repository(runtime))
        marker = runtime / workprompts.WORKPROMPTS_ROOT_FILE
        data = marker.read_bytes()
        self.assertEqual(self.path, workprompts.register(runtime, self.path))
        self.assertEqual(data, marker.read_bytes())
        other = workprompts.initialize(self.root / "replacement")
        with self.assertRaisesRegex(ValueError, "already uses project workflow prompts"):
            workprompts.register(runtime, other)
        self.assertEqual(other, workprompts.register(runtime, other, replace=True))
        self.assertEqual(other, workprompts.registered_repository(runtime))
        with self.assertRaisesRegex(ValueError, "outside the Hermes runtime"):
            workprompts.register(self.path / "runtime", self.path)
