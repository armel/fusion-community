import email.message
import hashlib
import io
import os
import re
import sys
import unittest
import urllib.request
import urllib.response
import zipfile
import zlib
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_submission as cs  # noqa: E402
from test_k10_hardware import GPIOB, i2c, service  # noqa: E402

try:
    from PIL import Image
except ImportError:
    Image = None

FW = cs.load_firmware()
APP_URL = "https://github.com/user-attachments/files/123/SkyWatch.zip"
SHOT_URL = "https://github.com/user-attachments/assets/0f0e-1d2c"


def make_app(name="Sky Watch", version="1.0", code=b"\x00\xbf" * 600, assets=b"asset" * 20,
             abi=1, api=3, caps=0, entry=0, vma=0x20000280, code_crc=None, hdr=1, flags=1):
    header = cs.HEADER.pack(cs.APP_MAGIC, hdr, abi, api, len(code),
                            zlib.crc32(code) if code_crc is None else code_crc, entry, flags,
                            name.encode(), version.encode(), vma, caps, len(assets),
                            zlib.crc32(assets) & 0xFFFF)
    return header + code + assets


def paged_code(root=b"\x00\xbf" * 400, leaves=(b"\x01" * 3000, b"\x02" * 2500), win_off=0x400,
               win_size=0xC00, root_crc=None):
    """The code area of a paged app, as pack_app.py lays it out."""
    table = cs.LEAF_DIR.size + len(leaves) * cs.LEAF.size
    offsets, off = [], table + len(root)
    for leaf in leaves:
        offsets.append(off)
        off += len(leaf)
    head = cs.LEAF_DIR.pack(cs.LEAF_MAGIC, zlib.crc32(root) if root_crc is None else root_crc,
                            table, len(root), win_off, win_size, len(leaves))
    entries = b"".join(cs.LEAF.pack(o, len(leaf), 0, zlib.crc32(leaf)) for o, leaf in zip(offsets, leaves))
    return head + entries + root + b"".join(leaves)


