"""Regression tests for the coordinator and Architect boundaries."""
# Copyright (c) 2026

from contextlib import nullcontext, redirect_stdout
from hashlib import sha256
from io import StringIO
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import github_app
import project
import roles
import workprompts
from codex_session import WorkflowError


HEAD = "a" * 40
OLD_HEAD = "b" * 40
URL = "https://github.com/example/project/pull/42"
MANIFEST = {"board": "example", "operator": "operator", "workspace": {
    "url": "example/project", "final_branch": "develop", "approvers": ["operator"],
}}


def review(state="APPROVED", sha=HEAD, actor_type="User", review_id=1):
    return {"id": review_id, "user": {"type": actor_type, "login": "Operator"}, "state": state,
            "commit_id": sha, "submitted_at": "2026-01-01T10:00:00Z"}


def reviewed_card():
    return {
        "task": {"status": "done", "body": "## References\n\n- <" + URL + ">\n"},
        "events": [{"kind": "completed", "run_id": 2}],
        "runs": [
            {"id": 2, "profile": "reviewer", "outcome": "completed", "metadata": {"approved_prs": {URL: HEAD}}},
            {"id": 1, "profile": "developer", "outcome": "review_requested",
             "metadata": {"pull_requests": [{"pr_url": URL}]}},
        ],
    }


def wiki_settings(home, repository):
    roles.save(home / "kanban-workflow/architect-wiki.yaml", {"repository": repository})


def project_app_settings(path, repository="example/shared", *, slug="workflow-app", wiki=True):
    settings = {"app_id": "123", "slug": slug, "repositories": [repository]}
    if wiki:
        settings["wiki_repository"] = repository
    roles.save(path, settings)


def bound_app_settings(home):
    repository = workprompts.initialize(home.parent / ".hermes-kanban-project-workflow")
    workprompts.register(home, repository)
    path = repository / "github-app.yaml"
    project_app_settings(path)
    return path


class RolesTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        gettempdir = patch.object(roles.tempfile, "gettempdir", return_value=temporary.name)
        gettempdir.start()
        self.addCleanup(gettempdir.stop)

    def test_scheduled_plain_architect_prints_local_report_for_cron(self):
        output = StringIO()
        report = {"status": "reported", "path": "/test/Architect.md", "report": "# Architecture report\n"}
        with patch.object(sys, "argv", ["roles.py", "run", "architect"]), \
                patch.dict(os.environ), patch.object(roles, "hermes_home", return_value=Path("/test/runtime")), \
                patch.object(roles, "scheduled_run", return_value=report) as run, redirect_stdout(output):
            self.assertEqual(0, roles.main())
        run.assert_called_once_with("architect")
        self.assertEqual("# Architecture report\n", output.getvalue())

    def test_role_boundaries(self):
        for role, arguments in [
            ("coordinator", ["create", "work", "--body", "scope", "--key", "scope"]),
            ("architect", ["dispatch"]),
            ("architect", ["merge", "t_a", URL, "--method", "squash"]),
            ("architect", ["retry-report", "Architect-20261203T120000Z.md"]),
            ("coordinator", ["run", "architect"]),
        ]:
            with self.subTest(role=role, action=arguments[0]):
                args = roles.parser().parse_args(["--role", role, *arguments])
                with self.assertRaisesRegex(WorkflowError, "cannot perform"):
                    roles.perform(args)

    def test_all_applicable_windows_admit(self):
        result = {"rateLimitsByLimitId": {"codex": {
            "primary": {"usedPercent": 40, "windowDurationMins": 60, "resetsAt": 2800},
            "secondary": {"usedPercent": 60, "windowDurationMins": 120, "resetsAt": 4600},
        }}}
        quota = roles.quota_windows(result, "codex", 1000)
        self.assertFalse(quota["admitted"])
        self.assertEqual([640, 1720], [window["catches_up_at"] for window in quota["windows"]])
        self.assertEqual(1720, quota["catches_up_at"])
        self.assertEqual("1970-01-01T00:28:40Z", quota["catches_up_at_utc"])
        exhaustion = roles.quota_windows(result, "codex", 1000, "exhaustion")
        self.assertTrue(exhaustion["admitted"])
        self.assertEqual(quota["catches_up_at"], exhaustion["catches_up_at"])
        self.assertTrue(roles.quota_windows(result, "codex", quota["catches_up_at"])["admitted"])
        with self.assertRaisesRegex(WorkflowError, "stale"):
            roles.quota_windows(result, "codex", 3000)
        with self.assertRaisesRegex(WorkflowError, "unavailable"):
            roles.quota_windows(result, "other-account", 1000)

    def test_quota_catch_up_uses_precise_usage_and_includes_exhausted_windows(self):
        window = {"usedPercent": 33.25, "windowDurationMins": 1, "resetsAt": 2060}
        result = {"rateLimits": {"primary": window}}
        quota = roles.quota_windows(result, "codex", 2010)
        self.assertEqual(2020, quota["catches_up_at"])
        self.assertFalse(roles.quota_windows(result, "codex", 2019.949)["admitted"])
        self.assertTrue(roles.quota_windows(result, "codex", 2019.95)["admitted"])
        window["usedPercent"] = 100
        window["resetsAt"] = 2060.75
        quota = roles.quota_windows(result, "codex", 2010, "exhaustion")
        self.assertEqual(2061, quota["catches_up_at"])
        self.assertEqual(2061, quota["windows"][0]["resets_at"])
        self.assertFalse(quota["admitted"])

    def test_quota_output_pairs_integer_unix_seconds_with_readable_utc_times(self):
        result = {"rateLimits": {"primary": {"usedPercent": 8, "windowDurationMins": 10080, "resetsAt": 1796888773}}}
        quota = roles.quota_windows(result, "codex", 1796322500)
        window = quota["windows"][0]
        for data in (quota, window):
            self.assertIs(int, type(data["catches_up_at"]))
            self.assertEqual(1796332357, data["catches_up_at"])
            self.assertEqual("2026-12-03T21:12:37Z", data["catches_up_at_utc"])
        self.assertIs(int, type(window["resets_at"]))
        self.assertEqual(1796888773, window["resets_at"])
        self.assertEqual("2026-12-10T07:46:13Z", window["resets_at_utc"])

    def test_quota_tool_only_requests_account_rate_limits(self):
        client = Mock(spec=["request"])
        client.request.return_value = {"rateLimits": {"primary": {
            "usedPercent": 50, "windowDurationMins": 60, "resetsAt": 4000,
        }}}
        args = roles.parser().parse_args(["--role", "coordinator", "quota"])
        with patch.object(roles, "workspace", return_value=Path("/test/workspace")), \
                patch.object(roles, "codex_env", return_value={}), \
                patch.object(roles, "app_server", return_value=nullcontext((client, None))), \
                patch.object(roles, "policy", return_value={"quota_policy": "paced"}), \
                patch.object(roles.time, "time", return_value=1500):
            quota = roles.perform(args)
        client.request.assert_called_once_with("account/rateLimits/read", {}, timeout=20)
        self.assertEqual(2200, quota["catches_up_at"])
        self.assertFalse(quota["admitted"])

    def test_dispatch_does_not_spawn_when_paused(self):
        args = roles.parser().parse_args(["dispatch"])
        with patch.object(roles, "lock", return_value=nullcontext()), \
                patch.object(roles, "command", return_value="false"), \
                patch.object(roles, "read_quota", return_value={"admitted": False}), \
                patch.object(roles, "kanban") as native:
            self.assertEqual(roles.dispatcher(args)["status"], "paused")
        native.assert_not_called()

    def test_human_approval_must_be_current_and_exact(self):
        self.assertTrue(roles.exact_approval([review()], "operator", HEAD))
        self.assertTrue(roles.exact_approval([review(), review("COMMENTED", review_id=2)], "operator", HEAD))
        self.assertFalse(roles.exact_approval([review(sha=OLD_HEAD)], "operator", HEAD))
        self.assertFalse(roles.exact_approval([review(actor_type="Bot")], "operator", HEAD))
        signed = {**review(), "body": "Outcomes confirmed.\n\n— Codex (GPT-5)"}
        self.assertFalse(roles.exact_approval([signed], "operator", HEAD))
        self.assertFalse(roles.exact_approval([review(), review("DISMISSED", review_id=2)], "operator", HEAD))

    def test_last_completion_and_all_developer_handoff_prs_are_required(self):
        card = reviewed_card()
        self.assertEqual(roles.all_reviewed_prs(card), {URL: (URL, HEAD)})
        card["runs"][1]["metadata"]["pull_requests"].append({"pr_url": URL.replace("42", "43")})
        with self.assertRaisesRegex(WorkflowError, "every pull request"):
            roles.all_reviewed_prs(card)
        card["events"].append({"kind": "completed", "run_id": 3})
        with self.assertRaisesRegex(WorkflowError, "independent reviewer"):
            roles.latest_review(card)

    def test_stacked_candidate_needs_fresh_final_base_evidence(self):
        card = reviewed_card()
        component = card["runs"][1]["metadata"]["pull_requests"][0]
        component["stack_parent"] = "t_b"
        with self.assertRaisesRegex(WorkflowError, "final branch"):
            roles.all_reviewed_prs(card)
        self.assertEqual(roles.all_reviewed_prs(card, allow_stacked=True), {URL: (URL, HEAD)})
        component["stack_retargeted"] = True
        self.assertEqual(roles.all_reviewed_prs(card), {URL: (URL, HEAD)})

    def test_required_statuses_must_exist_on_the_exact_head(self):
        pr = {"headRefOid": HEAD, "url": URL,
              "statusCheckRollup": [{"name": "unrelated", "conclusion": "SUCCESS"}]}
        entry = {"required_checks": ["build", "tests"]}
        runs = [{"name": "build", "head_sha": HEAD, "conclusion": "success"},
                {"name": "tests", "head_sha": OLD_HEAD, "conclusion": "success"}]
        with patch.object(roles, "gh_api", side_effect=[runs, {"statuses": []}]):
            with self.assertRaisesRegex(WorkflowError, "exact PR head: tests"):
                roles.require_head_checks("example/project", pr, entry)
        runs[1]["head_sha"] = HEAD
        with patch.object(roles, "gh_api", side_effect=[runs, {"statuses": []}]):
            roles.require_head_checks("example/project", pr, entry)

    def test_coordinator_merge_needs_explicit_repository_authority(self):
        pr = {"url": URL, "baseRefName": "develop", "headRefOid": HEAD}
        with patch.object(roles, "pull_request", return_value=("example/project", "42", pr)), \
                patch.object(roles, "gh_api") as api:
            for entry in ({"base_branch": "develop", "approvers": ["operator"]},
                          {"base_branch": "develop", "final_branch": "develop"}):
                with self.subTest(entry=entry):
                    policy = {**MANIFEST, "workspace": {"url": "example/project", **entry}}
                    with self.assertRaisesRegex(WorkflowError, "No final-branch merge authority"):
                        roles.inspect_release(policy, URL, HEAD, merged=False)
        api.assert_not_called()

    def test_plain_repository_plans_from_committed_agents_and_keeps_reports_locally(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve() / "source"
            root.mkdir()
            roles.git(root, "init", "--initial-branch=main")
            (root / "AGENTS.md").write_text("Review the parser first.\n")
            roles.git(root, "add", "AGENTS.md")
            roles.git(root, "-c", "user.name=Test", "-c", "user.email=test@example.org",
                      "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", "commit", "-m", "Instructions")
            (root / "AGENTS.md").write_text("Uncommitted draft")
            with project.installation_lock(root, external=True) as home:
                project.bind_workspace(root, home)
                roles.save(home / project.PLAIN_REPOSITORY_FILE, {"slug": "source", "name": "Source", "board": "default",
                                                                  "evidence_repositories": ["example/shared"]})
            with patch.object(roles, "hermes_home", return_value=home), \
                    patch.object(roles, "command", return_value='{"type":"result","exit_code":0,"text":"Plan"}'), \
                    patch.object(roles, "publish_wiki_report") as publisher:
                settings, revision = roles.policy_and_revision()
                self.assertEqual(["AGENTS.md"], settings["authoritative_docs"])
                self.assertNotIn("url", settings["workspace"])
                self.assertEqual("Review the parser first.\n",
                                 roles.project_document(SimpleNamespace(path="AGENTS.md"))["text"])
                report = roles.scheduled_run("architect")
                self.assertEqual("reported", report["status"])
                self.assertIn(revision, Path(report["path"]).read_text())
                self.assertFalse(Path(report["path"]).with_suffix(".json").exists())
                self.assertEqual(report["report"], roles.previous_report()["report"])
                with self.assertRaisesRegex(WorkflowError, "Wiki publication is disabled"):
                    roles.retry_report(Path(report["path"]).name)
                publisher.assert_not_called()

    def test_scheduled_plain_architect_saves_exact_wiki_report_before_app_and_retries(self):
        manifest = {"mode": "repository", "slug": "source", "workspace": {"url": "example/source"}}
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve() / "source"
            root.mkdir()
            with project.installation_lock(root, external=True) as home:
                project.bind_workspace(root, home)
            app_settings = bound_app_settings(home)
            project_app_settings(app_settings, "Example/Shared")
            current = (manifest, HEAD)
            url = "https://github.com/example/shared/wiki/Architect-20261203T120000Z"

            def policy():
                return current

            def publish(repository, name, content, *, config_path):
                self.assertEqual("example/shared", repository)
                self.assertEqual(home / "kanban-workflow/github-app.yaml", config_path)
                path = roles.report_directory(manifest) / name
                self.assertEqual(content, path.read_bytes())
                self.assertEqual({"destination": {"wiki_repository": repository}, "revision": HEAD,
                                  "sha256": sha256(content).hexdigest()}, roles.load(path.with_suffix(".json")))
                raise ValueError("GitHub App repository unavailable")

            publisher = Mock(side_effect=publish)
            with patch.dict(sys.modules, {"wiki_reports": SimpleNamespace(publish_report=publisher)}), \
                    patch.object(roles, "hermes_home", return_value=home), \
                    patch.object(roles, "policy_and_revision", side_effect=policy), \
                    patch.object(roles, "command", return_value='{"type":"result","exit_code":0,"text":"Plan"}') as launch, \
                    patch.object(roles, "git", return_value=HEAD) as git:
                report = roles.scheduled_run("architect")
                self.assertEqual("publication_blocked", report["status"])
                self.assertIn("App repository unavailable", report["reason"])
                path = Path(report["report"])
                original = path.read_bytes()
                expected = f"Repository revision `{HEAD}`\n\nPlan\n".encode()
                self.assertEqual(expected, original)
                publisher.side_effect = None
                publisher.return_value = url

                project_app_settings(app_settings, "example/other")
                current = (manifest, OLD_HEAD)
                with self.assertRaisesRegex(WorkflowError, "receipt for the configured destination"):
                    roles.retry_report(path.name)
                project_app_settings(app_settings)
                path.write_bytes(b"edited")
                with self.assertRaisesRegex(WorkflowError, "bytes do not match"):
                    roles.retry_report(path.name)
                path.write_bytes(original)
                git.return_value = OLD_HEAD
                with self.assertRaisesRegex(WorkflowError, "trusted ancestor"):
                    roles.retry_report(path.name)
                publisher.assert_called_once()
                git.return_value = HEAD
                self.assertEqual({"status": "published", "url": url}, roles.retry_report(path.name))
                git.assert_called_with(root, "merge-base", HEAD, OLD_HEAD)
                self.assertEqual(publisher.call_args_list[0], publisher.call_args_list[1])
                launch.assert_called_once()

    def test_scheduled_plain_architect_keeps_report_when_wiki_opt_in_is_revoked(self):
        plain = {"mode": "repository", "slug": "source", "workspace": {}}
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve() / "source"
            root.mkdir()
            with project.installation_lock(root, external=True) as home:
                project.bind_workspace(root, home)
            app_settings = bound_app_settings(home)

            def launch(*args, **kwargs):
                app_settings.unlink()
                return '{"type":"result","exit_code":0,"text":"Plan"}'

            with patch.object(roles, "hermes_home", return_value=home), \
                    patch.object(roles, "policy_and_revision", return_value=(plain, HEAD)), \
                    patch.object(roles, "command", side_effect=launch), \
                    patch.object(roles, "publish_wiki_report") as publisher:
                result = roles.scheduled_run("architect")
                self.assertEqual("publication_blocked", result["status"])
                self.assertIn("wiki destination changed", result["reason"])
                self.assertIn("Plan", Path(result["report"]).read_text())
                publisher.assert_not_called()

    def test_manifest_wiki_opt_in_replaces_branch_publisher_and_retry_never_redirects(self):
        manifest = {**MANIFEST, "slug": "example", "report_path": "reports",
                    "workspace": {**MANIFEST["workspace"], "base_branch": "develop"}}
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve() / "source"
            root.mkdir()
            with project.installation_lock(root, external=True) as home:
                project.bind_workspace(root, home)
            wiki_settings(home, "docs/reports")
            url = "https://github.com/docs/reports/wiki/page"
            branch = Mock()
            with patch.dict(sys.modules, {"publication": SimpleNamespace(publish_report=branch)}), \
                    patch.object(project, "approved_ref", return_value="refs/remotes/origin/main"), \
                    patch.object(roles, "hermes_home", return_value=home), \
                    patch.object(roles, "policy_and_revision", return_value=(manifest, HEAD)), \
                    patch.object(roles, "git", side_effect=["https://github.com/example/project.git", "", HEAD]), \
                    patch.object(roles, "command", return_value='{"type":"result","exit_code":0,"text":"Plan"}') as launch, \
                    patch.object(roles, "publish_wiki_report", return_value=url) as wiki:
                report = roles.scheduled_run("architect")
                self.assertEqual("published", report["status"])
                self.assertEqual(url, report["url"])
                self.assertIn(f"https://github.com/example/project/commit/{HEAD}", report["report"])
                name = wiki.call_args.args[1]
                self.assertEqual(("docs/reports", name, report["report"].encode()), wiki.call_args.args)
                self.assertEqual({"status": "published", "url": url}, roles.retry_report(name))
                self.assertEqual(wiki.call_args_list[0], wiki.call_args_list[1])
                (home / "kanban-workflow/architect-wiki.yaml").unlink()
                with self.assertRaisesRegex(WorkflowError, "receipt for the configured destination"):
                    roles.retry_report(name)
                self.assertEqual(2, wiki.call_count)
                branch.assert_not_called()
                launch.assert_called_once()

    def test_wiki_opt_in_requires_private_host_file_and_owner_repository(self):
        with TemporaryDirectory() as temporary:
            home = Path(temporary).resolve()
            self.assertIsNone(roles.architect_wiki_repository(home))
            wiki_settings(home, "https://github.com/docs/reports")
            with self.assertRaisesRegex(WorkflowError, "GitHub owner/repo"):
                roles.architect_wiki_repository(home)
            wiki_settings(home, "docs/reports")
            path = home / "kanban-workflow/architect-wiki.yaml"
            path.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "operator with mode 0600"):
                roles.architect_wiki_repository(home)

    def test_bound_wiki_reads_live_app_settings_without_falling_back_to_legacy(self):
        with TemporaryDirectory() as temporary:
            home = Path(temporary).resolve() / ".hermes-local"
            wiki_settings(home, "legacy/wiki")
            self.assertEqual("legacy/wiki", roles.architect_wiki_repository(home))
            path = bound_app_settings(home)
            self.assertEqual("example/shared", roles.architect_wiki_repository(home))
            project_app_settings(path, "Example/Other")
            self.assertEqual("example/other", roles.architect_wiki_repository(home))
            project_app_settings(path, wiki=False)
            self.assertIsNone(roles.architect_wiki_repository(home))
            path.write_text("{", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "valid YAML"):
                roles.architect_wiki_repository(home)
            path.unlink()
            self.assertIsNone(roles.architect_wiki_repository(home))

    def test_app_only_project_settings_keep_the_default_worker_sandbox(self):
        import kanban
        import worker_sandbox

        with TemporaryDirectory() as temporary:
            home = Path(temporary).resolve() / ".hermes-local"
            bound_app_settings(home)
            with patch.object(kanban, "hermes_home", return_value=home):
                self.assertEqual(worker_sandbox.DEFAULT_POLICY, kanban.worker_sandbox_policy())

    def test_app_gh_cli_reads_bound_settings_again_on_each_command(self):
        with TemporaryDirectory() as temporary:
            home = Path(temporary).resolve() / ".hermes-local"
            path = bound_app_settings(home)
            key = home / github_app.PROJECT_KEY
            key.parent.mkdir(mode=0o700)
            key.touch(mode=0o600)

            def invoke_cli(arguments):
                with patch.object(sys, "argv", arguments[1:]):
                    return github_app.main()

            with patch.object(roles, "hermes_home", return_value=home), \
                    patch.object(roles, "command", side_effect=invoke_cli), patch.object(github_app, "gh") as gh:
                self.assertEqual(0, roles.app_gh("example/shared", "pr", "ready", "8"))
                self.assertEqual("workflow-app", gh.call_args.args[0]["slug"])
                self.assertEqual(str(key), gh.call_args.args[0]["private_key"])
                project_app_settings(path, "example/other", slug="renamed-app")
                self.assertEqual(0, roles.app_gh("example/other", "pr", "ready", "8"))
                self.assertEqual("renamed-app", gh.call_args.args[0]["slug"])
                self.assertEqual(["example/other"], gh.call_args.args[0]["repositories"])
                path.unlink()
                with patch("sys.stderr", new_callable=StringIO) as error:
                    self.assertEqual(1, roles.app_gh("example/other", "pr", "ready", "8"))
                self.assertIn("has no github-app.yaml", error.getvalue())
                self.assertEqual(2, gh.call_count)

    def test_scheduled_role_uses_a_clean_context_outside_the_dirty_workspace(self):
        manifest = {**MANIFEST, "slug": "example"}
        with TemporaryDirectory() as temporary:
            workspace = Path(temporary).resolve() / "workspace"
            workspace.mkdir()
            (workspace / "AGENTS.md").write_text("UNAPPROVED LOCAL DIRECTIONS")
            with project.installation_lock(workspace, external=True) as home:
                project.bind_workspace(workspace, home)
            state = home / "kanban-workflow" / "coordinator-scheduled-session.json"
            roles.save(state, {"session_id": "old-gateway-session", "cwd": str(workspace)})

            launches = []

            def launch(argv, *, cwd, env, timeout):
                self.assertFalse(cwd.is_relative_to(workspace))
                self.assertFalse((cwd / "AGENTS.md").exists())
                self.assertEqual(argv[argv.index("--in") + 1], str(cwd))
                self.assertNotIn("--no-restore-cwd", argv)
                self.assertEqual(argv[argv.index("--toolsets") + 1], roles.ROLE_TOOLSETS)
                self.assertEqual(argv[argv.index("--skills") + 1], "hermes-kanban-coordinator")
                self.assertNotIn(cwd, launches)
                self.assertTrue({"--resume", "--continue", "--create-if-missing"}.isdisjoint(argv))
                launches.append(cwd)
                self.assertEqual(env["TERMINAL_CWD"], str(cwd))
                self.assertEqual(env["HERMES_KANBAN_APPROVED_SHA"], HEAD)
                self.assertEqual(env["HERMES_KANBAN_HOME"], str(home))
                self.assertEqual(env["HERMES_KANBAN_WORKSPACE"], str(workspace))
                self.assertEqual(HEAD, roles.scheduled_revision(home, "coordinator"))
                return '{"type":"result","exit_code":0,"text":"Reconciled the board","session_id":"gateway-session-id"}'

            with patch.object(project, "approved_ref", return_value="refs/remotes/origin/main"), \
                    patch.object(roles, "hermes_home", return_value=home), \
                    patch.object(roles, "lock", return_value=nullcontext(object())), \
                    patch.object(roles, "policy_and_revision", return_value=(manifest, HEAD)), \
                    patch.object(roles, "git", side_effect=["https://github.com/example/project.git", ""] * 2) as git, \
                    patch.object(roles, "read_quota", return_value={"windows": []}), \
                    patch.object(roles, "command", side_effect=launch):
                self.assertEqual(roles.scheduled_run("coordinator")["status"], "reconciled")
                self.assertEqual(roles.scheduled_run("coordinator")["status"], "reconciled")
            self.assertEqual(2, len(launches))
            self.assertTrue(all(not path.exists() for path in launches))
            self.assertEqual("old-gateway-session", roles.load(state)["session_id"])
            self.assertIsNone(roles.scheduled_revision(home, "coordinator"))
            self.assertTrue(all(call.args[0] == workspace for call in git.call_args_list))

    def test_nightly_memory_review_uses_four_fresh_memory_only_chats_and_reports_failures(self):
        with TemporaryDirectory() as temporary, patch.dict(os.environ):
            parent = Path(temporary).resolve()
            workspace = parent / "workspace"
            workspace.mkdir()
            with project.installation_lock(workspace, external=True) as home:
                project.bind_workspace(workspace, home)
            workprompts.register(home, workprompts.initialize(parent / "project-workflow"))
            os.environ["HERMES_KANBAN_APPROVED_SHA"] = HEAD
            launches = {}

            def launch(argv, *, cwd, env, timeout):
                self.assertEqual(["hermes", "-p"], argv[:2])
                profile = argv[2]
                self.assertFalse(cwd.is_relative_to(workspace))
                self.assertEqual(str(cwd), env["TERMINAL_CWD"])
                self.assertEqual("0", env["HERMES_ENABLE_PROJECT_PLUGINS"])
                self.assertNotIn("HERMES_KANBAN_APPROVED_SHA", env)
                self.assertEqual(roles.MEMORY_TOOLSET, argv[argv.index("--toolsets") + 1])
                self.assertIn("--oneshot", argv)
                self.assertTrue({"--resume", "--continue", "--skills"}.isdisjoint(argv))
                self.assertIn("Consolidate duplicates", argv[-1])
                launches[profile] = cwd
                if profile == "developer":
                    raise WorkflowError("Model unavailable")
                return '{"type":"result","exit_code":0,"text":"Memory reviewed"}'

            with patch.object(roles, "hermes_home", return_value=home), \
                    patch.object(roles, "command", side_effect=launch), \
                    patch.object(sys, "argv", ["roles.py", "refresh-memory"]), redirect_stdout(StringIO()) as output:
                self.assertEqual(1, roles.main())
            self.assertEqual(["architect", "coordinator", "developer", "reviewer"], list(launches))
            self.assertEqual(4, len(set(launches.values())))
            self.assertTrue(all(not path.exists() for path in launches.values()))
            self.assertIn("developer (blocked) | Model unavailable", output.getvalue())
            self.assertIn("reviewer (completed) | Memory reviewed", output.getvalue())

    def test_gateway_role_tools_receive_pin_and_unknown_result_preserves_it(self):
        with TemporaryDirectory() as temporary, patch.dict(os.environ):
            home = Path(temporary).resolve()
            workspace = home / "workspace"
            os.environ.pop("HERMES_KANBAN_APPROVED_SHA", None)
            with patch.object(roles, "command", side_effect=WorkflowError("Chat timed out")) as chat:
                with self.assertRaisesRegex(WorkflowError, "Chat timed out"):
                    roles.scheduled_chat(home, workspace, "coordinator", HEAD, "Reconcile", {})
                with self.assertRaisesRegex(WorkflowError, "previous coordinator pass did not confirm completion"):
                    roles.scheduled_chat(home, workspace, "coordinator", OLD_HEAD, "Reconcile", {})
                chat.assert_called_once()

            def scoped_action(args):
                self.assertEqual("coordinator", args.role)
                self.assertEqual(HEAD, os.environ["HERMES_KANBAN_APPROVED_SHA"])
                return {"revision": HEAD}

            with patch.object(roles, "hermes_home", return_value=home), \
                    patch.object(sys, "argv", ["roles.py", "--role", "coordinator", "project"]), \
                    patch.object(roles, "perform", side_effect=scoped_action), redirect_stdout(StringIO()):
                self.assertEqual(0, roles.main())

    def test_report_retry_reuses_approved_ancestor_and_preserves_exact_bytes(self):
        manifest = {**MANIFEST, "slug": "example", "report_path": "reports",
                    "workspace": {**MANIFEST["workspace"], "base_branch": "develop"}}
        name = "Architect-20261201T120000Z.md"
        publish = Mock(return_value="https://github.com/example/project/blob/sha/reports/report.md")
        metadata = {"revision": OLD_HEAD, "destination": roles.report_destination(manifest)}
        with TemporaryDirectory() as temporary, \
                patch.object(roles, "hermes_home", return_value=Path(temporary).resolve()), \
                patch.object(roles, "lock", return_value=nullcontext(object())), \
                patch.dict(sys.modules, {"publication": SimpleNamespace(publish_report=publish)}), \
                patch.object(roles, "policy_and_revision", return_value=(manifest, HEAD)), \
                patch.object(roles, "git", return_value=OLD_HEAD), \
                patch.object(roles, "load", return_value=metadata), \
                patch.object(Path, "read_bytes", return_value=b"saved report\\n"):
            self.assertEqual(roles.retry_report(name)["status"], "published")
        publish.assert_called_once_with(manifest, OLD_HEAD, name, b"saved report\\n")

    def test_retarget_changes_only_app_draft_base_after_verified_merge(self):
        parent = {"card": "t_b", "pr_url": URL.replace("42", "41"), "head_sha": OLD_HEAD, "branch": "kanban/t_b"}
        component = {"pr_url": URL, "head_sha": HEAD, "published_head_sha": HEAD,
                     "stack_parent": "t_b", "stack_base": parent}
        card = {"task": {"status": "blocked"},
                "runs": [{"id": 4, "profile": "developer", "outcome": "review_requested",
                          "metadata": {"pull_requests": [component]}}]}
        calls = []
        remote_base = parent["branch"]
        comparison = "diverged"

        def api(endpoint, token, payload=None, *, method=None):
            nonlocal remote_base
            if "/compare/" in endpoint:
                return {"status": comparison}
            if method == "PATCH":
                calls.append(payload)
                remote_base = payload["base"]
                return {}
            return {"state": "open", "draft": True, "html_url": URL,
                    "head": {"sha": HEAD, "ref": "kanban/t_a", "repo": {"full_name": "example/project"}},
                    "base": {"ref": remote_base, "repo": {"full_name": "example/project"}},
                    "user": {"login": "example-app[bot]", "type": "Bot"}}

        app = SimpleNamespace(load_config=lambda: {"slug": "example-app"},
                              installation_token=lambda *a, **k: "test", api=api)
        publisher = SimpleNamespace(branch_sha=lambda *a: HEAD)
        args = roles.parser().parse_args(["--role", "coordinator", "retarget", "t_a", URL])
        with patch.dict(sys.modules, {"github_app": app, "publication": publisher}), \
                patch("kanban.verified_stack_base", return_value={**parent, "merge_sha": OLD_HEAD}), \
                patch.object(roles, "policy", return_value=MANIFEST), \
                patch.object(roles, "show", return_value=card), \
                patch.object(roles, "lock", return_value=nullcontext()):
            with self.assertRaisesRegex(WorkflowError, "merge is absent"):
                roles.perform(args)
            self.assertEqual(calls, [])
            comparison = "ahead"
            self.assertTrue(roles.perform(args)["changed"])
            self.assertFalse(roles.perform(args)["changed"])
        self.assertEqual(calls, [{"base": "develop"}])

    def test_archive_rechecks_every_accepted_pull_request(self):
        args = roles.parser().parse_args(["archive", "t_a"])
        card = reviewed_card()
        secondary = URL.replace("42", "43")
        card["task"]["body"] += f"- <{secondary}>\n"
        card["runs"][0]["metadata"]["approved_prs"][secondary] = OLD_HEAD
        card["runs"][1]["metadata"]["pull_requests"].append({"pr_url": secondary})
        with patch.object(roles, "policy", return_value=MANIFEST), \
                patch.object(roles, "lock", return_value=nullcontext()), \
                patch.object(roles, "show", return_value=card), \
                patch.object(roles, "inspect_release", side_effect=[("example/project", "42", {}), WorkflowError("not merged")]) as gate, \
                patch.object(roles, "kanban") as native:
            with self.assertRaisesRegex(WorkflowError, "not merged"):
                roles.release(args)
        self.assertEqual(gate.call_count, 2)
        native.assert_not_called()


if __name__ == "__main__":
    unittest.main()
