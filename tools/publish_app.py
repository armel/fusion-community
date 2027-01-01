#!/usr/bin/env python3
"""Publish an approved app submission to the community catalog (apps.json),
or take a published app out of it.

GitHub Actions, on the `approved` label of a submission issue:
  publish_app.py prepare --event EVENT --message FILE --entry JSON
      checks the submission again, stores the .app under
      apps/<id>/<version>/ and its entry in apps.json, and writes the commit
      message to FILE and, for an update, the replaced entry to JSON. A
      refused submission gets a comment and loses the label instead, and
      neither file is written.
  publish_app.py announce --event EVENT --entry JSON
      once the commit is pushed: comments, labels the issue published and
      closes it. After an update, the issue of the replaced version loses
      its published label and links to this one.

On the `removed` label of the issue of a published app, or when the issue of
the published version is deleted:
  publish_app.py remove --event EVENT --message FILE --entry JSON
      deletes its apps.json entry and its folder, writes the commit message
      to FILE and the removed entry to JSON. A refusal gets a comment and
      the label is taken off instead; for a deleted issue it is only printed.
  publish_app.py announce-removal --event EVENT --entry JSON
      once the commit is pushed: comments, takes the published label off
      and closes the issue if it is open. Nothing to do for a deleted issue.

On the `tk11-ok` label of the issue of a published version, which a maintainer
tested on a TK11:
  publish_app.py qualify --event EVENT --message FILE --entry JSON
      adds the TK11 to the radios of its apps.json entry, writes the commit
      message to FILE and the entry to JSON. Before the publication, the label
      waits for it: `prepare` reads it. A refusal gets a comment and the label
      is taken off.
  publish_app.py announce-qualification --event EVENT --entry JSON
      once the commit is pushed: comments.
"""
import argparse
import base64
import datetime
import hashlib
import json
import os
import re
import shutil
import urllib.error

import check_submission as cs

ROOT = os.path.dirname(cs.HERE)
MANIFEST = "apps.json"
# Named after the repository's first name, kept like check_submission.MARKER.
MARKER = "<!-- uvstudio-community-publish -->"
MAINTAINERS = ("admin", "maintain", "write")
APPROVED = "approved"
PUBLISHED = ("published", "0e8a16", "The app is in the community catalog")
REMOVED = "removed"
TK11_OK = "tk11-ok"


class PublishError(Exception):
    pass


def load_manifest(root=ROOT):
    path = os.path.join(root, MANIFEST)
    if not os.path.exists(path):
        return {"format": 1, "apps": []}
    with open(path) as f:
        return json.load(f)


def save_manifest(manifest, root=ROOT):
    manifest["apps"].sort(key=lambda entry: entry["id"])
    with open(os.path.join(root, MANIFEST), "w") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)
        f.write("\n")


def with_tk11(radios):
    """The radios a version is listed for once it is tested on a TK11 too."""
    return [radio for radio in cs.RADIOS.values() if radio in radios or radio == "tk11"]


