# Copyright (c) 2026

import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import wiki_reports


REPOSITORY = "Example/Project"
WIKI = f"https://github.com/{REPOSITORY}.wiki.git"
NAME = "Architect-20261202T183000Z.md"
PAGE = f"https://github.com/{REPOSITORY}/wiki/{NAME.removesuffix('.md')}"
INDEX = wiki_reports.INDEX_NAME
REPORT = b"## Executive summary\r\n\r\nExact spaces  \r\n\r\n"
OPERATOR_INDEX = b"# Operator's index\r\n\r\n- [Other wiki page](Other)\r\n\r\nPublished before migration."
CONFIG = {"slug": "example-app", "repositories": [REPOSITORY]}


def git(directory, *args):
    return subprocess.run(
        ["git", "-C", str(directory), "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
        check=True, capture_output=True,
    ).stdout


class WikiReportTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.remote = self.root / "wiki.git"
        self.remote.mkdir()
        git(self.remote, "init", "--bare", "--initial-branch=wiki-pages", "--template=")
        self.operator = self.root / "operator"
        self.operator.mkdir()
        git(self.operator, "init", "--initial-branch=wiki-pages", "--template=")
        git(self.operator, "config", "user.name", "Operator")
        git(self.operator, "config", "user.email", "operator@example.test")
        git(self.operator, "config", "core.autocrlf", "false")
        git(self.operator, "remote", "add", "origin", str(self.remote))
        (self.operator / INDEX).write_bytes(OPERATOR_INDEX)
        (self.operator / "Other.md").write_bytes(b"operator-owned wiki page\n")
        git(self.operator, "add", "--", INDEX, "Other.md")
        (self.operator / ".gitattributes").write_text("*.md text eol=lf\n")
        git(self.operator, "add", "--", ".gitattributes")
        git(self.operator, "commit", "-m", "Operator-owned wiki")
        git(self.operator, "push", "origin", "wiki-pages")
        self.config_path = self.root / "github-app.yaml"
        self.pushes = []

    def offline(self, directory, token, operation, *args):
        self.assertEqual("app-token", token)
        self.assertIn(WIKI, args)
        if operation == "push":
            self.pushes.append(args)
            self.assertNotIn("--force", args)
            self.assertTrue(args[-1].endswith(":refs/heads/wiki-pages"))
        return wiki_reports._git(
            directory, operation, *(self.remote.as_uri() if arg == WIKI else arg for arg in args),
            env={**wiki_reports.github_app.git_env(), "GIT_ALLOW_PROTOCOL": "file"},
        )

    def publish(self, content=REPORT, transport=None):
        with patch.object(wiki_reports.github_app, "load_config", return_value=CONFIG) as load, \
                patch.object(wiki_reports.github_app, "installation_token", return_value="app-token") as auth, \
                patch.object(wiki_reports, "_network_git", side_effect=transport or self.offline):
            result = wiki_reports.publish_report(REPOSITORY, NAME, content, config_path=self.config_path)
        load.assert_called_once_with(self.config_path, wiki_repository=REPOSITORY)
        auth.assert_called_once_with(CONFIG, REPOSITORY, required_permissions=("contents",))
        return result

    def blob(self, filename):
        return git(self.remote, "show", f"HEAD:{filename}")

    def test_exact_bytes_and_operator_index_survive_publication_and_retry(self):
        self.assertEqual(PAGE, self.publish())
        self.assertEqual(REPORT, self.blob(NAME))
        self.assertEqual(b"operator-owned wiki page\n", self.blob("Other.md"))
        index = self.blob(INDEX)
        self.assertEqual(OPERATOR_INDEX + b"\n\n" + f"- [2026-12-02 18:30:00 UTC]({PAGE})\n".encode(), index)
        commit = git(self.remote, "rev-parse", "HEAD")
        self.assertEqual(b"example-app[bot]\n", git(self.remote, "show", "-s", "--format=%an", "HEAD"))
        self.assertEqual(PAGE, self.publish())
        self.assertEqual(commit, git(self.remote, "rev-parse", "HEAD"))
        self.assertEqual(1, len(self.pushes))

    def test_repairs_missing_index_link_for_an_existing_page_without_replacing_it(self):
        (self.operator / NAME).write_bytes(b"Existing matching report\n")
        git(self.operator, "add", "--", NAME)
        git(self.operator, "commit", "-m", "Add report without index link")
        git(self.operator, "push", "origin", "wiki-pages")
        self.assertEqual(PAGE, self.publish(b"Existing matching report\n"))
        self.assertEqual(INDEX.encode() + b"\n", git(self.remote, "diff", "--name-only", "HEAD^", "HEAD"))
        self.assertIn(PAGE.encode(), self.blob(INDEX))

    def test_refuses_to_replace_conflicting_page_or_index_symlink(self):
        (self.operator / NAME).write_bytes(b"A different report\n")
        git(self.operator, "add", "--", NAME)
        git(self.operator, "commit", "-m", "Reserve report page")
        git(self.operator, "push", "origin", "wiki-pages")
        with self.assertRaisesRegex(ValueError, "different Architect report"):
            self.publish()
        self.assertEqual([], self.pushes)
        self.assertEqual(OPERATOR_INDEX, self.blob(INDEX))

        index = self.operator / INDEX
        index.unlink()
        index.symlink_to("Other.md")
        git(self.operator, "add", "--", INDEX)
        git(self.operator, "commit", "-m", "Make index an operator symlink")
        git(self.operator, "push", "origin", "wiki-pages")
        with self.assertRaisesRegex(ValueError, "must be a regular file"):
            self.publish(b"A different report\n")
        self.assertEqual([], self.pushes)
        self.assertEqual(b"Other.md", self.blob(INDEX))

    def test_confirmed_ambiguous_push_is_not_repeated(self):
        def transport(directory, token, operation, *args):
            result = self.offline(directory, token, operation, *args)
            if operation == "push":
                raise ValueError("Push outcome unavailable")
            return result

        self.assertEqual(PAGE, self.publish(transport=transport))
        self.assertEqual(REPORT, self.blob(NAME))
        self.assertEqual(PAGE, self.publish())
        self.assertEqual(1, len(self.pushes))

    def test_nonfastforward_keeps_concurrent_operator_index_edit(self):
        def transport(directory, token, operation, *args):
            if operation == "push":
                (self.operator / INDEX).write_bytes(b"Operator added another section\n")
                git(self.operator, "add", "--", INDEX)
                git(self.operator, "commit", "-m", "Edit wiki index concurrently")
                git(self.operator, "push", "origin", "wiki-pages")
            return self.offline(directory, token, operation, *args)

        with self.assertRaisesRegex(ValueError, "Git push failed"):
            self.publish(transport=transport)
        self.assertEqual(b"Operator added another section\n", self.blob(INDEX))
        self.assertEqual(PAGE, self.publish())
        self.assertTrue(self.blob(INDEX).startswith(b"Operator added another section\n"))
        self.assertIn(PAGE.encode(), self.blob(INDEX))
        self.assertEqual(2, len(self.pushes))

    def test_index_link_must_be_present_on_the_live_wiki_after_push(self):
        def transport(directory, token, operation, *args):
            result = self.offline(directory, token, operation, *args)
            if operation == "push":
                editor = self.root / "fresh-editor"
                git(self.root, "clone", "--", str(self.remote), str(editor))
                git(editor, "config", "user.name", "Operator")
                git(editor, "config", "user.email", "operator@example.test")
                (editor / INDEX).write_bytes(b"Operator removed report link\n")
                git(editor, "add", "--", INDEX)
                git(editor, "commit", "-m", "Remove report link")
                git(editor, "push", "origin", "wiki-pages")
            return result

        with self.assertRaisesRegex(ValueError, "verify both"):
            self.publish(transport=transport)
        self.assertEqual(REPORT, self.blob(NAME))

    def test_worker_and_invalid_targets_stop_before_loading_config(self):
        with patch.object(wiki_reports.github_app, "load_config") as load:
            with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_123"}):
                with self.assertRaisesRegex(ValueError, "outside the worker"):
                    wiki_reports.publish_report(REPOSITORY, NAME, REPORT)
            for repository, name in (("https://example.test/wiki", NAME), (REPOSITORY, "../report.md"),
                                     (REPOSITORY, "Architect-20260230T183000Z.md")):
                with self.subTest(repository=repository, name=name), self.assertRaises(ValueError):
                    wiki_reports.publish_report(repository, name, REPORT)
        load.assert_not_called()

    def test_network_uses_only_sanitized_https_and_header_environment(self):
        inherited = {"GIT_CONFIG_COUNT": "1", "GIT_TRACE_CURL": "1", "HTTPS_PROXY": "http://test.invalid",
                     "GIT_DIR": "/other/checkout", "GH_TOKEN": "personal-token"}
        with patch.dict(os.environ, inherited), patch.object(wiki_reports, "_git") as run:
            wiki_reports._network_git(self.root, "app-token", "ls-remote", "--symref", "--", WIKI, "HEAD")
        self.assertNotIn("app-token", run.call_args.args)
        env = run.call_args.kwargs["env"]
        self.assertTrue(inherited.keys().isdisjoint(env))
        self.assertEqual("https", env["GIT_ALLOW_PROTOCOL"])
        self.assertEqual("1", env["GIT_CONFIG_NOSYSTEM"])
        self.assertEqual(os.devnull, env["GIT_CONFIG_GLOBAL"])
        self.assertTrue(env["HERMES_WIKI_GIT_HEADER"].startswith("Authorization: Basic "))
        config = run.call_args.kwargs["config"]
        self.assertIn("credential.helper=", config)
        self.assertIn("http.followRedirects=false", config)
        self.assertIn("--config-env=http.extraHeader=HERMES_WIKI_GIT_HEADER", config)
