# Copyright (c) 2026

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import install
import project
import workprompts


MANIFEST = {
    "version": 1,
    "slug": "example",
    "name": "Example project",
    "board": "example",
    "workspace": {"url": "example/workspace"},
    "repositories": [
        {"path": "component", "url": "example/component-fork", "source_url": "upstream/component"},
    ],
    "authoritative_docs": ["AGENTS.md"],
}


def git(workspace, *args):
    return subprocess.run(
        ["git", "-C", str(workspace), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


def checkout(path, remote):
    path.mkdir(exist_ok=True)
    git(path, "init", "-b", "main")
    git(path, "config", "user.email", "test@example.com")
    git(path, "config", "user.name", "Hermes test")
    git(path, "config", "commit.gpgsign", "false")
    git(path, "config", "core.hooksPath", "/dev/null")
    git(path, "commit", "--allow-empty", "-m", "Create repository")
    git(path, "remote", "add", "origin", remote)


class InstallerWizardTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.template = root / "template"
        self.template.mkdir()
        self.workspace = root / "workspace"
        self.installed_workspace = root / project.WORKSPACE_NAME
        checkout(self.workspace, "git@github.com:example/workspace.git")
        git(self.workspace, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.workspace, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        git(self.workspace, "checkout", "-b", "project/definition")
        (self.workspace / project.MANIFEST_FILE).write_text(json.dumps(MANIFEST))
        (self.workspace / "AGENTS.md").write_text("Approved project instructions.\n")
        git(self.workspace, "add", ".")
        git(self.workspace, "commit", "-m", "Add project definition")
        self.ref = "refs/remotes/origin/project/definition"
        git(self.workspace, "update-ref", self.ref, "HEAD")
        git(self.workspace, "checkout", "main")

    def run_installer(self, argv, answers=(), *, tty=True, clone=None, managed=False):
        output = StringIO()
        with ExitStack() as stack:
            stack.enter_context(patch.object(install, "TEMPLATE", self.template))
            parent = str(self.template.parent) if managed else ""
            stack.enter_context(patch.dict(os.environ, {"HERMES_INSTALL_PARENT": parent}))
            stack.enter_context(patch.object(sys.stdin, "isatty", return_value=tty))
            prompt = stack.enter_context(patch("builtins.input", side_effect=answers))
            install_call = stack.enter_context(patch.object(install, "install"))
            if clone is not None:
                stack.enter_context(patch.object(install, "clone_workspace", clone))
            stack.enter_context(redirect_stdout(output))
            stack.enter_context(redirect_stderr(StringIO()))
            self.assertEqual(0, install.main(argv))
        return prompt, install_call, output.getvalue()

    def test_discovers_plain_git_checkout_without_origin_and_offers_reuse(self):
        git(self.workspace, "remote", "remove", "origin")
        self.assertFalse((self.workspace / project.MANIFEST_FILE).exists())
        validate_git_workspace = install.validate_git_workspace

        def discover(workspace):
            self.assertTrue(sys.stdout.getvalue().startswith("Hermes Kanban Workflow setup\n"))
            return validate_git_workspace(workspace)

        with patch.object(install, "validate_git_workspace", side_effect=discover):
            prompt, install_call, output = self.run_installer([], ("",))
        self.assertIn(f"{self.workspace} (yes/no) [yes]", prompt.call_args.args[0])
        self.assertEqual(1, prompt.call_count)
        self.assertIn(f"{project.WORKSPACE_NAME}/ supplies code and any AGENTS.md instructions for card worktrees.", output)
        self.assertIn(f"Project workspace for card worktrees is {self.installed_workspace}.", output)
        self.assertIn(f"{self.template.parent} is the local Hermes instance root", output)
        self.assertIn(".hermes-local/ directory stores the runtime and state", output)
        self.assertIn(f"{self.template.name}/ holds the workflow, profiles, and skills shared across projects", output)
        install_call.assert_called_once_with(self.installed_workspace, None, "init", False, False, None, workprompts=None)

    def test_bootstrap_handoff_skips_intro_and_still_offers_detected_path(self):
        prompt, install_call, output = self.run_installer([], ("",), managed=True)
        self.assertNotIn("Hermes Kanban Workflow setup", output)
        self.assertNotIn("stores the runtime and state", output)
        self.assertIn(f"{self.workspace} (yes/no) [yes]", prompt.call_args.args[0])
        install_call.assert_called_once_with(self.installed_workspace, None, "init", False, False, None, workprompts=None)

    def test_default_and_registered_workprompts_are_excluded_from_source_discovery(self):
        parent = self.workspace.parent
        checkout(parent / "workprompts", "https://github.com/example/workprompts.git")
        checkout(parent / install.WORKPROMPTS_NAME, "https://github.com/example/workspace_prompts.git")
        separate = parent / "my-prompts"
        checkout(separate, "https://github.com/example/my-prompts.git")
        with project.installation_lock(self.workspace, external=True) as home:
            project.bind_workspace(self.workspace, home)
            workprompts.register(home, separate)
        prompt, install_call, output = self.run_installer([], ("no", "standalone"))
        self.assertIn("The project workflow prompts checkout", output)
        self.assertEqual(2, prompt.call_count)
        self.assertIn(str(self.workspace), prompt.call_args_list[0].args[0])
        self.assertIn("Project workspace (", prompt.call_args_list[1].args[0])
        install_call.assert_called_once_with(self.template, None, "init", False, True, None, workprompts=None)

    def test_in_checkout_legacy_runtime_excludes_its_custom_workprompts(self):
        prompts = self.workspace.parent / "aaa-prompts"
        checkout(prompts, "https://github.com/example/prompts.git")
        home = self.workspace / project.HOME_NAME
        pin = home / project.PROJECT_REF_FILE
        pin.parent.mkdir(parents=True)
        pin.write_text(self.ref + "\n")
        workprompts.register(home, prompts)
        prompt, install_call, _ = self.run_installer([], ("yes",))
        self.assertIn(f"{self.workspace} (yes/no)", prompt.call_args.args[0])
        install_call.assert_called_once_with(self.workspace, MANIFEST, "init", False, False, self.ref, workprompts=None)

    def test_workspace_name_ending_in_prompts_is_still_selectable(self):
        named = self.workspace.parent / "workspace_prompts"
        self.workspace.rename(named)
        prompt, install_call, _ = self.run_installer([], ("yes",))
        self.assertIn(f"{named} (yes/no)", prompt.call_args.args[0])
        install_call.assert_called_once_with(self.installed_workspace, None, "init", False, False, None, workprompts=None)

    def test_orphan_conventionally_named_prompts_checkout_is_not_offered(self):
        prompts = self.workspace.parent / "old_source_prompts"
        workprompts.initialize(prompts)
        prompt, install_call, _ = self.run_installer([], ("no", "standalone"))
        self.assertIn(str(self.workspace), prompt.call_args_list[0].args[0])
        self.assertIn("Project workspace (", prompt.call_args_list[1].args[0])
        install_call.assert_called_once_with(self.template, None, "init", False, True, None, workprompts=None)

    def test_explicit_prompts_ssh_url_is_preserved_in_the_wizard(self):
        url = "git@github.com:example/prompts.git"
        prompt, install_call, _ = self.run_installer(["--workprompts", url], ("yes",))
        self.assertIn(str(self.workspace), prompt.call_args.args[0])
        install_call.assert_called_once_with(self.installed_workspace, None, "init", False, False, None, workprompts=url)

    def test_explicit_workprompts_path_can_be_used_with_the_interactive_wizard(self):
        path = self.workspace.parent / "recorded-prompts"
        checkout(path, "https://github.com/example/recorded-prompts.git")
        prompt, install_call, _ = self.run_installer(["--workprompts", str(path)], ("yes",))
        self.assertIn(str(self.workspace), prompt.call_args.args[0])
        install_call.assert_called_once_with(self.installed_workspace, None, "init", False, False, None, workprompts=path)

    def test_explicit_project_ref_keeps_bootstrap_in_interactive_wizard(self):
        with patch.object(install, "ensure_project_ref") as fetch:
            prompt, install_call, _ = self.run_installer(["--project-ref", self.ref], ("yes",), managed=True)
        self.assertIn(str(self.workspace), prompt.call_args.args[0])
        fetch.assert_called_once_with(self.installed_workspace, self.ref)
        install_call.assert_called_once_with(self.installed_workspace, MANIFEST, "init", False, False, self.ref,
                                             workprompts=None)

    def test_existing_manifest_deployment_keeps_its_pinned_ref_without_prompting(self):
        git(self.workspace, "update-ref", "refs/remotes/origin/main", self.ref)
        pin = self.workspace / project.HOME_NAME / project.PROJECT_REF_FILE
        pin.parent.mkdir(parents=True)
        pin.write_text(self.ref + "\n")
        prompt, install_call, _ = self.run_installer([], ("",))
        self.assertEqual(1, prompt.call_count)
        install_call.assert_called_once_with(self.workspace, MANIFEST, "init", False, False, self.ref, workprompts=None)

    def test_rejecting_detected_workspace_allows_standalone(self):
        prompt, install_call, _ = self.run_installer([], ("no", "standalone"))
        self.assertEqual(2, prompt.call_count)
        self.assertNotIn(str(self.workspace), prompt.call_args_list[1].args[0])
        install_call.assert_called_once_with(self.template, None, "init", False, True, None, workprompts=None)

    def test_rejected_checkout_is_excluded_and_github_choice_is_independent(self):
        alias = self.workspace.parent / "workspace-alias"
        alias.symlink_to(self.workspace, target_is_directory=True)
        component = self.workspace / "component"
        checkout(component, "https://github.com/Other/Component.git")
        rejected = [self.workspace, alias, component]
        case_alias = self.workspace.with_name(self.workspace.name.upper())
        if case_alias.exists():
            rejected.append(case_alias)
        downloaded = self.installed_workspace

        def clone(parent, url, select_ref):
            self.assertEqual(self.workspace.parent, parent)
            self.assertEqual("https://github.com/Other/Project.git", url)
            git(parent, "clone", "--branch", "project/definition", str(self.workspace), str(downloaded))
            git(downloaded, "remote", "set-url", "origin", url)
            return downloaded

        prompt, install_call, _ = self.run_installer(
            [], ("no", *map(str, rejected), "", "Other/Project"), clone=clone,
        )
        self.assertIn(str(self.workspace), prompt.call_args_list[0].args[0])
        for call in prompt.call_args_list[1:-1]:
            self.assertIn("[clone]", call.args[0])
            self.assertNotIn(str(self.workspace), call.args[0])
        self.assertNotIn("[", prompt.call_args_list[-1].args[0])
        install_call.assert_called_once_with(downloaded, None, "init", False, False, None, workprompts=None)

    def test_download_falls_back_to_first_origin_branch_in_refname_order(self):
        first = "refs/remotes/origin/earlier"
        git(self.workspace, "symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
        git(self.workspace, "update-ref", "-d", "refs/remotes/origin/main")
        git(self.workspace, "update-ref", first, self.ref)
        with patch("builtins.input", return_value="") as prompt, redirect_stdout(StringIO()):
            self.assertEqual(first, install.select_download_ref(self.workspace, self.workspace))
        self.assertIn("[earlier]", prompt.call_args.args[0])

    def test_standalone_is_default_with_no_sibling_git_checkout(self):
        (self.workspace / ".git").rename(self.workspace / ".git-fixture")
        prompt, install_call, _ = self.run_installer([], ("",))
        self.assertIn("[standalone]", prompt.call_args.args[0])
        install_call.assert_called_once_with(self.template, None, "init", False, True, None, workprompts=None)

    def test_non_tty_no_arguments_skips_workspace_prompt(self):
        prompt, install_call, _ = self.run_installer([], tty=False)
        prompt.assert_not_called()
        install_call.assert_called_once_with(self.template, None, "init", False, True, None, workprompts=None)

    def test_update_and_check_default_to_the_bound_sibling(self):
        with project.installation_lock(self.workspace, external=True) as home:
            project.bind_workspace(self.workspace, home)
            pin = home / project.PROJECT_REF_FILE
            pin.write_text(self.ref + "\n")
        for mode in ("update", "check"):
            with self.subTest(mode=mode):
                prompt, install_call, _ = self.run_installer([mode])
                prompt.assert_not_called()
                install_call.assert_called_once_with(self.workspace, MANIFEST, mode, False, False, self.ref, workprompts=None)

    def test_wizard_prefers_fixed_workspace_over_an_unrelated_earlier_sibling(self):
        checkout(self.workspace.parent / ".earlier-checkout", "example/unrelated")
        self.workspace.rename(self.installed_workspace)
        prompt, install_call, _ = self.run_installer([], ("yes",), managed=True)
        self.assertIn(f"{self.installed_workspace} (yes/no)", prompt.call_args.args[0])
        install_call.assert_called_once_with(self.installed_workspace, None, "init", False, False, None,
                                             workprompts=None)

    def test_explicit_init_only_uses_manifest_when_requested(self):
        git(self.workspace, "checkout", "project/definition")
        for options, manifest, ref in (
            (["--non-interactive"], None, None),
            (["--project-ref", self.ref], MANIFEST, self.ref),
        ):
            with self.subTest(options=options):
                prompt, install_call, _ = self.run_installer(["init", str(self.workspace), *options])
                prompt.assert_not_called()
                install_call.assert_called_once_with(
                    self.installed_workspace, manifest, "init", "--non-interactive" in options, False, ref,
                    workprompts=None,
                )

    def test_explicit_init_imports_the_selected_branch_and_preserves_local_changes_in_source(self):
        git(self.workspace, "checkout", "project/definition")
        (self.workspace / "AGENTS.md").write_text("Uncommitted source instructions.\n")
        original = git(self.workspace, "rev-parse", "HEAD")
        before = git(self.workspace, "status", "--porcelain")
        _, install_call, output = self.run_installer(["init", str(self.workspace), "--non-interactive"], tty=False)
        install_call.assert_called_once_with(self.installed_workspace, None, "init", True, False, None, workprompts=None)
        self.assertIn(f"Uncommitted changes stay at {self.workspace}", output)
        self.assertEqual("project/definition", git(self.installed_workspace, "branch", "--show-current"))
        self.assertEqual(original, git(self.installed_workspace, "rev-parse", "HEAD"))
        self.assertEqual("Approved project instructions.", (self.installed_workspace / "AGENTS.md").read_text().strip())
        self.assertEqual(before, git(self.workspace, "status", "--porcelain"))
        self.assertEqual(original, git(self.workspace, "rev-parse", "HEAD"))
        self.assertNotEqual(git(self.workspace, "rev-parse", "--path-format=absolute", "--git-common-dir"),
                            git(self.installed_workspace, "rev-parse", "--path-format=absolute", "--git-common-dir"))

    def test_explicit_init_from_deployed_template_imports_external_source_without_reusing_its_home(self):
        outside = self.workspace.parent / "outside"
        outside.mkdir()
        source = outside / "other-project"
        self.workspace.rename(source)
        with project.installation_lock(source, external=True) as home:
            project.bind_workspace(source, home)
            marker = home / project.PLAIN_REPOSITORY_FILE
            marker.write_text(json.dumps({"slug": "other", "name": "Other", "board": "default"}))
        original = marker.read_bytes()
        hidden = self.template.with_name(install.TEMPLATE_NAME)
        self.template.rename(hidden)
        self.template = hidden
        _, install_call, _ = self.run_installer(["init", str(source), "--non-interactive"], tty=False)
        install_call.assert_called_once_with(self.installed_workspace, None, "init", True, False, None, workprompts=None)
        self.assertEqual(original, marker.read_bytes())
        self.assertEqual(project.bound_workspace(home), source)
        self.assertFalse((outside / project.WORKSPACE_NAME).exists())

    def test_implicit_update_and_check_use_a_bound_plain_checkout(self):
        with project.installation_lock(self.workspace, external=True) as home:
            project.bind_workspace(self.workspace, home)
            (home / project.PLAIN_REPOSITORY_FILE).write_text(json.dumps({
                "slug": "workspace", "name": "Workspace", "board": "default",
            }))
        git(self.workspace, "checkout", "project/definition")
        for mode in ("update", "check"):
            with self.subTest(mode=mode):
                prompt, install_call, _ = self.run_installer([mode])
                prompt.assert_not_called()
                install_call.assert_called_once_with(self.workspace, None, mode, False, False, None, workprompts=None)


class DashboardSetupTest(unittest.TestCase):
    def test_prompts_for_ssh_with_an_optional_client_forwarding_port(self):
        for forwarded in ("", "9124"):
            with self.subTest(forwarded=forwarded):
                settings = {}
                with patch.object(install, "ssh_defaults", return_value=("hermes.example.com", 2222, "operator")):
                    with patch("builtins.input", side_effect=("ssh", "", "", "", forwarded)) as prompts:
                        install.select_dashboard(settings)
                self.assertEqual(5, prompts.call_count)
                self.assertIn("Forwarded port on your client (optional)", prompts.call_args.args[0])
                self.assertEqual("ssh", settings["HERMES_DASHBOARD_ACCESS"])
                self.assertEqual("hermes.example.com", settings["HERMES_DASHBOARD_SSH_HOST"])
                self.assertEqual("operator", settings["HERMES_DASHBOARD_SSH_USER"])
                self.assertEqual("2222", settings["HERMES_DASHBOARD_SSH_PORT"])
                self.assertEqual(forwarded, settings.get("HERMES_DASHBOARD_FORWARD_PORT", ""))
                self.assertNotIn("HERMES_DASHBOARD_PORT", settings)


class InstallNextStepsTest(unittest.TestCase):
    def test_uses_env_script_for_all_deployment_layouts(self):
        for layout in ("standalone", "bound sibling", "explicit workspace"):
            with self.subTest(layout=layout), tempfile.TemporaryDirectory() as temporary:
                parent = Path(temporary).resolve()
                template = parent / "Hermes Template"
                workspace = template if layout == "standalone" else parent / "Project Workspace"
                template.mkdir()
                workspace.mkdir(exist_ok=True)
                (workspace / ".envrc").touch()
                if layout == "bound sibling":
                    with project.installation_lock(workspace, external=True) as home:
                        project.bind_workspace(workspace, home)
                settings_file = project.deployment_home(workspace) / "dashboard.env"
                output = StringIO()
                env = {"DIRENV_FILE": str(workspace / ".envrc"), "DIRENV_DIFF": "active"}
                with patch.object(install, "TEMPLATE", template), patch.dict(os.environ, env), redirect_stdout(output):
                    launcher = install.install_root_launcher(workspace, settings_file.parent)
                    install.show_next_steps(workspace, settings_file, layout != "standalone", launcher)
                instructions = output.getvalue()
                directory = parent if layout == "bound sibling" else template
                command = f"cd {shlex.quote(str(directory))} && ./env.sh"
                if layout == "explicit workspace":
                    command += f" '{workspace}'"
                self.assertIn(f"\n  {command}\n", instructions)
                self.assertNotIn("direnv", instructions)
                self.assertNotIn("PS1", instructions)
                self.assertNotIn("http://", instructions)
                self.assertNotIn("ssh -N", instructions)
                self.assertIn("hermes -p default auth status openai-codex", instructions)


class InstallRootLauncherTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "Install Root"
        self.template = self.root / ".hermes-kanban-workflow"
        self.workspace = self.root / "Project Workspace"
        self.home = self.root / project.HOME_NAME
        self.launcher = self.root / "env.sh"
        self.update_launcher = self.root / "update.sh"
        self.template.mkdir(parents=True)
        self.workspace.mkdir()
        template_env = self.template / "env.sh"
        template_env.write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$@\"\n")
        template_env.chmod(0o755)
        template_update = self.template / "update.sh"
        template_update.write_text("#!/usr/bin/env bash\nprintf '%s\\n' 'template update' \"$@\"\n")
        template_update.chmod(0o755)
        template_patch = patch.object(install, "TEMPLATE", self.template)
        template_patch.start()
        self.addCleanup(template_patch.stop)

    def test_launcher_dispatches_root_mode_and_is_idempotent(self):
        self.assertEqual(self.launcher, install.install_root_launcher(self.workspace, self.home))
        before = self.launcher.stat()
        self.assertIn(b'"$root"/.hermes-kanban-workflow/env.sh', self.launcher.read_bytes())
        self.assertEqual(self.launcher, install.install_root_launcher(self.workspace, self.home))
        self.assertEqual(before.st_ino, self.launcher.stat().st_ino)
        result = subprocess.run([str(self.launcher)], cwd=self.workspace, capture_output=True, text=True, check=True)
        self.assertEqual(["--deployment-root", str(self.root)], result.stdout.splitlines())

    def test_update_launcher_dispatches_to_template_and_forwards_arguments(self):
        self.assertEqual(self.update_launcher, install.install_root_launcher(self.workspace, self.home, script="update.sh"))
        before = self.update_launcher.stat()
        self.assertIn(b'"$root"/.hermes-kanban-workflow/update.sh', self.update_launcher.read_bytes())
        self.assertEqual(self.update_launcher, install.install_root_launcher(self.workspace, self.home, script="update.sh"))
        self.assertEqual(before.st_ino, self.update_launcher.stat().st_ino)
        result = subprocess.run(
            [str(self.update_launcher), "--ref", "project-aware-kanban"],
            cwd=self.workspace, capture_output=True, text=True, check=True,
        )
        self.assertEqual([
            "template update", "--deployment-root", str(self.root), "--ref", "project-aware-kanban",
        ], result.stdout.splitlines())

    def test_update_collision_keeps_existing_file_and_preserves_env_launcher(self):
        self.update_launcher.write_text("local update command\n")
        stderr = StringIO()
        with redirect_stderr(stderr):
            self.assertIsNone(install.install_root_launcher(self.workspace, self.home, script="update.sh"))
        self.assertIn("template update command", stderr.getvalue())
        self.assertEqual("local update command\n", self.update_launcher.read_text())
        self.assertEqual(self.launcher, install.install_root_launcher(self.workspace, self.home))

    def test_launcher_dispatches_to_a_template_in_a_separate_directory(self):
        external_template = self.root.parent / "Separate Template"
        self.template.rename(external_template)
        with patch.object(install, "TEMPLATE", external_template):
            self.assertEqual(self.launcher, install.install_root_launcher(self.workspace, self.home))
        result = subprocess.run([str(self.launcher)], cwd=self.root, capture_output=True, text=True, check=True)
        self.assertEqual(["--deployment-root", str(self.root)], result.stdout.splitlines())

    def test_existing_unrelated_file_and_symlink_are_preserved(self):
        other = self.root / "other.sh"
        other.write_text("other content\n")
        self.launcher.write_text("local content\n")
        stderr = StringIO()
        with redirect_stderr(stderr):
            self.assertIsNone(install.install_root_launcher(self.workspace, self.home))
        self.assertIn("already occupied", stderr.getvalue())
        self.assertEqual("local content\n", self.launcher.read_text())
        self.launcher.unlink()
        self.launcher.symlink_to(other)
        with redirect_stderr(StringIO()):
            self.assertIsNone(install.install_root_launcher(self.workspace, self.home))
        self.assertTrue(self.launcher.is_symlink())
        self.assertEqual("other content\n", other.read_text())

    def test_plain_init_binds_runtime_and_registers_existing_git_checkout(self):
        git(self.workspace, "init", "-b", "main")

        def register_workspace(workspace):
            self.assertEqual(self.workspace, workspace)
            self.assertEqual(self.workspace, project.bound_workspace(self.home))
            (self.home / project.PLAIN_REPOSITORY_FILE).write_text(json.dumps({
                "slug": "workspace", "name": "Workspace", "board": "default",
            }))
            return "plain-project"

        with ExitStack() as stack:
            for name in ("check_prerequisites", "check_hermes_features", "initialize_workflow", "hermes"):
                stack.enter_context(patch.object(install, name))
            refresh = stack.enter_context(patch.object(install, "refresh_workflow"))
            offer = stack.enter_context(patch.object(install, "offer_project_policy"))
            registration = stack.enter_context(patch.object(install, "register_workspace", side_effect=register_workspace))
            manifest_repos = stack.enter_context(patch.object(install, "prepare_repositories"))

            def ensure_cron(workspace):
                self.assertEqual(self.workspace, workspace)
                refresh.assert_called_once()
                registration.assert_called_once_with(workspace)
                return {"coordinator": "created", "architect": "created"}

            cron = stack.enter_context(patch.object(install, "ensure_default_jobs", side_effect=ensure_cron))
            output = stack.enter_context(redirect_stdout(StringIO()))
            install.install(self.workspace, None, "init", True, False, None)
        registration.assert_called_once_with(self.workspace)
        cron.assert_called_once_with(self.workspace)
        self.assertIn("Created the Coordinator cron job.", output.getvalue())
        self.assertIn("Created the Architect cron job.", output.getvalue())
        self.assertIn("start it to run the scheduled jobs", output.getvalue())
        manifest_repos.assert_not_called()
        for path in (".gitignore", project.MANIFEST_FILE):
            self.assertFalse((self.workspace / path).exists())
        self.assertFalse((self.home / project.PROJECT_REF_FILE).exists())
        prompts = workprompts.registered_repository(self.home)
        self.assertEqual(self.root / install.WORKPROMPTS_NAME, prompts)
        self.assertEqual(install.default_sandbox_policy(), json.loads(git(prompts, "show", "HEAD:codex-sandbox.json")))
        offer.assert_called_once()
        self.assertTrue(self.launcher.is_file())
        self.assertTrue(self.update_launcher.is_file())

    def test_update_migrates_existing_plain_deployment_without_registering_board_again(self):
        git(self.workspace, "init", "-b", "main")
        with project.installation_lock(self.workspace, external=True) as home:
            project.bind_workspace(self.workspace, home)
            binding = home / project.PLAIN_REPOSITORY_FILE
            binding.write_text(json.dumps({"slug": "workspace", "name": "Workspace", "board": "default"}))
        before = binding.read_bytes()
        with ExitStack() as stack:
            for name in ("check_prerequisites", "check_hermes_features", "check_managed_runtime", "refresh_workflow", "offer_project_policy"):
                stack.enter_context(patch.object(install, name))
            register = stack.enter_context(patch.object(install, "register_workspace"))
            protect = stack.enter_context(patch.object(install, "protect_if_deployed"))
            cron = stack.enter_context(patch.object(install, "ensure_default_jobs", return_value={
                "coordinator": "reused", "architect": "created",
            }))
            output = stack.enter_context(redirect_stdout(StringIO()))
            install.install(self.workspace, None, "update", True, False, None)
        register.assert_not_called()
        cron.assert_called_once_with(self.workspace)
        self.assertIn("Reused the Coordinator cron job.", output.getvalue())
        self.assertIn("Created the Architect cron job.", output.getvalue())
        self.assertIn("start it to run the scheduled jobs", output.getvalue())
        protect.assert_called_once_with(self.template, self.workspace, self.home)
        self.assertEqual(before, binding.read_bytes())
        prompts = workprompts.registered_repository(self.home)
        self.assertEqual(self.root / install.WORKPROMPTS_NAME, prompts)
        self.assertEqual(sorted(f"{role}.md" for role in install.ROLES), git(prompts, "ls-tree", "--name-only", "HEAD").splitlines())
        self.assertEqual("", git(self.workspace, "status", "--porcelain"))

    def test_check_reports_update_until_workprompts_are_configured(self):
        with project.installation_lock(self.workspace, external=True) as home:
            project.bind_workspace(self.workspace, home)
        with patch.object(install, "check_managed_runtime"), patch.object(install, "verify_workspace_registration",
                                                                        return_value="project") as verify:
            with self.assertRaisesRegex(ValueError, "No project workflow prompts checkout.*update"):
                install.check_deployment(self.workspace, None, None)
            verify.assert_not_called()
            with redirect_stdout(StringIO()):
                install.configure_workprompts(self.workspace, self.home, None, interactive=False)
            self.assertEqual("project", install.check_deployment(self.workspace, None, None))
            verify.assert_called_once_with(self.workspace)

    def test_local_workprompts_source_is_copied_into_the_fixed_checkout_without_changes(self):
        source = self.root / "existing prompts"
        checkout(source, "https://github.com/example/prompts.git")
        custom = {**install.default_sandbox_policy(), "filesystem": "read-only"}
        workprompts.initialize(source, sandbox_policy=custom)
        workprompts.edit_prompt(source, "architect", "My architect prompt\n")
        (source / "architect.md").write_text("My uncommitted draft\n")
        original = git(source, "rev-parse", "HEAD")
        before = git(source, "status", "--porcelain")
        with redirect_stdout(StringIO()):
            args = install.workprompts_request(source.as_uri())
            destination = install.configure_workprompts(self.workspace, self.home, args, interactive=False,
                                                        seed_sandbox=True)
            self.assertEqual(destination, install.configure_workprompts(self.workspace, self.home, source, interactive=False))
        self.assertEqual(self.root / install.WORKPROMPTS_NAME, destination)
        self.assertEqual(destination, workprompts.registered_repository(self.home))
        self.assertEqual(source.as_uri(), git(destination, "config", "remote.origin.url"))
        self.assertEqual(original, git(destination, "rev-parse", "HEAD"))
        self.assertEqual("My architect prompt", git(destination, "show", "HEAD:architect.md"))
        self.assertEqual(custom, json.loads(git(destination, "show", "HEAD:codex-sandbox.json")))
        self.assertEqual("My uncommitted draft\n", (source / "architect.md").read_text())
        self.assertEqual(before, git(source, "status", "--porcelain"))
        self.assertEqual(original, git(source, "rev-parse", "HEAD"))

    def test_occupied_fixed_workprompts_path_is_preserved(self):
        destination = self.root / install.WORKPROMPTS_NAME
        destination.mkdir()
        unrelated = destination / "local.txt"
        unrelated.write_text("Keep my file\n")
        with self.assertRaisesRegex(ValueError, "Git checkout root"):
            install.configure_workprompts(self.workspace, self.home, None, interactive=False)
        self.assertEqual("Keep my file\n", unrelated.read_text())
        self.assertIsNone(workprompts.recorded_repository(self.home))
        self.assertEqual([destination], list(self.root.glob(f"{install.WORKPROMPTS_NAME}*")))

    def test_existing_legacy_binding_does_not_move_to_the_new_default(self):
        legacy = workprompts.initialize(self.root / "workprompts")
        workprompts.register(self.home, legacy)
        with patch("builtins.input") as prompt:
            self.assertEqual(legacy, install.configure_workprompts(self.workspace, self.home, None, interactive=True))
        prompt.assert_not_called()
        self.assertFalse((self.root / install.WORKPROMPTS_NAME).exists())

    def test_fixed_workprompts_cannot_be_a_linked_source_or_template_worktree(self):
        checkout(self.workspace, "https://github.com/example/source.git")
        checkout(self.template, "https://github.com/example/template.git")
        destination = self.root / install.WORKPROMPTS_NAME
        for source in (self.workspace, self.template):
            with self.subTest(source=source):
                git(source, "worktree", "add", "--detach", str(destination), "HEAD")
                with self.assertRaisesRegex(ValueError, "separate Git repository"):
                    install.configure_workprompts(self.workspace, self.home, None, interactive=False)
                self.assertEqual("", git(destination, "ls-tree", "--name-only", "HEAD"))
                git(source, "worktree", "remove", str(destination))

    def test_standalone_install_leaves_cron_unconfigured(self):
        with ExitStack() as stack:
            for name in ("check_prerequisites", "check_hermes_features", "initialize_workflow", "refresh_workflow"):
                stack.enter_context(patch.object(install, name))
            cron = stack.enter_context(patch.object(install, "ensure_default_jobs"))
            stack.enter_context(redirect_stdout(StringIO()))
            install.install(self.template, None, "init", True, True, None)
        cron.assert_not_called()

    def test_project_init_and_update_install_both_launchers(self):
        for mode in ("init", "update"):
            with self.subTest(mode=mode), ExitStack() as stack:
                self.launcher.unlink(missing_ok=True)
                self.update_launcher.unlink(missing_ok=True)
                for name in ("check_prerequisites", "check_hermes_features", "validate_workspace", "initialize_workflow",
                             "prepare_repositories", "refresh_workflow", "check_managed_runtime", "hermes", "register", "offer_project_policy"):
                    stack.enter_context(patch.object(install, name))
                output = StringIO()
                stack.enter_context(redirect_stdout(output))
                stack.enter_context(patch.dict(os.environ, {"HERMES_DASHBOARD_PORT": "not a port"}))
                cron = stack.enter_context(patch.object(install, "ensure_default_jobs", return_value={
                    "coordinator": "reused", "architect": "reused",
                }))
                install.install(self.workspace, MANIFEST, mode, True, False, "refs/remotes/origin/main")
                cron.assert_called_once_with(self.workspace)
                self.assertEqual("HERMES_DASHBOARD_ACCESS=local\n", (self.home / "dashboard.env").read_text())
                self.assertTrue(self.launcher.is_file())
                self.assertTrue(self.update_launcher.is_file())
                self.assertIn(f"cd '{self.root}' && ./env.sh", output.getvalue())


class ModelSettingsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)

    def test_prompts_for_codex_immediately_after_the_developer_profile(self):
        output = StringIO()
        with patch("builtins.input", side_effect=("developer-model", "codex-model", "reviewer-model", "", "")) as prompt:
            with redirect_stdout(output):
                models, codex = install.model_settings(self.home, {}, False)
        self.assertIn("A Hermes profile is a named configuration for an agent role", output.getvalue())
        self.assertIn("The developer profile sends implementation jobs to a separate Codex agent", output.getvalue())
        self.assertEqual([
            "Hermes model for the developer profile [gpt-6.1-terra]: ",
            "Codex agent model for jobs from the developer profile [gpt-6.2-sol]: ",
            "Hermes model for the reviewer profile [gpt-6.2-sol]: ",
            "Hermes model for the coordinator profile [gpt-6.2-sol]: ",
            "Hermes model for the architect profile [gpt-6.2-sol]: ",
        ], [call.args[0] for call in prompt.call_args_list])
        self.assertEqual({
            "developer": "developer-model", "reviewer": "reviewer-model",
            "coordinator": "gpt-6.2-sol", "architect": "gpt-6.2-sol",
        }, models)
        self.assertEqual("codex-model", codex)

    def test_preserves_saved_profiles_and_codex_model(self):
        for role in ("developer", "reviewer", "coordinator"):
            config = self.home / "profiles" / role / "config.yaml"
            config.parent.mkdir(parents=True)
            config.touch()
        model_file = self.home / "kanban-workflow" / "default-codex-model"
        model_file.parent.mkdir()
        model_file.write_text("saved-codex\n")
        saved = {"developer": "saved-developer", "reviewer": None, "coordinator": "saved-coordinator"}
        with patch.object(install, "profile_model", side_effect=lambda home, role, env: saved[role]):
            with patch("builtins.input", return_value="architect-model") as prompt, redirect_stdout(StringIO()):
                models, codex = install.model_settings(self.home, {}, False)
        prompt.assert_called_once_with("Hermes model for the architect profile [gpt-6.2-sol]: ")
        self.assertEqual({
            "developer": "saved-developer", "reviewer": "gpt-6.2-sol",
            "coordinator": "saved-coordinator", "architect": "architect-model",
        }, models)
        self.assertEqual("saved-codex", codex)

    def test_non_interactive_uses_model_defaults_without_prompting(self):
        output = StringIO()
        with patch("builtins.input") as prompt, redirect_stdout(output):
            models, codex = install.model_settings(self.home, {}, True)
        prompt.assert_not_called()
        self.assertEqual("", output.getvalue())
        self.assertEqual(install.ROLES, models)
        self.assertEqual("gpt-6.2-sol", codex)


class ProjectTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name).resolve()
        checkout(self.workspace, "git@github.com:example/workspace.git")
        (self.workspace / ".gitignore").write_text("/.hermes-local/\n/.worktrees/\n/component/\n")
        (self.workspace / project.MANIFEST_FILE).write_text(json.dumps(MANIFEST))
        (self.workspace / "AGENTS.md").write_text("Approved project instructions.\n")
        git(self.workspace, "add", ".")
        git(self.workspace, "commit", "-m", "Add approved project policy")
        self.revision = git(self.workspace, "rev-parse", "HEAD")
        git(self.workspace, "update-ref", "refs/remotes/origin/main", self.revision)
        checkout(self.workspace / "component", "https://github.com/upstream/component.git")

    def test_reads_only_the_approved_manifest_and_docs(self):
        git(self.workspace, "checkout", "-b", "feature")
        (self.workspace / project.MANIFEST_FILE).write_text('{"version": 999}')
        git(self.workspace, "add", project.MANIFEST_FILE)
        git(self.workspace, "commit", "-m", "Feature changes manifest")
        (self.workspace / "AGENTS.md").write_text("Dirty local edit")
        manifest, revision = project.approved_manifest(self.workspace)
        self.assertEqual(MANIFEST, manifest)
        self.assertEqual(self.revision, revision)
        self.assertEqual("Approved project instructions.\n", project.approved_file(self.workspace, revision, "AGENTS.md"))

    def test_keeps_component_checkout_origin_separate_from_publication_target(self):
        project.validate_workspace(self.workspace, MANIFEST)
        project.prepare_repositories(self.workspace, MANIFEST)
        git(self.workspace / "component", "remote", "set-url", "origin", "https://github.com/example/component-fork")
        with self.assertRaisesRegex(ValueError, "must have origin upstream/component"):
            project.prepare_repositories(self.workspace, MANIFEST)

    def test_manifest_rejects_nonportable_paths_and_credentials(self):
        for path in ("/tmp/component", "../component", ".hermes-local/inner", "component/../other", "dir//repo"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                project.parse_manifest(json.dumps({**MANIFEST, "repositories": [{"path": path, "url": "a/b"}]}))
        with self.assertRaises(ValueError):
            project.github_repo("https://user:credential@github.com/example/component")

    def test_init_rejects_tracked_paths_that_would_enter_the_deployment(self):
        home = self.workspace / ".hermes-local"
        home.mkdir()
        (home / "file").write_text("local")
        git(self.workspace, "add", "-f", ".hermes-local/file")
        with self.assertRaisesRegex(ValueError, "tracked paths"):
            project.validate_workspace(self.workspace, MANIFEST)

    @unittest.skipUnless(os.environ.get("TEST_HERMES_PROJECT_CLI") == "1", "requires installed Hermes CLI")
    def test_native_binding_and_architect_created_card(self):
        home = project.deployment_home(self.workspace)
        profile = home / "profiles" / "architect"
        profile.mkdir(parents=True)
        settings = "security:\n  allow_lazy_installs: false\n"
        (home / "config.yaml").write_text(settings)
        (profile / "config.yaml").write_text(settings)
        first = project.register(self.workspace, MANIFEST)
        self.assertEqual(first, project.register(self.workspace, MANIFEST))
        self.assertEqual(first, project.verify_registration(self.workspace, MANIFEST))
        card = json.loads(project.hermes(
            self.workspace, "kanban", "--board", MANIFEST["board"], "create",
            "--json", "--triage", "--assignee", "coordinator", "Verify project linkage",
            profile="architect", capture=True,
        ))
        self.assertEqual(first, card["project_id"])
        self.assertEqual("worktree", card["workspace_kind"])
        self.assertEqual(self.workspace / ".worktrees" / card["id"], Path(card["workspace_path"]))
        self.assertTrue(card["branch_name"].startswith(MANIFEST["slug"] + "/"))
        self.assertFalse((home / "projects.db").exists())
