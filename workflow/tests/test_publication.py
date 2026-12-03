# Copyright (c) 2026

import base64
import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from codex_session import WorkflowError
import github_app
import publication


REPO = "example/component"
WORKSPACE = "example/workspace"
BRANCH = "kanban/t_a"
CARD = "t_a"
POLICY = {
    "workspace": {"url": WORKSPACE, "base_branch": "main"},
    "repositories": [{"url": REPO, "base_branch": "main"}],
    "report_path": "reports/architect",
}


def git(workspace, *args):
    return subprocess.run(
        ["git", "-C", str(workspace), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


def reference(branch, sha):
    return {"ref": f"refs/heads/{branch}", "object": {"type": "commit", "sha": sha}}


class DraftRemote:
    def __init__(self, base, repo=REPO):
        self.base = base
        self.base_branch = "main"
        self.predecessor = None
        self.repo = repo
        self.head = None
        self.pr = None
        self.writes = []
        self.timeout_after_create = False

    def request(self, path, token, body=None, *, method=None):
        prefix = f"/repos/{self.repo}"
        if path == f"{prefix}/git/ref/heads/{self.base_branch}":
            return reference(self.base_branch, self.base)
        if path == f"{prefix}/pulls/9" and self.predecessor:
            return self.predecessor
        if path == f"{prefix}/git/ref/heads/{BRANCH}":
            if self.head:
                return reference(BRANCH, self.head)
            raise github_app.GitHubError(path, 404)
        if path.startswith(f"{prefix}/pulls?"):
            return [{"number": 7}] if self.pr is not None else []
        if path == f"{prefix}/pulls/7":
            return self.pr
        if path == f"{prefix}/pulls" and body:
            self.writes.append(("draft", body))
            self.create_draft()
            if self.timeout_after_create:
                raise github_app.GitHubError(path)
            return self.pr
        raise AssertionError(path)

    def push(self, checkout, repository, sha, branch, token):
        if repository != self.repo or branch != BRANCH:
            raise AssertionError((repository, branch))
        self.writes.append(("push", sha))
        self.head = sha
        if self.pr:
            self.pr["head"]["sha"] = sha

    def create_draft(self):
        self.pr = {
            "number": 7, "html_url": f"https://github.com/{self.repo}/pull/7",
            "state": "open", "draft": True, "user": {"login": "example-app[bot]", "type": "Bot"},
            "base": {"ref": self.base_branch, "sha": self.base, "repo": {"full_name": self.repo}},
            "head": {"ref": BRANCH, "sha": self.head, "repo": {"full_name": self.repo}},
        }


class PublishCandidateTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.checkout = Path(folder.name).resolve()
        git(self.checkout, "init", "-b", "main")
        git(self.checkout, "config", "user.email", "test@example.com")
        git(self.checkout, "config", "user.name", "Hermes test")
        git(self.checkout, "config", "commit.gpgsign", "false")
        git(self.checkout, "config", "core.hooksPath", "/dev/null")
        git(self.checkout, "remote", "add", "origin", f"https://github.com/{REPO}")
        git(self.checkout, "commit", "--allow-empty", "-m", "Base")
        self.base = git(self.checkout, "rev-parse", "HEAD")
        git(self.checkout, "commit", "--allow-empty", "-m", "Candidate")
        self.head = git(self.checkout, "rev-parse", "HEAD")
        self.evidence = {
            "name": "component", "mode": "pr", "repository": f"https://github.com/{REPO}",
            "target": REPO, "checkout": str(self.checkout), "head_sha": self.head, "base_sha": self.base,
            "base_branch": "main", "push_branch": BRANCH, "pr_url": None,
        }
        self.remote = DraftRemote(self.base)
        for name, kwargs in (
            ("load_config", {"return_value": {"slug": "example-app"}}),
            ("installation_token", {"return_value": "token"}),
            ("api", {"side_effect": self.remote.request}),
            ("push_candidate", {"side_effect": self.remote.push}),
        ):
            patcher = patch.object(github_app, name, **kwargs)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    def publish(self, changes=None):
        return publication.publish_candidate(POLICY, {**self.evidence, **(changes or {})}, CARD, "Card title")

    def test_first_publication_and_exact_retry(self):
        published = self.publish()
        self.assertEqual(self.head, published["published_head_sha"])
        self.assertEqual(f"https://github.com/{REPO}/pull/7", published["pr_url"])
        self.assertEqual("push", self.remote.writes[0][0])
        self.assertTrue(self.remote.writes[1][1]["draft"])
        self.assertEqual(published, self.publish())
        self.push_candidate.assert_called_once()

    def test_resume_after_push_and_ambiguous_draft_response(self):
        self.remote.head = self.head
        self.remote.timeout_after_create = True
        self.assertEqual(self.head, self.publish()["head_sha"])
        self.assertEqual(["draft"], [kind for kind, _ in self.remote.writes])

    def test_known_prior_draft_can_fast_forward(self):
        git(self.checkout, "commit", "--allow-empty", "-m", "Revision")
        updated = git(self.checkout, "rev-parse", "HEAD")
        self.remote.head = self.head
        self.remote.create_draft()
        result = self.publish({"head_sha": updated, "pr_url": self.remote.pr["html_url"]})
        self.assertEqual(updated, result["published_head_sha"])
        self.assertEqual([("push", updated)], self.remote.writes)

    def test_ready_or_foreign_draft_blocks_even_at_exact_head(self):
        self.remote.head = self.head
        self.remote.create_draft()
        self.remote.pr["draft"] = False
        with self.assertRaisesRegex(WorkflowError, "closed or ready"):
            self.publish()
        self.remote.pr["draft"] = True
        self.remote.pr["user"] = {"login": "someone-else[bot]", "type": "Bot"}
        with self.assertRaisesRegex(WorkflowError, "not authored"):
            self.publish()
        self.assertEqual([], self.remote.writes)

    def test_policy_scope_dirty_checkout_and_base_drift_block_before_writes(self):
        with self.assertRaisesRegex(WorkflowError, "approved base"):
            self.publish({"base_branch": "release"})
        (self.checkout / "untracked").write_text("dirty")
        with self.assertRaisesRegex(WorkflowError, "must remain clean"):
            self.publish()
        self.assertFalse(self.installation_token.called)
        (self.checkout / "untracked").unlink()
        self.remote.base = "b" * 40
        with self.assertRaisesRegex(WorkflowError, "approved base moved"):
            self.publish()
        self.assertEqual([], self.remote.writes)

    def predecessor_receipt(self):
        stack = {
            "card": "t_b", "pr_url": f"https://github.com/{REPO}/pull/9",
            "head_sha": self.base, "branch": "kanban/t_b",
        }
        self.remote.predecessor = {
            "number": 9, "html_url": stack["pr_url"], "state": "open",
            "base": {"repo": {"full_name": REPO}},
            "head": {"ref": stack["branch"], "sha": stack["head_sha"], "repo": {"full_name": REPO}},
        }
        return stack

    def test_stacked_candidate_rechecks_parent_authority_and_live_head(self):
        stack = self.predecessor_receipt()
        self.remote.base_branch = stack["branch"]
        candidate = {**self.evidence, "base_branch": stack["branch"], "stack_parent": stack["card"], "stack_base": stack}
        with self.assertRaisesRegex(WorkflowError, "current authorization"):
            publication.publish_candidate(POLICY, candidate, CARD, "Card title")
        verify = Mock()
        self.remote.predecessor["head"]["sha"] = "b" * 40
        with self.assertRaisesRegex(WorkflowError, "predecessor PR"):
            publication.publish_candidate(POLICY, candidate, CARD, "Card title", stack_verifier=verify)
        self.assertEqual([], self.remote.writes)
        self.remote.predecessor["head"]["sha"] = stack["head_sha"]
        result = publication.publish_candidate(POLICY, candidate, CARD, "Card title", stack_verifier=verify)
        self.assertEqual(stack["branch"], result["base_branch"])
        self.assertGreaterEqual(verify.call_count, 2)

    def test_retargeted_candidate_requires_same_draft_and_verified_merge(self):
        stack = self.predecessor_receipt()
        stack["merge_sha"] = self.base
        self.remote.predecessor.update(state="closed", merged=True, merge_commit_sha=self.base)
        self.remote.base_branch = "release"
        self.remote.head = self.head
        self.remote.create_draft()
        signed_policy = {
            **POLICY,
            "repositories": [{**POLICY["repositories"][0], "final_branch": "release"}],
        }
        candidate = {**self.evidence, "base_branch": "release", "stack_parent": stack["card"], "stack_base": stack,
                     "stack_retargeted": True, "pr_url": self.remote.pr["html_url"]}
        verify = Mock()
        publication.publish_candidate(signed_policy, candidate, CARD, "Card title", stack_verifier=verify)
        self.assertEqual([], self.remote.writes)
        self.remote.predecessor["merge_commit_sha"] = "b" * 40
        with self.assertRaisesRegex(WorkflowError, "predecessor merge"):
            publication.publish_candidate(signed_policy, candidate, CARD, "Card title", stack_verifier=verify)

    def test_multi_repository_retry_preserves_first_draft(self):
        second = "example/second"
        other = DraftRemote(self.base, second)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        checkout = Path(folder.name).resolve() / "second"
        shutil.copytree(self.checkout, checkout)
        git(checkout, "remote", "set-url", "origin", f"https://github.com/{second}")
        batch_policy = {
            **POLICY,
            "repositories": [*POLICY["repositories"], {"url": second, "base_branch": "main"}],
        }
        candidates = [self.evidence, {
            **self.evidence, "name": "second", "repository": second, "target": second, "checkout": str(checkout),
        }]

        def request(path, *args, **kwargs):
            remote = other if path.startswith(f"/repos/{second}/") else self.remote
            return remote.request(path, *args, **kwargs)

        def push(checkout, repository, *args):
            if repository == second and not other.head:
                raise github_app.GitHubError("push")
            remote = other if repository == second else self.remote
            return remote.push(checkout, repository, *args)

        self.api.side_effect = request
        self.push_candidate.side_effect = push
        with self.assertRaises(github_app.GitHubError):
            publication.publish_candidates(batch_policy, candidates, CARD, "Card title")
        self.assertEqual(["push", "draft"], [kind for kind, _ in self.remote.writes])
        self.assertEqual([], other.writes)
        other.head = self.head  # A retry can recover a push completed before the transport failed.
        result = publication.publish_candidates(batch_policy, candidates, CARD, "Card title")
        self.assertEqual([REPO, second], [entry["repository"] for entry in result])
        self.assertEqual(["push", "draft"], [kind for kind, _ in self.remote.writes])
        self.assertEqual(["draft"], [kind for kind, _ in other.writes])

    def test_checkout_config_cannot_execute_programs_during_host_verification(self):
        git(self.checkout, "config", "filter.local.clean", "private-filter-command")
        with self.assertRaisesRegex(ValueError, "Git clean or process filter") as raised:
            self.publish()
        self.assertNotIn("private-filter-command", str(raised.exception))
        self.installation_token.assert_not_called()
        self.assertEqual([], self.remote.writes)

    def test_invalid_component_blocks_entire_batch(self):
        with self.assertRaisesRegex(WorkflowError, "outside the approved project"):
            publication.publish_candidates(POLICY, [self.evidence, {
                **self.evidence, "target": "other/repo", "repository": "other/repo", "name": "outside",
            }], CARD, "Card title")
        self.assertFalse(self.installation_token.called)
        self.assertEqual([], self.remote.writes)


class ReportRemote:
    base_commit = "1" * 40
    report_commit = "2" * 40
    root_tree = "3" * 40
    reports_tree = "4" * 40
    architect_tree = "5" * 40
    name = "Architect-20261201T120000Z.md"

    def __init__(self, content=None, race=False):
        self.content = content
        self.race = race
        self.puts = []

    def sha(self):
        return hashlib.sha1(f"blob {len(self.content)}\0".encode() + self.content).hexdigest()

    def request(self, path, token, body=None, *, method=None):
        prefix = f"/repos/{WORKSPACE}"
        if path == f"{prefix}/git/ref/heads/main":
            return reference("main", self.report_commit if self.content is not None else self.base_commit)
        commit_path = f"{prefix}/git/commits/"
        if path.startswith(commit_path):
            return {"sha": path.removeprefix(commit_path), "tree": {"sha": self.root_tree}}
        if path == f"{prefix}/git/trees/{self.root_tree}":
            return {"tree": [{"path": "reports", "type": "tree", "sha": self.reports_tree}]}
        if path == f"{prefix}/git/trees/{self.reports_tree}":
            return {"tree": [{"path": "architect", "type": "tree", "sha": self.architect_tree}]}
        if path == f"{prefix}/git/trees/{self.architect_tree}":
            entry = {"path": self.name, "type": "blob", "mode": "100644", "sha": self.sha()} if self.content else None
            return {"tree": [entry] if entry else []}
        if path.startswith(f"{prefix}/git/blobs/"):
            return {"sha": self.sha(), "encoding": "base64", "content": base64.b64encode(self.content).decode()}
        if path == f"{prefix}/contents/reports/architect/{self.name}" and method == "PUT":
            self.puts.append(body)
            self.content = base64.b64decode(body["content"])
            if self.race:
                raise github_app.GitHubError(path, 409)
            return {"commit": {"sha": self.report_commit}}
        raise AssertionError((path, method, body))


class PublishReportTest(unittest.TestCase):
    content = "A report with accents é.\r\n\r\n".encode()

    def publish(self, remote):
        with patch.object(github_app, "load_config"), patch.object(github_app, "installation_token") as token, \
                patch.object(github_app, "api", side_effect=remote.request):
            url = publication.publish_report(POLICY, remote.base_commit, remote.name, self.content)
        token.assert_called_once_with(unittest.mock.ANY, WORKSPACE, required_permissions=("contents",))
        return url

    def test_report_create_only_and_retry_preserve_exact_local_bytes(self):
        remote = ReportRemote()
        expected = f"https://github.com/{WORKSPACE}/blob/{remote.report_commit}/reports/architect/{remote.name}"
        self.assertEqual(expected, self.publish(remote))
        self.assertEqual(expected, self.publish(remote))
        self.assertEqual(self.content, remote.content)
        self.assertEqual(1, len(remote.puts))
        self.assertNotIn("sha", remote.puts[0])

    def test_report_already_exists_with_either_conflicting_or_raced_content(self):
        conflict = ReportRemote(b"Different")
        with self.assertRaisesRegex(WorkflowError, "different report"):
            self.publish(conflict)
        self.assertEqual([], conflict.puts)
        raced = ReportRemote(race=True)
        self.assertIn(raced.report_commit, self.publish(raced))
        self.assertEqual(1, len(raced.puts))