def publish(report, issue, now, root=ROOT):
    """Store the app of a checked submission and its catalog entry; the
    commit message and the entry it replaces, None for a new app. Only the
    author of the first publication may update an app, with a newer version.
    Earlier versions keep their file: for a few minutes, GitHub's cached
    apps.json still links to the previous one, and the last header version 1
    version stays in the entry ("legacy") for the firmwares without the app
    pool once a header version 2 version replaces it."""
    if report.errors:
        raise PublishError("the submission check finds %d problem%s: fix %s first."
                           % (report.errors, "s" if report.errors > 1 else "", "them" if report.errors > 1 else "it"))
    app, f = report.app, report.fields
    owner = issue["user"]["login"]
    manifest = load_manifest(root)
    old, problem = cs.catalog_update(app, owner, manifest["apps"])
    if problem:
        raise PublishError(problem[1])

    relative = "apps/%s/%s/%s.app" % (app["id"], re.sub(r"[^\w.-]", "_", app["version"]),
                                      re.sub(r"[^A-Za-z0-9]", "", app["name"]))
    path = os.path.join(root, relative)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as out:
        out.write(report.binary)

    entry = {
        "id": app["id"],
        "name": app["name"],
        "version": app["version"],
        "file": relative,
        "size": len(report.binary),
        "codeSize": app["code"],
        "assetSize": app["assets"],
        "sha256": hashlib.sha256(report.binary).hexdigest(),
        "api": app["api"],
        "caps": app["caps"],
        "hdr": app["hdr"],
        "flags": app["flags"],
        "category": f["category"].lower(),
        "author": " ".join(f["author"].split()),
        "owner": owner,
        "description": " ".join(f["description"].split()),
        "source": f["source"],
        "firmware": f["firmware"],
        # the radios UV Studio lists this version for
        "radios": cs.listed_radios(f),
        # the 1024 LCD bytes, base64 like UV Studio's js/app-screens.js
        "screen": base64.b64encode(report.frame).decode(),
        "issue": issue["number"],
        "published": now,
    }
    if any(label["name"] == TK11_OK for label in issue.get("labels", [])):
        entry["radios"] = with_tk11(entry["radios"])
    # A header version 2 app runs only on the firmwares with the app pool: the
    # header version 1 version it replaces stays for the others, its file kept.
    legacy = cs.legacy_variant(old) if old and app["hdr"] >= 2 else None
    if legacy:
        entry["legacy"] = legacy
    manifest["apps"] = [e for e in manifest["apps"] if e["id"] != app["id"]] + [entry]
    manifest["updated"] = now
    save_manifest(manifest, root)
    return "%s %s %s (#%d)" % ("Update" if old else "Publish", app["name"], app["version"], issue["number"]), old


def remove(issue, now, root=ROOT, deleted=False):
    """Take the app of an issue out of the catalog, its entry and its folder;
    the commit message and the removed entry. The issue is the one of its
    last publication, or any other submission of it by its owner. A deleted
    issue is only the former: tidying up old submissions removes nothing."""
    manifest = load_manifest(root)
    entry = next((e for e in manifest["apps"] if e["issue"] == issue["number"]), None)
    if entry is None and not deleted:
        app_id = cs.catalog_id(cs.parse_form(issue.get("body")).get("name", ""))
        entry = next((e for e in manifest["apps"] if e["id"] == app_id and
                      e["owner"].lower() == issue["user"]["login"].lower()), None)
    if entry is None:
        raise PublishError("no app of the community catalog comes from this issue.")
    # A hand-edited apps.json must not send the folder removal elsewhere.
    if not re.fullmatch(r"[a-z0-9]+", entry["id"]):
        raise PublishError("the catalog id `%s` is not a folder name." % cs.esc(entry["id"]))
    shutil.rmtree(os.path.join(root, "apps", entry["id"]), ignore_errors=True)
    manifest["apps"] = [e for e in manifest["apps"] if e["id"] != entry["id"]]
    manifest["updated"] = now
    save_manifest(manifest, root)
    return "Remove %s %s (#%d)" % (entry["name"], entry["version"], issue["number"]), entry


def qualify(issue, now, root=ROOT):
    """Add the TK11 to the radios of the version an issue published; the commit
    message, None when the TK11 is already there, and the entry. Only the issue
    of the published version will do: a test counts for the version it was made on."""
    manifest = load_manifest(root)
    entry = next((e for e in manifest["apps"] if e["issue"] == issue["number"]), None)
    if entry is None:
        raise PublishError("the version of this issue is not in the community catalog. Put the label on the "
                           "issue of the published version.")
    if "tk11" in entry.get("radios", []):
        return None, entry
    entry["radios"] = with_tk11(entry.get("radios", cs.FIRST_RADIOS))
    manifest["updated"] = now
    save_manifest(manifest, root)
    return "List %s %s for the TK11 (#%d)" % (entry["name"], entry["version"], issue["number"]), entry


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def github():
    return cs.GitHub(os.environ["GITHUB_REPOSITORY"], os.environ.get("GITHUB_TOKEN"))


