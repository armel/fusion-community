import base64
import hashlib
import json
import os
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
from test_check_submission import FW, form_body, make_app, sample_frame, uvstudio_payload  # noqa: E402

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
        calls = self.calls
        self.reviews = {}
        reviews = self.reviews

        class FakeGitHub:
            def call(self, method, path, data=None):
                calls.append((method, path, (data or {}).get("body", "")))
                if path.endswith("/comments?per_page=100"):
                    return reviews.get(int(path.split("/")[1]), [])
                return {"permission": "write"} if method == "GET" else {}

        publish, load = pa.publish, pa.load_manifest
        for patch in (mock.patch.object(pa, "github", FakeGitHub),
                      mock.patch.object(pa, "publish", lambda report, issue, now: publish(report, issue, now, self.root)),
                      mock.patch.object(pa, "load_manifest", lambda root=None: load(self.root)),
                      mock.patch.object(cs, "official_ids", lambda fw, token=None: frozenset({"tetris"}))):
            patch.start()
            self.addCleanup(patch.stop)

    def review(self, number, body, login=cs.BOT):
        report = cs.check(body, FW, frozenset())
        self.reviews[number] = [{"user": {"login": login}, "body": cs.render(report, FW, body)}]

    def run_workflow(self, version, number, hdr=1):
        """The GitHub calls of the publish job for a submission of Sky Watch."""
        temp = tempfile.mkdtemp(dir=self.root)   # $RUNNER_TEMP, new for each job
        event = {"issue": {"number": number, "user": {"login": "f4xyz"}, "body": submission_body(version, hdr=hdr)},
                 "sender": {"login": "armel"}}
        self.review(number, event["issue"]["body"])
        del self.calls[:]
        pa.prepare(event, os.path.join(temp, "message.txt"), os.path.join(temp, "replaced.json"))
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

    def test_header_version_2_announcement(self):
        self.run_workflow("1.0", 3)
        calls = self.run_workflow("1.1", 7, hdr=2)
        self.assertIn("Radios whose firmware has no app pool keep version 1.0.", calls[0][2])

    def test_approval_requires_the_bot_report_for_this_revision(self):
        body = submission_body("1.0")
        for reviewed_body, login in ((submission_body("0.9"), cs.BOT), (body, "f4xyz")):
            with self.subTest(login=login):
                self.review(3, reviewed_body, login)
                event = {"issue": {"number": 3, "user": {"login": "f4xyz"}, "body": body},
                         "sender": {"login": "armel"}}
                message_path = os.path.join(self.root, "message.txt")
                pa.prepare(event, message_path, os.path.join(self.root, "replaced.json"))
                self.assertFalse(os.path.exists(message_path))
                self.assertFalse(pa.load_manifest()["apps"])
                self.assertIn(("DELETE", "issues/3/labels/approved", ""), self.calls)


class WorkflowTest(unittest.TestCase):
    def test_publication_starts_on_the_approved_label_only(self):
        with open(os.path.join(ROOT, ".github", "workflows", "publish-app.yml")) as f:
            workflow = f.read()
        self.assertIn("types: [labeled]", workflow)
        self.assertIn("github.event.label.name == 'approved'", workflow)
        self.assertIn("github.event.label.name == 'removed'", workflow)
        self.assertIn("contents: write", workflow)
        self.assertIn("queue: max", workflow)
        self.assertEqual(workflow.count("ref: main"), 2)
        # the steps read the issue from the event file, never from an expression
        for steps in workflow.split("steps:")[1:]:
            self.assertNotIn("github.event.issue", steps.split("\n  remove:")[0])
        with open(os.path.join(ROOT, pa.MANIFEST)) as f:
            self.assertEqual(json.load(f)["format"], 1)


if __name__ == "__main__":
    unittest.main()
