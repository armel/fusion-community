import base64
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_submission as cs  # noqa: E402
import publish_app as pa  # noqa: E402
from test_check_submission import (FW, form_body, make_app, radios_field, sample_frame,  # noqa: E402
                                   uvstudio_payload, without_radios)

NOW = "2026-10-27T19:00:00Z"


def submission_body(version="1.0", name="Sky Watch", hdr=1, **fields):
    """The form of a submission made by UV Studio."""
    app = make_app(name=name, version=version, hdr=hdr, api=5 if hdr == 2 else 3)
    return form_body(**{"App name": name,
                        "App binary": uvstudio_payload("app", app),
                        "Screenshot": uvstudio_payload("screen", sample_frame()), **fields})


def checked(version="1.0", name="Sky Watch", hdr=1, **fields):
    """The report of a submission made by UV Studio."""
    return cs.check(submission_body(version, name, hdr, **fields), FW, frozenset({"tetris"}))


def works_on(*radios):
    return {"Works on": radios_field(*radios)}


def issue(number=3, login="f4xyz", name=None):
    """A submission issue; with `name`, its form body names that app."""
    return {"number": number, "user": {"login": login},
            "body": form_body(**{"App name": name}) if name else ""}


class PublishTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)

    def manifest(self):
        with open(os.path.join(self.root, pa.MANIFEST)) as f:
            return json.load(f)

    def test_first_publication(self):
        report = checked(**{"Source code": "https://github.com/f4xyz/skywatch"})
        message, old = pa.publish(report, issue(), NOW, self.root)
        self.assertEqual((message, old), ("Publish Sky Watch 1.0 (#3)", None))
        manifest = self.manifest()
        self.assertEqual((manifest["format"], manifest["updated"]), (1, NOW))
        entry, = manifest["apps"]
        self.assertEqual(entry["file"], "apps/skywatch/1.0/SkyWatch.app")
        with open(os.path.join(self.root, entry["file"]), "rb") as f:
            stored = f.read()
        self.assertEqual(stored, make_app())
        self.assertEqual(entry["sha256"], hashlib.sha256(stored).hexdigest())
        self.assertEqual(base64.b64decode(entry["screen"]), sample_frame())
        self.assertEqual({k: entry[k] for k in ("id", "name", "version", "category", "author", "owner",
                                                "source", "firmware", "issue", "size", "api", "caps")},
                         {"id": "skywatch", "name": "Sky Watch", "version": "1.0", "category": "tools",
                          "author": "F4XYZ", "owner": "f4xyz", "source": "https://github.com/f4xyz/skywatch",
                          "firmware": "v7.0.0 Fusion", "issue": 3, "size": len(stored), "api": 3, "caps": 0})

    def test_update_by_its_author(self):
        pa.publish(checked("1.0"), issue(3), NOW, self.root)
        message, old = pa.publish(checked("1.10"), issue(7, "F4XYZ"), NOW, self.root)
        self.assertEqual((message, old["version"], old["issue"]), ("Update Sky Watch 1.10 (#7)", "1.0", 3))
        entry, = self.manifest()["apps"]
        self.assertEqual((entry["version"], entry["issue"]), ("1.10", 7))
        self.assertTrue(os.path.exists(os.path.join(self.root, "apps/skywatch/1.10/SkyWatch.app")))
        # a cached apps.json may still link to the previous version for a few minutes
        self.assertTrue(os.path.exists(os.path.join(self.root, "apps/skywatch/1.0/SkyWatch.app")))

    def test_header_version_2_keeps_the_version_1_app(self):
        pa.publish(checked("1.0"), issue(3), NOW, self.root)
        entry, = self.manifest()["apps"]
        self.assertEqual((entry["hdr"], entry["flags"]), (1, 1))
        self.assertNotIn("legacy", entry)
        pa.publish(checked("1.1", hdr=2), issue(7), NOW, self.root)
        entry, = self.manifest()["apps"]
        self.assertEqual((entry["version"], entry["hdr"]), ("1.1", 2))
        legacy = entry["legacy"]
        self.assertEqual((legacy["version"], legacy["hdr"], legacy["file"], legacy["issue"]),
                         ("1.0", 1, "apps/skywatch/1.0/SkyWatch.app", 3))
        self.assertTrue(os.path.exists(os.path.join(self.root, legacy["file"])))
        # a later header version 2 version keeps it, a header version 1 one serves every radio again
        pa.publish(checked("1.2", hdr=2), issue(8), NOW, self.root)
        self.assertEqual(self.manifest()["apps"][0]["legacy"]["version"], "1.0")
        pa.publish(checked("1.3"), issue(9), NOW, self.root)
        entry, = self.manifest()["apps"]
        self.assertEqual((entry["version"], entry["hdr"]), ("1.3", 1))
        self.assertNotIn("legacy", entry)

    def test_new_header_version_2_app_has_no_legacy(self):
        pa.publish(checked("1.0", hdr=2), issue(3), NOW, self.root)
        entry, = self.manifest()["apps"]
        self.assertEqual(entry["hdr"], 2)
        self.assertNotIn("legacy", entry)

    def test_radios_of_a_version(self):
        pa.publish(checked("1.0", **works_on("UV-K1 / UV-K5 V3", "TK11")), issue(3), NOW, self.root)
        self.assertEqual(self.manifest()["apps"][0]["radios"], ["k1k5v3", "tk11"])
        # an update says again what it works on, the version 1 app keeps its own radios
        pa.publish(checked("1.1", hdr=2, **works_on("UV-K10 Pro")), issue(7), NOW, self.root)
        entry, = self.manifest()["apps"]
        self.assertEqual((entry["radios"], entry["legacy"]["radios"]), (["k10pro"], ["k1k5v3", "tk11"]))
        # the label of a maintainer, put before the publication
        labels = {"labels": [{"name": "approved"}, {"name": "tk11-ok"}]}
        pa.publish(checked("1.2", **works_on("UV-K10 Pro")), {**issue(8), **labels}, NOW, self.root)
        self.assertEqual(self.manifest()["apps"][0]["radios"], ["k10pro", "tk11"])

    def test_submission_that_does_not_say_the_radios(self):
        report = cs.check(without_radios(submission_body()), FW, frozenset())
        pa.publish(report, issue(3), NOW, self.root)
        self.assertEqual(self.manifest()["apps"][0]["radios"], ["k1k5v3", "k10pro"])

    def test_tk11_qualification(self):
        pa.publish(checked("1.0"), issue(3), NOW, self.root)
        # an app published before the form asked
        manifest = self.manifest()
        del manifest["apps"][0]["radios"]
        pa.save_manifest(manifest, self.root)
        before, = self.manifest()["apps"]
        later = "2026-10-28T08:00:00Z"
        message, entry = pa.qualify(issue(3), later, self.root)
        self.assertEqual(message, "List Sky Watch 1.0 for the TK11 (#3)")
        manifest = self.manifest()
        self.assertEqual(manifest["updated"], later)
        # nothing else changes, its publication date included
        self.assertEqual(manifest["apps"], [{**before, "radios": ["k1k5v3", "k10pro", "tk11"]}])
        self.assertEqual(entry, manifest["apps"][0])
        self.assertIsNone(pa.qualify(issue(3), later, self.root)[0])
        # an older version was tested, not the one now published
        pa.publish(checked("1.1"), issue(7), NOW, self.root)
        with self.assertRaisesRegex(pa.PublishError, "issue of the published version"):
            pa.qualify(issue(3, "f4xyz", "Sky Watch"), later, self.root)
        self.assertEqual(self.manifest()["apps"][0]["radios"], ["k1k5v3"])

    def test_refusals(self):
        pa.publish(checked("1.2"), issue(), NOW, self.root)
        cases = [
            ("not newer than the published 1.2", checked("1.2"), issue(4)),
            ("not newer than the published 1.2", checked("1.1.9"), issue(4)),
            ("belongs to the app of f4xyz", checked("2.0"), issue(5, "someone")),
            ("finds 1 problem: fix it first", checked(**{"Category": "Misc"}), issue(6)),
        ]
        for expected, report, by in cases:
            with self.subTest(expected):
                with self.assertRaisesRegex(pa.PublishError, expected):
                    pa.publish(report, by, NOW, self.root)
        entry, = self.manifest()["apps"]
        self.assertEqual(entry["version"], "1.2")

    def test_catalog_order_and_versions(self):
        pa.publish(checked(name="Zed Scope"), issue(1), NOW, self.root)
        pa.publish(checked(name="Alpha Game"), issue(2), NOW, self.root)
        self.assertEqual([e["id"] for e in self.manifest()["apps"]], ["alphagame", "zedscope"])
        # the same table as UV Studio's tests/app-catalog.test.js
        for a, b, expected in (("1.9", "1.10", -1), ("v0.7", "0.7.1", -1), ("1.0", "1.0.0", 0),
                               ("1.0-rc1", "1.0", -1), ("1.0-rc2", "1.0-rc10", -1), ("1.0_beta", "1.0-alpha", 1),
                               ("2.0", "1.9.9", 1), ("1.0", "release", None)):
            with self.subTest(a=a, b=b):
                self.assertEqual(cs.compare_versions(a, b), expected)


class RemoveTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        pa.publish(checked("1.0"), issue(3), NOW, self.root)
        pa.publish(checked(name="Zed Scope"), issue(4, "f4abc"), NOW, self.root)

    def manifest(self):
        with open(os.path.join(self.root, pa.MANIFEST)) as f:
            return json.load(f)

    def test_removal_from_its_publication(self):
        message, entry = pa.remove(issue(3), "2026-10-28T08:00:00Z", self.root)
        self.assertEqual(message, "Remove Sky Watch 1.0 (#3)")
        self.assertEqual((entry["id"], entry["version"]), ("skywatch", "1.0"))
        manifest = self.manifest()
        self.assertEqual([e["id"] for e in manifest["apps"]], ["zedscope"])
        self.assertEqual(manifest["updated"], "2026-10-28T08:00:00Z")
        self.assertFalse(os.path.exists(os.path.join(self.root, "apps", "skywatch")))
        self.assertTrue(os.path.exists(os.path.join(self.root, "apps/zedscope/1.0/ZedScope.app")))

    def test_removal_from_an_older_submission_of_its_owner(self):
        pa.publish(checked("1.1"), issue(7), NOW, self.root)
        message, entry = pa.remove(issue(3, "F4XYZ", "Sky Watch"), NOW, self.root)
        self.assertEqual((message, entry["issue"]), ("Remove Sky Watch 1.1 (#3)", 7))
        self.assertEqual([e["id"] for e in self.manifest()["apps"]], ["zedscope"])
        self.assertFalse(os.path.exists(os.path.join(self.root, "apps", "skywatch")))   # every version

    def test_a_deleted_issue_removes_only_the_version_it_published(self):
        pa.publish(checked("1.1"), issue(7), NOW, self.root)
        with self.assertRaisesRegex(pa.PublishError, "no app of the community catalog comes from this issue"):
            pa.remove(issue(3, "f4xyz", "Sky Watch"), NOW, self.root, deleted=True)
        self.assertEqual(len(self.manifest()["apps"]), 2)
        message, _ = pa.remove(issue(7, "f4xyz", "Sky Watch"), NOW, self.root, deleted=True)
        self.assertEqual(message, "Remove Sky Watch 1.1 (#7)")
        self.assertEqual([e["id"] for e in self.manifest()["apps"]], ["zedscope"])

    def test_refusals(self):
        cases = [
            ("not published", issue(9)),
            ("someone else's submission of the name", issue(9, "someone", "Sky Watch")),
            ("a name nobody published", issue(9, "f4xyz", "Moon Watch")),
        ]
        for case, by in cases:
            with self.subTest(case):
                with self.assertRaisesRegex(pa.PublishError, "no app of the community catalog comes from this issue"):
                    pa.remove(by, NOW, self.root)
        manifest = self.manifest()
        manifest["apps"][0]["id"] = "../tools"
        with open(os.path.join(self.root, pa.MANIFEST), "w") as f:
            json.dump(manifest, f)
        with self.assertRaisesRegex(pa.PublishError, "is not a folder name"):
            pa.remove(issue(3), NOW, self.root)
        self.assertEqual(len(self.manifest()["apps"]), 2)