def zipped(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buffer.getvalue()


def sample_frame():
    """A box around the screen, a diagonal and a filled block."""
    rows = [[0] * 128 for _ in range(64)]
    for x in range(128):
        rows[0][x] = rows[63][x] = 1
    for y in range(64):
        rows[y][0] = rows[y][127] = 1
        rows[y][y * 2 % 128] = 1
    for y in range(20, 30):
        for x in range(90, 110):
            rows[y][x] = 1
    return cs.lcd_pages(rows)


def viewer_png(frame, pixel_size=7, lcd=True, ink=(0, 0, 0), paper=(242, 242, 242)):
    """A Live Viewer screenshot: k5viewer.js drawFrame geometry."""
    gap = 1 if lcd else 0
    unlit = tuple(round(p + (i - p) * 0.05) for i, p in zip(ink, paper))
    image = Image.new("RGB", (128 * (pixel_size - 1), 64 * pixel_size), paper)
    px = image.load()
    for y in range(64):
        for x in range(128):
            colour = ink if frame[(y >> 3) * 128 + x] >> (y & 7) & 1 else unlit
            for dy in range(pixel_size - gap):
                for dx in range(pixel_size - 1 - gap):
                    px[x * (pixel_size - 1) + dx, y * pixel_size + dy] = colour
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def radios_field(*ticked):
    """The "Works on" boxes, as GitHub's form and UV Studio write them."""
    return "\n".join("- [%s] %s" % ("X" if label in ticked else " ", label) for label in cs.RADIOS)


def without_radios(body):
    """The body of a submission that predates the "Works on" field."""
    return re.sub(r"### Works on\n.*?\n\n(?=### )", "", body, flags=re.S)


def form_body(**fields):
    values = {
        "App name": "Sky Watch",
        "Author": "F4XYZ",
        "Category": "Tools",
        "Description": "Track satellite passes and show the next one.",
        "Works on": radios_field("UV-K1 / UV-K5 V3"),
        "Firmware tested": "v7.0.0 Fusion",
        "Source code": "_No response_",
        "Screenshot": '<img width="768" alt="shot" src="%s" />' % SHOT_URL,
        "App binary": "[SkyWatch.zip](%s)" % APP_URL,
        "Checks": "- [X] I tested this app on my radio.\n- [X] I wrote this app.\n- [X] I understand.",
    }
    values.update(fields)
    return "\n\n".join("### %s\n\n%s" % (label, value) for label, value in values.items())


class Downloads:
    """Replaces the attachment downloads with in-memory files."""
    def __init__(self, files):
        self.files, self.saved = files, cs.download

    def __enter__(self):
        cs.download = lambda url, limit: self.files[url]
        return self

    def __exit__(self, *exc):
        cs.download = self.saved


def run(body=None, app=None, shot=None, official=frozenset({"tetris", "foxhunt"}), community=None):
    files = {APP_URL: zipped({"SkyWatch.app": make_app()}) if app is None else app,
             SHOT_URL: viewer_png(sample_frame()) if shot is None else shot}
    with Downloads(files):
        return cs.check(form_body() if body is None else body, FW, official, community=community)


def errors(report):
    return [text for mark, text in report.lines if mark == "error"]


def uvstudio_payload(kind, data):
    """What UV Studio's submission panel writes: raw deflate, base64url, no padding."""
    deflater = zlib.compressobj(9, zlib.DEFLATED, -15)
    packed = deflater.compress(data) + deflater.flush()
    return "```text\nuvstudio-%s:1:%s\n```" % (kind, cs.base64.urlsafe_b64encode(packed).decode().rstrip("="))


class PayloadTest(unittest.TestCase):
    """Submissions prepared by UV Studio carry the app and the screen in their text."""

    def body(self, app=None, screen=None):
        return form_body(**{"App binary": uvstudio_payload("app", app or make_app()),
                            "Screenshot": uvstudio_payload("screen", screen or sample_frame())})

    def test_uvstudio_submission_needs_no_download(self):
        report = cs.check(self.body(), FW, frozenset())
        self.assertEqual(errors(report), [])
        self.assertEqual(report.app["id"], "skywatch")
        self.assertEqual(report.frame, sample_frame())
        self.assertIn("sent by UV Studio", cs.render(report, FW))

    def test_damaged_payloads(self):
        body = form_body(**{"App binary": "uvstudio-app:1:AAAA", "Screenshot": "uvstudio-screen:1:%%%"})
        found = " ".join(errors(cs.check(body, FW, frozenset())))
        self.assertIn("UV Studio payload is damaged", found)
        self.assertIn("drop the file", found)   # "%%%" is no payload: falls back to an attachment

    def test_blank_or_short_screen(self):
        for screen in (bytes(1024), b"\x01" * 512):
            with self.subTest(len(screen)):
                body = form_body(**{"App binary": uvstudio_payload("app", make_app()),
                                    "Screenshot": uvstudio_payload("screen", screen)})
                self.assertTrue(any("blank or not 128 x 64" in e for e in errors(cs.check(body, FW, frozenset()))))

    def test_payload_size_limit(self):
        with self.assertRaisesRegex(cs.CheckError, "too large"):
            cs.payload(uvstudio_payload("app", b"\0" * (cs.APP_FILE_MAX + 1)), "app", cs.APP_FILE_MAX)

    def test_one_payload_per_field(self):
        twice = uvstudio_payload("app", make_app()) * 2
        with self.assertRaisesRegex(cs.CheckError, "found 2"):
            cs.payload(twice, "app", cs.APP_FILE_MAX)


@unittest.skipUnless(Image, "Pillow is needed for the screenshots")
class SubmissionTest(unittest.TestCase):
    def test_valid_submission_is_ready_for_review(self):
        report = run()
        self.assertEqual(errors(report), [])
        self.assertEqual(report.app["id"], "skywatch")
        self.assertEqual(report.frame, sample_frame())
        text = cs.render(report, FW)
        self.assertIn("ready for review", text)
        self.assertIn("| Name | Sky Watch 1.0 (catalog id `skywatch`) |", text)
        self.assertTrue(text.startswith(cs.MARKER))

    def test_name_must_match_the_header(self):
        report = run(body=form_body(**{"App name": "Sky Watcher"}))
        self.assertTrue(any("header names it" in e for e in errors(report)))

    def test_paste_hint_above_the_form(self):
        # UV Studio opens a long submission with a line asking to paste it below
        body = "Paste here the submission UV Studio copied (Cmd+V or Ctrl+V), then click Create.\n\n" + form_body()
        self.assertEqual(cs.parse_form(body), cs.parse_form(form_body()))

    def test_official_name_clash(self):
        app = zipped({"Tetris.app": make_app(name="Tetris")})
        report = run(body=form_body(**{"App name": "Tetris"}), app=app)
        self.assertTrue(any("official app already uses the catalog id `tetris`" in e for e in errors(report)))
        # an official app not released yet, or the list unreadable: the known names still count
        app = zipped({"APRS.app": make_app(name="APRS")})
        for official in (frozenset(), None):
            report = run(body=form_body(**{"App name": "APRS"}), app=app, official=official)
            self.assertTrue(any("catalog id `aprs`" in e for e in errors(report)))
        # DSC RX is the official ATIS DSC RX to UV Studio
        app = zipped({"DSCRX.app": make_app(name="DSC RX")})
        report = run(body=form_body(**{"App name": "DSC RX"}), app=app, official=None)
        self.assertTrue(any("catalog id `atisdscrx`" in e for e in errors(report)))

    def test_community_catalog(self):
        published = [{"id": "skywatch", "name": "Sky Watch", "version": "0.9", "owner": "F4XYZ", "issue": 3}]
        def oks(report):
            return [text for mark, text in report.lines if mark == "ok"]
        self.assertIn("Updates the published Sky Watch 0.9 (#3)", oks(run(community=("f4xyz", published))))
        self.assertIn("No community app uses the catalog id `skywatch`", oks(run(community=("f4xyz", []))))
        self.assertEqual(errors(run(community=("someone", published))),
                         ["**App name**: the catalog id `skywatch` belongs to the app of F4XYZ; rename this one."])
        published[0]["version"] = "1.0"
        self.assertEqual(errors(run(community=("f4xyz", published))),
                         ["**App binary**: version 1.0 is not newer than the published 1.0."])
        # UV Studio's order: 1.0.0 is 1.0, a pre-release comes before its release
        for version in ("1.0.0", "1.0-rc1"):
            app = zipped({"SkyWatch.app": make_app(version=version)})
            self.assertEqual(errors(run(app=app, community=("f4xyz", published))),
                             ["**App binary**: version %s is not newer than the published 1.0." % version])
        # a header version 2 update: the firmwares without the app pool keep the version 1 one
        published[0]["version"] = "0.9"
        update = zipped({"SkyWatch.app": make_app(hdr=2, api=5)})
        self.assertIn("Radios whose firmware has no app pool keep version 0.9",
                      oks(run(app=update, community=("f4xyz", published))))
        published[0]["version"] = "1.0"
        # without the submitter (a local check), the community catalog is left out
        self.assertFalse(any("community" in text or "published" in text for _, text in run().lines))

    def test_unknown_official_list_is_a_warning(self):
        report = run(official=None)
        self.assertEqual(errors(report), [])
        self.assertIn("warning", [mark for mark, _ in report.lines])

    def test_form_field_errors(self):
        body = form_body(**{"Description": "x" * 141, "Source code": "http://example.com",
                            "Category": "Misc", "Checks": "- [X] one\n- [ ] two\n- [X] three"})
        found = " ".join(errors(run(body=body)))
        for field in ("Description", "Source code", "Category", "Checks"):
            self.assertIn("**%s**" % field, found)

    def test_firmware_is_optional(self):
        report = run(body=form_body(**{"Firmware tested": "_No response_"}))
        self.assertEqual(errors(report), [])
        self.assertIn("| Tested on | not given |", cs.render(report, FW))

    def test_radios_it_works_on(self):
        for ticked, expected in (
                (("UV-K1 / UV-K5 V3",), ["k1k5v3"]),
                (("UV-K10 Pro", "TK11"), ["k10pro", "tk11"]),
                (("TK11",), ["tk11"])):
            with self.subTest(ticked):
                report = run(body=form_body(**{"Works on": radios_field(*ticked)}))
                self.assertEqual(errors(report), [])
                self.assertEqual(cs.listed_radios(report.fields), expected)
                self.assertIn(("ok", "UV Studio lists it for: " + ", ".join(ticked)), report.lines)
                self.assertIn("| Works on | %s |" % ", ".join(ticked), cs.render(report, FW))

    def test_one_radio_at_least(self):
        for value in (radios_field(), "_No response_", "- [X] UV-K5"):
            with self.subTest(value):
                found, = errors(run(body=form_body(**{"Works on": value})))
                self.assertIn("**Works on**", found)

    def test_submission_without_the_radios_field(self):
        body = without_radios(form_body())
        self.assertNotIn("Works on", body)
        report = run(body=body)
        self.assertEqual(errors(report), [])
        self.assertIsNone(cs.declared_radios(report.fields))
        self.assertIn(("ok", "UV Studio lists it for: UV-K1 / UV-K5 V3, UV-K10 Pro "
                             "(the submission does not say which radios it works on)"), report.lines)
        self.assertIn("| Works on | not given |", cs.render(report, FW))

    def test_update_that_loses_a_radio(self):
        old = {"id": "skywatch", "name": "Sky Watch", "version": "0.9", "owner": "f4xyz", "issue": 3, "hdr": 1}
        every = dict(old, radios=["k1k5v3", "k10pro", "tk11"])

        def warnings(entry, *ticked, owner="f4xyz", hdr=1):
            app = zipped({"SkyWatch.app": make_app(hdr=hdr, api=5 if hdr == 2 else 3)})
            report = run(body=form_body(**{"Works on": radios_field(*ticked)}), app=app,
                         community=(owner, [entry]))
            return [text for mark, text in report.lines if mark == "warning"]
        lost = "No longer listed for: %s. The published 0.9 is; tick it too if this version works there"
        self.assertEqual(warnings(every, "UV-K10 Pro"), [lost % "UV-K1 / UV-K5 V3, TK11"])
        self.assertEqual(warnings(every, *cs.RADIOS), [])
        # published before the form asked
        self.assertEqual(warnings(old, "UV-K10 Pro"), [lost % "UV-K1 / UV-K5 V3"])
        self.assertEqual(warnings(old, "UV-K1 / UV-K5 V3", "UV-K10 Pro"), [])
        # the header version 1 version kept beside a header version 2 one still serves its radios
        self.assertEqual(warnings(every, "UV-K10 Pro", hdr=2), [])
        # refused: someone else's app loses nothing
        self.assertEqual(warnings(every, "UV-K10 Pro", owner="someone"), [])

    def test_app_that_uses_the_hardware_of_the_uv_k10_pro(self):
        app = zipped({"SkyWatch.app": make_app(code=service(412, 8) + i2c(GPIOB, 0x22, 0x23))})
        uses = "Uses the GPS and the Si4732 of the UV-K10 Pro, and is listed for: %s. Ask its author how it does without"
        k1, k10, tk11 = cs.RADIOS
        for ticked, expected in (((k10,), []), ((k1, k10), [uses % k1]), ((k1, k10, tk11), [uses % (k1 + ", " + tk11)])):
            with self.subTest(ticked):
                report = run(body=form_body(**{"Works on": radios_field(*ticked)}), app=app)
                self.assertEqual(errors(report), [])
                # a warning only: the author decides
                self.assertIn(("ok", "UV Studio lists it for: " + ", ".join(ticked)), report.lines)
                self.assertEqual([text for mark, text in report.lines if mark == "warning"], expected)
        # in a leaf of a paged app too
        leaf = service(412, 9) * 100
        app = zipped({"SkyWatch.app": make_app(hdr=2, api=5, flags=0x1001, code=paged_code(leaves=(leaf,)))})
        self.assertEqual(run(app=app).app["hardware"], ["GPS"])

    def test_body_without_the_form(self):
        report = run(body="Here is my app, please add it.")
        self.assertEqual(len(errors(report)), 1)
        self.assertIn("no longer follows the submission form", errors(report)[0])

    def test_one_attachment_per_field(self):
        body = form_body(**{"App binary": "[a.zip](%s) [b.zip](%s2)" % (APP_URL, APP_URL)})
        self.assertTrue(any("one file only" in e for e in errors(run(body=body))))
        body = form_body(**{"Screenshot": "see the binary"})
        self.assertTrue(any("drop the file" in e for e in errors(run(body=body))))

    def test_blank_screenshot(self):
        report = run(shot=viewer_png(bytes(1024)))
        self.assertTrue(any("looks blank" in e for e in errors(report)))

    def test_cropped_screenshot(self):
        image = Image.open(io.BytesIO(viewer_png(sample_frame()))).crop((0, 0, 300, 448))
        buffer = io.BytesIO()
        image.save(buffer, "PNG")
        self.assertTrue(any("not a Live Viewer screen" in e for e in errors(run(shot=buffer.getvalue()))))


@unittest.skipUnless(Image, "Pillow is needed for the screenshots")
class ScreenshotTest(unittest.TestCase):
    def test_every_viewer_pixel_size_and_effect(self):
        frame = sample_frame()
        for size in (3, 5, 7, 12):
            for lcd in (True, False):
                with self.subTest(size=size, lcd=lcd):
                    self.assertEqual(cs.decode_screenshot(viewer_png(frame, size, lcd)), frame)

    def test_inverted_colours(self):
        frame = sample_frame()
        png = viewer_png(frame, ink=(230, 230, 255), paper=(20, 20, 60))
        self.assertEqual(cs.decode_screenshot(png), frame)

    def test_not_an_image(self):
        with self.assertRaises(cs.CheckError):
            cs.decode_screenshot(b"GIF89a not really")


class BinaryTest(unittest.TestCase):
    def problems(self, data):
        report = cs.Report()
        app = cs.check_app(data, FW, report)
        return app, " ".join(errors(report))

    def test_valid_app(self):
        app, problems = self.problems(make_app(caps=0x21, api=4))
        self.assertEqual(problems, "")
        self.assertEqual(cs.cap_names(app["caps"], FW), ["FM", "CFG_PROXY"])

    def test_loader_checks(self):
        cases = {
            "ABI 2": make_app(abi=2),
            "needs API level 5, a header version 1 app gets level 4 at most": make_app(api=5),
            "needs API level 0": make_app(api=0),
            "(0x4)": make_app(caps=0x4),
            "linked at 0x20000000": make_app(vma=0x20000000),
            "4098 bytes of code": make_app(code=b"\0" * 4098),
            "entry point 0x3": make_app(entry=3),
            "3841 bytes of assets": make_app(assets=b"\0" * 3841),
            "code CRC": make_app(code_crc=1),
            "no printable ASCII name": make_app(name=""),
            'version "beta" is not a version UV Studio can compare': make_app(version="beta"),
            'version "1.0-rc.1" is not a version UV Studio can compare': make_app(version="1.0-rc.1"),
        }
        for expected, data in cases.items():
            with self.subTest(expected):
                app, problems = self.problems(data)
                self.assertIsNone(app)
                self.assertIn(expected, problems)

    def test_truncated_file(self):
        app, problems = self.problems(make_app()[:-1])
        self.assertIn("the header announces", problems)
        app, problems = self.problems(b"FAP1")
        self.assertIn("shorter than the 64-byte", problems)
        app, problems = self.problems(b"\0" * 64)
        self.assertIn("not an overlay app", problems)
        app, problems = self.problems(make_app(hdr=3))
        self.assertIn("app header version 3; the catalog takes versions 1 and 2", problems)

    def warnings(self, data):
        report = cs.Report()
        cs.check_app(data, FW, report)
        return [text for mark, text in report.lines if mark == "warning"]

    def test_header_version_2(self):
        app, problems = self.problems(make_app(hdr=2, api=5, assets=b"a" * (48 * 1024)))
        self.assertEqual(problems, "")
        self.assertEqual((app["hdr"], app["pages"]), (2, 14))
        code = paged_code()
        app, problems = self.problems(make_app(hdr=2, api=5, code=code, flags=0x1021))
        self.assertEqual(problems, "")
        self.assertEqual(app["pages"], 1 + 2 + 2)
        # a header version 1 app counts as it is converted for the pool
        app, _ = self.problems(make_app())
        self.assertEqual((app["hdr"], app["pages"]), (1, 2))

    def test_header_version_2_checks(self):
        cases = {
            "4098 bytes of code, 4096 at most (a larger app is a paged app)":
                make_app(hdr=2, code=b"\0" * 4098),
            "a paged app needs API level 5": make_app(hdr=2, api=4, code=paged_code(), flags=0x1001),
            "needs API level 6": make_app(hdr=2, api=6),
            "no FLV2 leaf directory": make_app(hdr=2, api=5, code=b"\0" * 5000, flags=0x1001),
            "the root CRC does not match": make_app(hdr=2, api=5, code=paged_code(root_crc=1), flags=0x1001),
            "leaf 1 does not fit": make_app(hdr=2, api=5, code=paged_code(win_size=0x400), flags=0x1001),
            "leaf 1 is empty": make_app(hdr=2, api=5, code=paged_code(leaves=(b"\x01" * 3000, b"")),
                                            flags=0x1001),
            "does not fit the code area or the overlay":
                make_app(hdr=2, api=5, code=paged_code(win_off=0x100), flags=0x1001),
            "silent service": make_app(hdr=2, flags=0x4001),
            "flags 0x1000 are not those of a header version 1 app": make_app(flags=0x1001),
            "flags 0x0020 are not those of a header version 1 app": make_app(flags=0x21),
            "not marked complete": make_app(flags=0),
            "a saved screen needs 1024 to 3840 bytes of assets": make_app(flags=0x9),
        }
        for expected, data in cases.items():
            with self.subTest(expected):
                app, problems = self.problems(data)
                self.assertIsNone(app)
                self.assertIn(expected, problems)

    def test_warnings(self):
        behind = dict(FW, radios={**FW["radios"], "UV-K1 / UV-K5 V3": 4})
        report = cs.Report()
        cs.check_app(make_app(hdr=2, api=5), behind, report)
        self.assertEqual([text for mark, text in report.lines if mark == "warning"],
                         ["Needs API level 5: not on UV-K1 / UV-K5 V3 yet, where the radio refuses to start it"])
        self.assertEqual(self.warnings(make_app(flags=0x601)),
                         ["Claims the APRS shortcut of the radio: installed before the official app, it takes its place"])
        self.assertEqual(self.warnings(make_app(hdr=2, api=5)), [])

    def test_zip_holds_one_app(self):
        data = make_app()
        self.assertEqual(cs.extract_app(zipped({"SkyWatch.app": data, "__MACOSX/._SkyWatch.app": b"x",
                                                "README.txt": b"hi"})), data)
        self.assertEqual(cs.extract_app(data), data)
        with self.assertRaisesRegex(cs.CheckError, "found 2"):
            cs.extract_app(zipped({"a.app": data, "b.app": data}))
        with self.assertRaisesRegex(cs.CheckError, "found 0"):
            cs.extract_app(zipped({"a.bin": data}))
        with self.assertRaisesRegex(cs.CheckError, "not a readable .zip"):
            cs.extract_app(b"PK\x03\x04 broken")
        with self.assertRaisesRegex(cs.CheckError, "exceeds the .* file limit"):
            cs.extract_app(zipped({"big.app": b"\0" * (cs.APP_FILE_MAX + 1)}))

    def test_pool_map_boundary(self):
        code = paged_code(root=b"\x00\xbf", leaves=(b"\1" * 4080,) * 64, win_off=4, win_size=4092)
        full = make_app(hdr=2, api=5, code=code, assets=b"a" * 3840, flags=0x1001)
        self.assertEqual(self.problems(full)[0]["pages"], 65)
        too_big = make_app(hdr=2, api=5, code=code, assets=b"a" * 3841, flags=0x1001)
        self.assertIn("it takes 264 KiB in the app pool (66 pages", self.problems(too_big)[1])


class UploadTest(unittest.TestCase):
    """The .app UV Studio uploaded to the Community Worker, named by its SHA-256."""
    BINARY = make_app(hdr=2, api=5, assets=b"a" * (48 * 1024))
    DIGEST = hashlib.sha256(BINARY).hexdigest()

    def report(self, status, data=b"", digest=DIGEST, **headers):
        """The report of a submission whose upload the Worker answers so. Only
        the connection is faked: urllib handles the answer, redirects included."""
        def answer(_, request):
            self.requests.append((request.full_url, request.get_header("Authorization")))
            message = email.message.Message()
            for name, value in headers.items():
                message[name] = value
            response = urllib.response.addinfourl(io.BytesIO(data), message, request.full_url, status)
            response.msg = ""
            return response
        self.requests = []
        body = form_body(**{"App binary": "```text\nuvstudio-upload:1:%s\n```" % digest,
                            "Screenshot": uvstudio_payload("screen", sample_frame())})
        env = {"COMMUNITY_WORKER_URL": "https://worker.example", "COMMUNITY_WORKER_TOKEN": "secret"}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(urllib.request.HTTPSHandler, "https_open", answer), \
                mock.patch.object(urllib.request.HTTPHandler, "http_open", answer):
            report = cs.check(body, FW, frozenset(), community=("f4xyz", []))
        # One request, to the Worker: its token goes nowhere else.
        self.assertEqual(self.requests, [("https://worker.example/apps/" + digest, "Bearer secret")])
        return report

    def test_reads_the_app_the_issue_names(self):
        report = self.report(200, self.BINARY)
        self.assertEqual(errors(report), [])
        self.assertEqual((report.app["pages"], report.binary), (14, self.BINARY))

    def test_refuses_another_file(self):
        report = self.report(200, make_app())
        self.assertIn("not the one this issue names", " ".join(errors(report)))

    def test_says_when_the_file_is_gone(self):
        self.assertIn("submit it again from UV Studio", " ".join(errors(self.report(404))))

    def test_never_follows_a_redirect(self):
        for status in (301, 302, 303, 307, 308):
            for target in ("https://elsewhere.example/", "http://worker.example/", "/apps/other"):
                with self.subTest(status=status, target=target):
                    self.assertIn("could not read the uploaded .app (HTTP %d)" % status,
                                  " ".join(errors(self.report(status, Location=target))))

    def test_the_report_names_the_text_it_checked(self):
        report = cs.Report()
        report.review = cs.review_mark("one text")
        self.assertIn(report.review, cs.render(report, FW).splitlines())
        self.assertNotEqual(report.review, cs.review_mark("another text"))


class FormTest(unittest.TestCase):
    def test_template_labels_match_the_parser(self):
        with open(os.path.join(ROOT, ".github", "ISSUE_TEMPLATE", "submit-app.yml")) as f:
            template = f.read()
        labels = re.findall(r"^ {6}label: (.+)$", template, re.M)
        self.assertEqual(labels, list(cs.FIELDS))
        self.assertEqual(template.count("          required: true"), cs.CHECKBOXES)
        self.assertEqual(re.findall(r"^ {8}- (\w+)$", template, re.M), list(cs.CATEGORIES))
        radios = template.split("    id: radios\n")[1].split("\n  - type:")[0]
        self.assertEqual(re.findall(r"^ {8}- label: (.+)$", radios, re.M), list(cs.RADIOS))
        self.assertEqual(list(FW["radios"]), list(cs.RADIOS))
        # the workflow starts on the binary field's heading
        with open(os.path.join(ROOT, ".github", "workflows", "check-submission.yml")) as f:
            self.assertIn("'### App binary'", f.read())

    def test_parse_form(self):
        fields = cs.parse_form(form_body().replace("\n", "\r\n"))
        self.assertEqual(fields["name"], "Sky Watch")
        self.assertEqual(fields["source"], "")
        self.assertEqual(set(fields), set(cs.FIELDS.values()))

    def test_escape(self):
        self.assertEqual(cs.esc("a|b\n<i>@x *y*"), "a\\|b &lt;i&gt;&#64;x \\*y\\*")

    def test_braille(self):
        frame = bytearray(1024)
        frame[0] = 1           # top-left pixel
        frame[7 * 128 + 127] = 0x80  # bottom-right pixel
        lines = cs.braille(bytes(frame)).split("\n")
        self.assertEqual((len(lines), {len(line) for line in lines}), (16, {64}))
        self.assertEqual(lines[0][0], "⠁")
        self.assertEqual(lines[15][63], "⢀")


if __name__ == "__main__":
    unittest.main()