def comment(gh, number, text):
    gh.call("POST", "issues/%d/comments" % number, {"body": "%s\n%s" % (MARKER, text)})


def drop_label(gh, number, name):
    try:
        gh.call("DELETE", "issues/%d/labels/%s" % (number, name))
    except urllib.error.HTTPError as error:
        if error.code != 404:   # 404: the issue does not have it
            raise


def can_publish(gh, login):
    try:
        return gh.call("GET", "collaborators/%s/permission" % login)["permission"] in MAINTAINERS
    except urllib.error.HTTPError:
        return False


def prepare(event, message_path, entry_path):
    issue, sender = event["issue"], event["sender"]["login"]
    token = os.environ.get("GITHUB_TOKEN")
    gh = github()
    number = issue["number"]
    try:
        if not can_publish(gh, sender):
            raise PublishError("only maintainers can publish an app.")
        fw = cs.load_firmware()
        try:
            official = cs.official_ids(fw, token)
        except Exception:
            official = None
        report = cs.check(issue.get("body") or "", fw, official)
        if not report.errors:
            mark = cs.review_mark(issue.get("body"))
            comments = gh.call("GET", "issues/%d/comments?per_page=100" % number)
            if not any(c["user"]["login"] == cs.BOT and mark in (c["body"] or "").splitlines() for c in comments):
                raise PublishError("the bot has not checked this revision. Wait for check-passed, then approve it again.")
        message, old = publish(report, issue, utc_now())
    except PublishError as e:
        comment(gh, number, "❌ Not published: %s" % e)
        drop_label(gh, number, APPROVED)
        print("not published: %s" % e)
        return
    with open(message_path, "w") as f:
        f.write(message + "\n")
    # An earlier version re-approved on its own issue has no other issue to free.
    if old and old["issue"] != number:
        with open(entry_path, "w") as f:
            json.dump(old, f)
    print(message)


def announce(event, entry_path):
    issue = event["issue"]
    number = issue["number"]
    gh = github()
    entry = next(e for e in load_manifest()["apps"] if e["issue"] == number)
    old = None
    if os.path.exists(entry_path):
        with open(entry_path) as f:
            old = json.load(f)
    if old:
        text = "replaces version %s (#%d) in the Community tab of UV Studio. Thanks for the update!" % (
            cs.esc(old["version"]), old["issue"])
    else:
        text = "is in the Community tab of UV Studio. Thanks for sharing it!"
    if entry.get("legacy"):
        text += " Radios whose firmware has no app pool keep version %s." % cs.esc(entry["legacy"]["version"])
    elif entry.get("hdr", 1) >= 2:
        text += " UV Studio lists it for the radios whose firmware has the app pool."
    comment(gh, number, "✅ Published: **%s %s** %s" % (cs.esc(entry["name"]), cs.esc(entry["version"]), text))
    name, color, description = PUBLISHED
    try:
        gh.call("POST", "labels", {"name": name, "color": color, "description": description})
    except urllib.error.HTTPError as e:
        if e.code != 422:   # 422: the label exists
            raise
    gh.call("POST", "issues/%d/labels" % number, {"labels": [name]})
    gh.call("PATCH", "issues/%d" % number, {"state": "closed", "state_reason": "completed"})
    cs.forget_upload(issue.get("body"))
    if old:
        try:
            comment(gh, old["issue"], "🔄 Replaced: **%s %s** (#%d) now stands in the Community tab of UV Studio."
                    % (cs.esc(entry["name"]), cs.esc(entry["version"]), number))
            drop_label(gh, old["issue"], name)
        except urllib.error.HTTPError as e:
            # The publication is done; an issue deleted since only misses the note.
            print("issue #%d of the replaced version: %s" % (old["issue"], e))