class AnnounceTest(unittest.TestCase):
    """prepare then announce, as the workflow runs them, against a fake GitHub."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        self.calls = []
        self.report = []   # the comments of the submission: the bot's report
        calls, comments = self.calls, self.report

        class FakeGitHub:
            def call(self, method, path, data=None):
                calls.append((method, path, (data or {}).get("body", "")))
                if method == "GET" and path.endswith("/comments?per_page=100"):
                    return comments
                return {"permission": "write"} if method == "GET" else {}

        publish, load, remove, qualify = pa.publish, pa.load_manifest, pa.remove, pa.qualify
        for patch in (mock.patch.object(pa, "github", FakeGitHub),
                      mock.patch.object(pa, "publish", lambda report, issue, now: publish(report, issue, now, self.root)),
                      mock.patch.object(pa, "remove", lambda issue, now, deleted=False:
                                        remove(issue, now, self.root, deleted)),
                      mock.patch.object(pa, "qualify", lambda issue, now: qualify(issue, now, self.root)),
                      mock.patch.object(pa, "load_manifest", lambda root=None: load(self.root)),
                      mock.patch.object(cs, "official_ids", lambda fw, token=None: frozenset({"tetris"}))):
            patch.start()
            self.addCleanup(patch.stop)

    def run_workflow(self, version, number, hdr=1, checked=None):
        """The GitHub calls of the publish job for a submission of Sky Watch,
        checked by the bot as it stands, or as the text given."""
        temp = tempfile.mkdtemp(dir=self.root)   # $RUNNER_TEMP, new for each job
        event = {"issue": {"number": number, "user": {"login": "f4xyz"}, "body": submission_body(version, hdr=hdr)},
                 "sender": {"login": "armel"}}
        self.report[:] = [{"user": {"login": cs.BOT},
                           "body": "%s\n%s\n" % (cs.MARKER, cs.review_mark(checked or event["issue"]["body"]))}]
        del self.calls[:]
        pa.prepare(event, os.path.join(temp, "message.txt"), os.path.join(temp, "replaced.json"))
        if not os.path.exists(os.path.join(temp, "message.txt")):
            return self.calls
        pa.announce(event, os.path.join(temp, "replaced.json"))
        return [(method, path, body) for method, path, body in self.calls if method != "GET"]

    def test_update_frees_the_issue_of_the_replaced_version(self):
        def on_issue(calls, number):
            return [call for call in calls if call[1].split("/")[:2] == ["issues", str(number)]]
        first = self.run_workflow("1.0", 3)
        self.assertIn("is in the Community tab", on_issue(first, 3)[0][2])
        self.assertEqual(len(on_issue(first, 3)), sum(call[1].startswith("issues/") for call in first))
        calls = self.run_workflow("1.1", 7)
        self.assertIn("**Sky Watch 1.1** replaces version 1.0 (#3)", on_issue(calls, 7)[0][2])
        (method, path, note), drop = on_issue(calls, 3)
        self.assertEqual((method, path), ("POST", "issues/3/comments"))
        self.assertIn("**Sky Watch 1.1** (#7) now stands in the Community tab", note)
        self.assertEqual(drop, ("DELETE", "issues/3/labels/published", ""))

    def run_removal(self, action, number, sender="armel"):
        """The commit message, if any, and the GitHub calls of the remove job."""
        temp = tempfile.mkdtemp(dir=self.root)
        message, entry = os.path.join(temp, "message.txt"), os.path.join(temp, "entry.json")
        event = {"action": action, "sender": {"login": sender},
                 "issue": {**issue(number, "f4xyz", "Sky Watch"), "state": "closed"}}
        del self.calls[:]
        pa.withdraw(event, message, entry)
        if not os.path.exists(message):
            return None, [call for call in self.calls if call[0] != "GET"]
        pa.announce_removal(event, entry)
        with open(message) as f:
            return f.read(), [call for call in self.calls if call[0] != "GET"]

    def test_deleting_the_published_issue_removes_the_app(self):
        self.run_workflow("1.0", 3)
        self.run_workflow("1.1", 7)
        # GitHub answers 410 to any call about a deleted issue: there is none.
        self.assertEqual(self.run_removal("deleted", 3), (None, []))
        self.assertEqual([e["version"] for e in pa.load_manifest()["apps"]], ["1.1"])
        with mock.patch.object(pa, "can_publish", lambda gh, login: False):
            self.assertEqual(self.run_removal("deleted", 7, "f4xyz"), (None, []))
        self.assertEqual(self.run_removal("deleted", 7), ("Remove Sky Watch 1.1 (#7)\n", []))
        self.assertEqual(pa.load_manifest()["apps"], [])

    def test_the_removed_label_still_answers_on_the_issue(self):
        self.run_workflow("1.0", 3)
        message, calls = self.run_removal("labeled", 3)
        self.assertEqual(message, "Remove Sky Watch 1.0 (#3)\n")
        self.assertIn("🗑️ Removed", calls[0][2])
        message, calls = self.run_removal("labeled", 3)
        self.assertIsNone(message)
        self.assertIn("❌ Not removed", calls[0][2])

    def run_tk11(self, number, state="closed"):
        """The commit message, if any, and the GitHub calls of the tk11 job."""
        temp = tempfile.mkdtemp(dir=self.root)
        message, entry = os.path.join(temp, "message.txt"), os.path.join(temp, "entry.json")
        event = {"action": "labeled", "sender": {"login": "armel"},
                 "issue": {**issue(number, "f4xyz", "Sky Watch"), "state": state}}
        del self.calls[:]
        pa.add_tk11(event, message, entry)
        if os.path.exists(message):
            pa.announce_tk11(event, entry)
            with open(message) as f:
                message = f.read()
        else:
            message = None
        return message, [call for call in self.calls if call[0] != "GET"]

    def test_the_tk11_label(self):
        # before the publication, the label waits for it
        self.assertEqual(self.run_tk11(3, "open"), (None, []))
        self.run_workflow("1.0", 3)
        message, calls = self.run_tk11(3)
        self.assertEqual(message, "List Sky Watch 1.0 for the TK11 (#3)\n")
        (method, path, text), = calls
        self.assertEqual((method, path), ("POST", "issues/3/comments"))
        self.assertIn("Tested on a TK11: **Sky Watch 1.0**", text)
        self.assertEqual(self.run_tk11(3), (None, []))   # already there
        message, calls = self.run_tk11(9)
        self.assertIsNone(message)
        self.assertIn("❌ Not listed for the TK11", calls[0][2])
        self.assertEqual(calls[1][:2], ("DELETE", "issues/9/labels/tk11-ok"))
        self.run_workflow("1.1", 7)
        with mock.patch.object(pa, "can_publish", lambda gh, login: False):
            message, calls = self.run_tk11(7)
        self.assertIsNone(message)
        self.assertIn("only maintainers", calls[0][2])

    def test_publishes_only_the_text_the_bot_checked(self):
        calls = self.run_workflow("1.0", 3, checked="the issue before its last edit")
        self.assertIn("the bot has not checked this revision", calls[-2][2])
        self.assertEqual(calls[-1][:2], ("DELETE", "issues/3/labels/approved"))
        self.assertEqual(pa.load_manifest()["apps"], [])

    def test_erases_the_uploaded_app_once_published(self):
        digest = "ab" * 32
        with mock.patch.object(cs, "upload_request") as request:
            cs.forget_upload(form_body(**{"App binary": "uvstudio-upload:1:" + digest}))
            request.assert_called_once_with(digest, "DELETE")
            cs.forget_upload(submission_body())
            self.assertEqual(request.call_count, 1)

    def test_header_version_2_announcement(self):
        self.run_workflow("1.0", 3)
        calls = self.run_workflow("1.1", 7, hdr=2)
        self.assertIn("Radios whose firmware has no app pool keep version 1.0.", calls[0][2])


class WorkflowTest(unittest.TestCase):
    def test_publication_starts_on_the_approved_label_only_and_removal_on_a_deletion_too(self):
        with open(os.path.join(ROOT, ".github", "workflows", "publish-app.yml")) as f:
            workflow = f.read()
        self.assertIn("types: [labeled, deleted]", workflow)
        self.assertIn("if: github.event.label.name == 'removed' || github.event.action == 'deleted'", workflow)
        self.assertIn("github.event.label.name == 'approved'", workflow)
        self.assertIn("contents: write", workflow)
        self.assertIn("queue: max", workflow)
        self.assertIn("if: github.event.action == 'labeled' && github.event.label.name == '%s'" % pa.TK11_OK, workflow)
        self.assertEqual(workflow.count("ref: main"), 3)
        # the steps read the issue from the event file, never from an expression
        for steps in workflow.split("steps:")[1:]:
            self.assertNotIn("github.event.issue", re.split(r"\n  \w+:\n", steps)[0])
        with open(os.path.join(ROOT, pa.MANIFEST)) as f:
            self.assertEqual(json.load(f)["format"], 1)


if __name__ == "__main__":
    unittest.main()