def is_deleted(event):
    """The issue is gone: it takes no comment and no label any more."""
    return event.get("action") == "deleted"


def withdraw(event, message_path, entry_path):
    issue, sender = event["issue"], event["sender"]["login"]
    gh = github()
    number = issue["number"]
    try:
        if not can_publish(gh, sender):
            raise PublishError("only maintainers can remove an app.")
        message, entry = remove(issue, utc_now(), deleted=is_deleted(event))
    except PublishError as e:
        if not is_deleted(event):
            comment(gh, number, "❌ Not removed: %s" % e)
            drop_label(gh, number, REMOVED)
        print("not removed: %s" % e)
        return
    with open(message_path, "w") as f:
        f.write(message + "\n")
    with open(entry_path, "w") as f:
        json.dump(entry, f)
    print(message)


def announce_removal(event, entry_path):
    if is_deleted(event):
        return
    issue = event["issue"]
    number = issue["number"]
    gh = github()
    with open(entry_path) as f:
        entry = json.load(f)
    comment(gh, number, "🗑️ Removed: **%s %s** is no longer in the Community tab of UV Studio. "
            "Radios that installed it keep it." % (cs.esc(entry["name"]), cs.esc(entry["version"])))
    drop_label(gh, number, PUBLISHED[0])
    if issue["state"] == "open":
        gh.call("PATCH", "issues/%d" % number, {"state": "closed", "state_reason": "not_planned"})


def add_tk11(event, message_path, entry_path):
    issue, sender = event["issue"], event["sender"]["login"]
    gh = github()
    number = issue["number"]
    try:
        if not can_publish(gh, sender):
            raise PublishError("only maintainers can list an app for the TK11.")
        try:
            message, entry = qualify(issue, utc_now())
        except PublishError:
            if issue["state"] != "open":
                raise
            print("not published yet: the label counts once the submission is approved")
            return
    except PublishError as e:
        comment(gh, number, "❌ Not listed for the TK11: %s" % e)
        drop_label(gh, number, TK11_OK)
        print("not listed: %s" % e)
        return
    if message is None:
        print("already listed for the TK11")
        return
    with open(message_path, "w") as f:
        f.write(message + "\n")
    with open(entry_path, "w") as f:
        json.dump(entry, f)
    print(message)


def announce_tk11(event, entry_path):
    with open(entry_path) as f:
        entry = json.load(f)
    comment(github(), event["issue"]["number"], "✅ Tested on a TK11: **%s %s** is now in the Community tab of "
            "UV Studio for this radio too." % (cs.esc(entry["name"]), cs.esc(entry["version"])))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("step", choices=("prepare", "announce", "remove", "announce-removal", "qualify",
                                         "announce-qualification"))
    ap.add_argument("--event", required=True, help="GitHub event JSON of the labeled or deleted issue")
    ap.add_argument("--message", help="prepare, remove, qualify: where to write the commit message")
    ap.add_argument("--entry", required=True,
                    help="the replaced (prepare, announce), removed (remove, announce-removal) or qualified "
                         "(qualify, announce-qualification) catalog entry (JSON)")
    args = ap.parse_args()
    with open(args.event) as f:
        event = json.load(f)
    if args.step in ("prepare", "remove", "qualify") and not args.message:
        ap.error("%s needs --message" % args.step)
    if args.step == "prepare":
        prepare(event, args.message, args.entry)
    elif args.step == "announce":
        announce(event, args.entry)
    elif args.step == "remove":
        withdraw(event, args.message, args.entry)
    elif args.step == "announce-removal":
        announce_removal(event, args.entry)
    elif args.step == "qualify":
        add_tk11(event, args.message, args.entry)
    else:
        announce_tk11(event, args.entry)


if __name__ == "__main__":
    main()
