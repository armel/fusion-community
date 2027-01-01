#!/usr/bin/env python3
"""Check an app submission of the UV Studio community catalog.

In GitHub Actions (--event): reads the submission issue, takes the screen from
the UV Studio payload of its text and the .app UV Studio uploaded (worker/), or
downloads its two attachments, checks the .app the way the radio's loader does and against the
community catalog (a new app, or an update by its author), decodes the Live
Viewer screenshot, then posts or updates one report comment, labels the issue
and names it after the app.

Locally: check_submission.py --body issue.md [--app App.zip] [--screenshot shot.png] [--owner LOGIN]
prints the report; --app and --screenshot replace the attachment downloads,
--owner checks the app against apps.json as a submission of that account.
"""
import argparse
import base64
import hashlib
import io
import json
import os
import re
import struct
import sys
import urllib.error
import urllib.request
from urllib.parse import urlsplit
import zipfile
import zlib

from k10_hardware import k10_hardware

HERE = os.path.dirname(os.path.abspath(__file__))
# Named after the repository's first name, kept: the bot finds its report
# on existing issues by it.
MARKER = "<!-- uvstudio-community-check -->"
BOT = "github-actions[bot]"
USER_AGENT = "fusion-community-check"

# Issue form labels (.github/ISSUE_TEMPLATE/submit-app.yml) -> field keys.
FIELDS = {
    "App name": "name",
    "Author": "author",
    "Category": "category",
    "Description": "description",
    "Works on": "radios",
    "Firmware tested": "firmware",
    "Source code": "source",
    "Screenshot": "screenshot",
    "App binary": "binary",
    "Checks": "checks",
}
CATEGORIES = ("Radio", "Tools", "Games", "Demos")
# The radios of the form and of firmware.json -> their id in apps.json, the one
# of UV Studio's js/radio-profiles.js.
RADIOS = {"UV-K1 / UV-K5 V3": "k1k5v3", "UV-K10 Pro": "k10pro", "TK11": "tk11"}
# The radios of an entry of apps.json without "radios": it was published before
# the form asked.
FIRST_RADIOS = ("k1k5v3", "k10pro")
CHECKBOXES = 3

APP_MAGIC = 0x31504146   # "FAP1"
# app_header_t: magic hdr_version abi_major api_min code_size code_crc32
# entry_off flags name[16] version[16] link_vma required_caps asset_size asset_crc
HEADER = struct.Struct("<IHBBIIHH16s16sIIHH")

# The format of an app (App/apps/app_overlay.h), the same on every radio.
# Header version 1: the fixed app slots of the firmwares up to v7.0.0, which
# UV Studio converts when it installs the app in the app pool. Header
# version 2: the app pool, where an app takes 4 KiB pages: its header page,
# its code, its assets past the header page and its record log.
SECTOR = 0x1000
OVERLAY_MAX = 0x1000          # the code copied into the overlay RAM
HEADER_ASSET_MAX = 0xF00      # the assets kept in the header page
MAP_MAX = 64                  # pages past the header page
FLAG_COMMITTED = 0x0001
FLAG_SCREEN_SAVER = 0x0002
FLAG_EXIT_TO_MAIN = 0x0004
FLAG_SAVE_SCREEN = 0x0008
FLAG_LOG_MASK = 0x00F0        # record log sectors (header version 2)
FLAG_SHORTCUT_MASK = 0x0F00
FLAG_PAGED = 0x1000           # header version 2: a root and leaves
FLAG_SILENT_SERVICE = 0x4000  # a resident one-shot job: official apps only
SCREEN_SAVE_LEN = 1024
FLAGS_ALLOWED = {
    1: FLAG_COMMITTED | FLAG_SCREEN_SAVER | FLAG_EXIT_TO_MAIN | FLAG_SAVE_SCREEN | FLAG_SHORTCUT_MASK,
    2: FLAG_COMMITTED | FLAG_SCREEN_SAVER | FLAG_EXIT_TO_MAIN | FLAG_SAVE_SCREEN | FLAG_SHORTCUT_MASK
       | FLAG_LOG_MASK | FLAG_PAGED,
}
API_LEAVES = 5                # a paged app needs this API level
# Paged code area: app_leaf_dir_t, then count x app_leaf_t, the root, the leaves.
LEAF_DIR = struct.Struct("<IIHHHHB3x")
LEAF = struct.Struct("<IHHI")
LEAF_MAGIC = 0x32564C46       # "FLV2"
LEAF_MAX = 64

BINARY_MAX = 1 << 20     # downloaded zip
APP_FILE_MAX = HEADER.size + HEADER_ASSET_MAX + MAP_MAX * SECTOR
SHOT_MAX = 5 << 20       # downloaded screenshot
SHOT_PIXELS = 1 << 22    # decoded screenshot

# Attachments of an issue: new and legacy GitHub upload URLs, nothing else.
ATTACHMENT = re.compile(
    r"https://(?:github\.com/user-attachments/(?:assets|files)/"
    r"|github\.com/[\w.-]+/[\w.-]+/files/"
    r"|user-images\.githubusercontent\.com/)[\w./%-]+")
# What UV Studio's "Propose an app" panel writes in a field instead of an
# attachment: the raw-deflated 1024 LCD bytes, in base64url (its earlier
# versions wrote the .app that way too), and the SHA-256 of the .app it
# uploaded to the Community Worker (worker/).
PAYLOAD = re.compile(r"\buvstudio-(app|screen):1:([A-Za-z0-9_-]+)")
UPLOAD = re.compile(r"\buvstudio-upload:1:([0-9a-f]{64})\b")

LABELS = {
    "app-submission": ("1f6feb", "App submitted through the form"),
    "check-passed": ("2da44e", "The submission check found no problem"),
    "check-failed": ("d73a4a", "The submission check found problems to fix"),
}


class CheckError(Exception):
    pass


class Report:
    def __init__(self):
        self.lines = []     # (mark, Markdown text)
        self.fields = None  # form fields once the body follows the form
        self.binary = None  # the .app bytes once extracted
        self.app = None     # header facts once the binary is read
        self.frame = None   # 1024 LCD bytes once the screenshot is decoded
        self.review = None  # review_mark of the issue, once it is ready

    def ok(self, text):
        self.lines.append(("ok", text))

    def warn(self, text):
        self.lines.append(("warning", text))

    def error(self, text):
        self.lines.append(("error", text))

    @property
    def errors(self):
        return sum(mark == "error" for mark, _ in self.lines)


def load_firmware(path=os.path.join(HERE, "firmware.json")):
    with open(path) as f:
        fw = json.load(f)
    fw["link_vma"] = int(fw["link_vma"], 0)
    return fw


def esc(text):
    """User text made inert in Markdown: one line, no HTML, mention or formatting."""
    text = " ".join(str(text).split())
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("@", "&#64;")
    return re.sub(r"([\\`*_\[\]|~])", r"\\\1", text)


def same_name(a, b):
    return " ".join(a.split()).casefold() == " ".join(b.split()).casefold()


def catalog_id(name):
    """UV Studio's id of an app: its name in lowercase alphanumerics. DSC RX
    was first shipped as ATIS DSC RX: UV Studio gives both the id atisdscrx
    (js/app-catalog.js appCatalogId), so that a renamed copy updates the other."""
    app_id = re.sub(r"[^a-z0-9]", "", name.lower())
    return "atisdscrx" if app_id == "dscrx" else app_id


def parse_form(body):
    """{field key: value} of an issue form body made of '### Label' blocks."""
    fields = {}
    body = "\n" + (body or "").replace("\r\n", "\n")
    for block in re.split(r"\n### ", body)[1:]:
        label, _, value = block.partition("\n")
        key = FIELDS.get(label.strip())
        if key:
            value = value.strip()
            fields[key] = "" if value == "_No response_" else value
    return fields


def declared_radios(f):
    """The ids of the radios ticked in the form, None without the field: a
    submission prepared before it existed, by a UV Studio page still open."""
    if "radios" not in f:
        return None
    ticked = {line.strip() for line in re.findall(r"^- \[[xX]\] (.+)$", f["radios"], re.M)}
    return [radio for label, radio in RADIOS.items() if label in ticked]


def listed_radios(f):
    """The radios UV Studio lists a version for ("radios" in apps.json): those
    its author declares, nothing added and nothing removed. The first ones when
    the submission does not say."""
    declared = declared_radios(f)
    return list(FIRST_RADIOS) if declared is None else declared


def radio_names(ids):
    return ", ".join(label for label, radio in RADIOS.items() if radio in ids)


def check_form(f, report):
    """Field checks; False when the body no longer follows the form at all."""
    missing = [label for label, key in FIELDS.items() if key not in f and key != "radios"]
    if missing:
        report.error("The issue no longer follows the submission form (missing: %s). "
                     "Open a new submission from the form." % ", ".join(missing))
        return False
    before = report.errors
    one_line = lambda value, low, high: "\n" not in value and low <= len(value) <= high
    if not one_line(f["name"], 1, 16):
        report.error("**App name**: one line, 16 characters at most.")
    if not one_line(f["author"], 1, 24):
        report.error("**Author**: one line, 24 characters at most.")
    if f["category"] not in CATEGORIES:
        report.error("**Category**: one of %s." % ", ".join(CATEGORIES))
    if not one_line(f["description"], 10, 140):
        report.error("**Description**: one sentence, 10 to 140 characters (now %d)." % len(f["description"]))
    if declared_radios(f) == []:
        report.error("**Works on**: tick the radios this version works on, one at least.")
    if not one_line(f["firmware"], 0, 40):
        report.error("**Firmware tested**: one line, 40 characters at most, or leave it empty.")
    if f["source"] and not re.fullmatch(r"https://[^\s<>|\"'`\\]{4,200}", f["source"]):
        report.error("**Source code**: an https:// link, or leave it empty.")
    if len(re.findall(r"^- \[[xX]\] ", f["checks"], re.M)) != CHECKBOXES:
        report.error("**Checks**: tick the %d boxes." % CHECKBOXES)
    if report.errors == before:
        report.ok("Form complete")
    return True


def download(url, limit):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = response.read(limit + 1)
    except (urllib.error.URLError, OSError) as e:
        raise CheckError("could not download the attachment (%s)." % esc(e))
    if len(data) > limit:
        raise CheckError("the attachment is over %d KiB." % (limit >> 10))
    return data


def attachment(text, limit):
    """The one file uploaded in a form field."""
    urls = list(dict.fromkeys(m.group(0) for m in ATTACHMENT.finditer(text)))
    if not urls:
        raise CheckError("drop the file in this field of the form.")
    if len(urls) > 1:
        raise CheckError("one file only (found %d)." % len(urls))
    return download(urls[0], limit)


def payload(text, kind, limit):
    """The bytes of the UV Studio payload of a form field, None without one."""
    found = [m.group(2) for m in PAYLOAD.finditer(text) if m.group(1) == kind]
    if not found:
        return None
    if len(found) > 1:
        raise CheckError("one UV Studio payload only (found %d)." % len(found))
    try:
        inflater = zlib.decompressobj(-15)
        data = inflater.decompress(base64.urlsafe_b64decode(found[0] + "=" * (-len(found[0]) % 4)), limit + 1)
    except (ValueError, zlib.error) as e:
        raise CheckError("the UV Studio payload is damaged (%s)." % esc(e))
    if len(data) > limit or not inflater.eof:
        raise CheckError("the UV Studio payload is damaged or too large.")
    return data


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuses redirects: urllib would send the Worker's token along, to any host."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def upload_request(digest, method="GET"):
    """The Community Worker's answer about an uploaded .app."""
    origin = urlsplit(os.environ.get("COMMUNITY_WORKER_URL", ""))
    token = os.environ.get("COMMUNITY_WORKER_TOKEN", "")
    if origin.scheme != "https" or not origin.hostname or not token:
        raise CheckError("the Community Worker is not configured.")
    request = urllib.request.Request(
        "https://%s/apps/%s" % (origin.netloc, digest), method=method,
        headers={"Authorization": "Bearer " + token, "User-Agent": USER_AGENT})
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=30) as response:
            return response.read(APP_FILE_MAX + 1)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise CheckError("the uploaded .app is no longer available: submit it again from UV Studio.")
        raise CheckError("could not read the uploaded .app (HTTP %d)." % e.code)
    except OSError as e:
        raise CheckError("could not reach the Community Worker (%s)." % esc(e))


def uploaded(text):
    """The .app a form field names by its SHA-256, None without one."""
    found = UPLOAD.findall(text)
    if not found:
        return None
    if len(found) > 1:
        raise CheckError("one uploaded .app only (found %d)." % len(found))
    data = upload_request(found[0])
    if hashlib.sha256(data).hexdigest() != found[0]:
        raise CheckError("the uploaded .app is not the one this issue names.")
    return data


def forget_upload(body):
    """Erases the uploaded .app of a published submission; it expires anyway."""
    for digest in set(UPLOAD.findall(parse_form(body).get("binary", ""))):
        try:
            upload_request(digest, "DELETE")
        except CheckError as e:
            print("uploaded .app: %s" % e)


def review_mark(body):
    """Names the text of an issue in the bot's report: a maintainer publishes
    only what the bot checked, not a later edit."""
    return "<!-- uvstudio-community-review:%s -->" % hashlib.sha256((body or "").encode()).hexdigest()


def extract_app(data):
    """The .app of the binary attachment: a zip holding one .app, or the .app itself."""
    if data[:4] == struct.pack("<I", APP_MAGIC):
        return data
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        apps = [i for i in archive.infolist()
                if not i.is_dir() and i.filename.lower().endswith(".app")
                and not i.filename.startswith("__MACOSX/")
                and not os.path.basename(i.filename).startswith(".")]
        if len(apps) != 1:
            raise CheckError("the zip must hold exactly one .app file (found %d)." % len(apps))
        if apps[0].flag_bits & 1:
            raise CheckError("the zip is encrypted.")
        if apps[0].file_size > APP_FILE_MAX:
            raise CheckError("the .app exceeds the %d-byte file limit." % APP_FILE_MAX)
        return archive.read(apps[0])
    except (zipfile.BadZipFile, zipfile.LargeZipFile, NotImplementedError, EOFError, zlib.error) as e:
        raise CheckError("not a readable .zip (%s)." % esc(e))


def header_text(raw):
    text = raw.split(b"\0")[0]
    return text.decode("ascii") if all(0x20 <= c < 0x7F for c in text) else None


def cap_names(caps, fw):
    names = [name for name, bit in fw["caps"].items() if caps & bit]
    unknown = caps & ~sum(fw["caps"].values())
    return names + (["0x%X" % unknown] if unknown else [])


def pool_pages(code_size, asset_size, flags):
    """The 4 KiB pages an app takes in the app pool, its header page included
    (app_overlay.c app_launch). A header version 1 app installed there is
    converted without a record log, so the same count holds for it."""
    sectors = lambda n: -(-max(0, n) // SECTOR)
    return 1 + sectors(code_size) + sectors(asset_size - HEADER_ASSET_MAX) + ((flags & FLAG_LOG_MASK) >> 4)


def leaf_problems(code, entry):
    """What app_leaf_open and leaf_load would refuse in the code area of a
    paged app, the CRCs of its root and leaves included."""
    if len(code) < LEAF_DIR.size:
        return ["the paged code area has no leaf directory"]
    magic, root_crc, root_off, root_size, win_off, win_size, count = LEAF_DIR.unpack_from(code)
    if magic != LEAF_MAGIC:
        return ["the paged code area has no FLV2 leaf directory: build it with the current app SDK"]
    if count > LEAF_MAX:
        return ["%d leaves, %d at most" % (count, LEAF_MAX)]
    table_end = LEAF_DIR.size + count * LEAF.size
    if (root_off < table_end or root_size < 2 or root_off + root_size > len(code) or entry > root_size - 2
            or win_off < root_size or win_off > OVERLAY_MAX or win_size > OVERLAY_MAX - win_off
            or (win_off | win_size) & 3):
        return ["the leaf directory does not fit the code area or the overlay"]
    problems = []
    if zlib.crc32(code[root_off:root_off + root_size]) != root_crc:
        problems.append("the root CRC does not match")
    for n in range(count):
        off, size, _, crc = LEAF.unpack_from(code, LEAF_DIR.size + n * LEAF.size)
        if not size:
            problems.append("leaf %d is empty, which the firmware refuses to load" % n)
        elif size > win_size or off + size > len(code):
            problems.append("leaf %d does not fit its window or the code area" % n)
        elif zlib.crc32(code[off:off + size]) != crc:
            problems.append("the CRC of leaf %d does not match" % n)
    return problems


def code_parts(code, paged):
    """The blocks of a checked code area that are loaded as one: the root and
    each leaf of a paged app."""
    if not paged:
        return [code]
    _, _, root, size, _, _, count = LEAF_DIR.unpack_from(code)
    leaves = [LEAF.unpack_from(code, LEAF_DIR.size + n * LEAF.size) for n in range(count)]
    return [code[root:root + size]] + [code[leaf[0]:leaf[0] + leaf[1]] for leaf in leaves]


def check_app(data, fw, report):
    """The header facts, after the checks of the radio's loader
    (app_read_validated_header, app_leaf_open) and of UV Studio's installer,
    and the limits of the community catalog."""
    if len(data) < HEADER.size:
        report.error("**App binary**: shorter than the 64-byte app header.")
        return None
    (magic, hdr_version, abi, api_min, code_size, code_crc, entry, flags, name, version,
     vma, caps, asset_size, asset_crc) = HEADER.unpack_from(data)
    if magic != APP_MAGIC:
        report.error("**App binary**: not an overlay app (no FAP1 header).")
        return None
    limits = fw["headers"].get(str(hdr_version))
    if limits is None:
        report.error("**App binary**: app header version %d; the catalog takes versions %s."
                     % (hdr_version, " and ".join(sorted(fw["headers"]))))
        return None
    paged = hdr_version >= 2 and bool(flags & FLAG_PAGED)
    pages = pool_pages(code_size, asset_size, flags)
    app = {"name": header_text(name), "version": header_text(version), "api": api_min,
           "caps": caps, "code": code_size, "assets": asset_size, "hdr": hdr_version,
           "flags": flags, "pages": pages}
    problems = []
    if not app["name"]:
        problems.append("the header has no printable ASCII name")
    if not app["version"]:
        problems.append("the header has no printable ASCII version")
    elif version_parts(app["version"]) is None:
        problems.append("version \"%s\" is not a version UV Studio can compare: numbers, then an optional "
                        "suffix of letters and digits (1.2, 1.2.3, 1.2-rc1)" % esc(app["version"]))
    if abi != fw["abi_major"]:
        problems.append("built for ABI %d, the firmware runs ABI %d" % (abi, fw["abi_major"]))
    if not 1 <= api_min <= limits["api_level"]:
        problems.append("needs API level %d, a header version %d app gets level %d at most"
                        % (api_min, hdr_version, limits["api_level"]))
    elif paged and api_min < API_LEAVES:
        problems.append("a paged app needs API level %d at least, it asks for %d" % (API_LEAVES, api_min))
    unknown = caps & ~sum(fw["caps"].values())
    if unknown:
        problems.append("requires capabilities the firmware does not provide (0x%X)" % unknown)
    if vma != fw["link_vma"]:
        problems.append("linked at 0x%08X instead of 0x%08X" % (vma, fw["link_vma"]))
    if not flags & FLAG_COMMITTED:
        problems.append("the header is not marked complete (flag 0x1): pack it with pack_app.py")
    if flags & FLAG_SILENT_SERVICE:
        problems.append("declares a resident silent service (flag 0x4000), which only official apps may")
    stray = flags & ~FLAGS_ALLOWED[hdr_version] & ~FLAG_SILENT_SERVICE
    if stray:
        problems.append("flags 0x%04X are not those of a header version %d app" % (stray, hdr_version))
    code_max = limits.get("code_max", MAP_MAX * SECTOR if paged else OVERLAY_MAX)
    if not 2 <= code_size <= code_max:
        problems.append("%d bytes of code, %d at most%s" % (code_size, code_max,
                        " (a larger app is a paged app)" if hdr_version >= 2 and not paged else ""))
    elif entry & 1 or entry > code_size - 2:
        problems.append("entry point 0x%X outside the code" % entry)
    if asset_size > limits.get("asset_max", 0xFFFF):
        problems.append("%d bytes of assets, %d at most" % (asset_size, limits["asset_max"]))
    if flags & FLAG_SAVE_SCREEN and not SCREEN_SAVE_LEN <= asset_size <= HEADER_ASSET_MAX:
        problems.append("a saved screen needs %d to %d bytes of assets, it has %d"
                        % (SCREEN_SAVE_LEN, HEADER_ASSET_MAX, asset_size))
    pages_max = min(1 + MAP_MAX, limits.get("pool_pages_max", 1 + MAP_MAX)) if hdr_version >= 2 else None
    if pages_max and pages > pages_max:
        problems.append("it takes %d KiB in the app pool (%d pages of 4 KiB with its header page%s), "
                        "a community app %d KiB at most"
                        % (pages * 4, pages, " and its record log" if flags & FLAG_LOG_MASK else "",
                           pages_max * 4))
    if len(data) != HEADER.size + code_size + asset_size:
        problems.append("the file is %d bytes, the header announces 64 + %d + %d"
                        % (len(data), code_size, asset_size))
    else:
        code = data[HEADER.size:HEADER.size + code_size]
        if zlib.crc32(code) != code_crc:
            problems.append("the code CRC does not match")
        elif paged and not problems:
            problems += leaf_problems(code, entry)
        if zlib.crc32(data[HEADER.size + code_size:]) & 0xFFFF != asset_crc:
            problems.append("the asset CRC does not match")
    for problem in problems:
        report.error("**App binary**: %s." % problem)
    if problems:
        return None
    report.ok("App binary: valid header, sizes and CRCs, like the radio's loader checks them")
    if hdr_version == 1:
        report.ok("Header version 1: installs on every firmware, fixed app slots or app pool (%d KiB there)"
                  % (pages * 4))
    else:
        report.ok("Header version 2: for the firmwares with the app pool, where it takes %d KiB" % (pages * 4))
    short = [radio for radio, level in fw.get("radios", {}).items() if level < api_min]
    if short:
        report.warn("Needs API level %d: not on %s yet, where the radio refuses to start it"
                    % (api_min, ", ".join(short)))
    shortcut = (flags & FLAG_SHORTCUT_MASK) >> 8
    if shortcut:
        report.warn("Claims the %s shortcut of the radio: installed before the official app, it takes its place"
                    % fw.get("shortcuts", {}).get(str(shortcut), "#%d" % shortcut))
    app["hardware"] = k10_hardware(code_parts(code, paged))
    app["id"] = catalog_id(app["name"])
    return app


def lcd_pages(rows):
    """The 1024 bytes of the LCD: 8 pages of 128 column bytes, bit 0 on top."""
    out = bytearray(1024)
    for y in range(64):
        for x in range(128):
            if rows[y][x]:
                out[(y >> 3) * 128 + x] |= 1 << (y & 7)
    return bytes(out)


def decode_screenshot(data):
    """The 1024 LCD bytes of a Live Viewer screenshot: 128 x 64 cells, each
    read at its centre against the glass in its corner (the gap of the LCD
    effect; without it, the majority of cells, unlit on most screens)."""
    from PIL import Image
    try:
        image = Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "WEBP"))
        if image.width * image.height > SHOT_PIXELS:
            raise CheckError("the image is too large; save it again from the Live Viewer.")
        image = image.convert("L")
    except CheckError:
        raise
    except Exception as e:
        raise CheckError("not a readable PNG (%s)." % esc(e))
    ratio = image.width / image.height
    if image.width < 128 or image.height < 64 or not 1.3 <= ratio <= 2.1:
        raise CheckError("%d x %d pixels is not a Live Viewer screen; save it with the Space "
                         "key, without cropping or a window around it." % (image.width, image.height))
    px, cw, ch = image.load(), image.width / 128, image.height / 64
    corners = sorted(px[int((x + 1) * cw) - 1, int((y + 1) * ch) - 1] for y in range(64) for x in range(128))
    glass = corners[len(corners) // 2]
    centre = [[px[int(x * cw + (cw - 1) / 2), int(y * ch + (ch - 1) / 2)] for x in range(128)]
              for y in range(64)]
    far = max(abs(v - glass) for row in centre for v in row)
    frame = lcd_pages([[int(abs(v - glass) > far / 2) for v in row] for row in centre])
    if far < 32 or frame in (bytes(1024), b"\xff" * 1024):
        raise CheckError("the screen looks blank.")
    return frame


def braille(frame):
    """The screen as 16 lines of 64 braille characters, 2 x 4 pixels each."""
    dots = ((0, 0, 0x01), (0, 1, 0x02), (0, 2, 0x04), (1, 0, 0x08),
            (1, 1, 0x10), (1, 2, 0x20), (0, 3, 0x40), (1, 3, 0x80))
    lit = lambda x, y: frame[(y >> 3) * 128 + x] >> (y & 7) & 1
    return "\n".join("".join(chr(0x2800 + sum(bit for dx, dy, bit in dots if lit(2 * cx + dx, 4 * cy + dy)))
                             for cx in range(64)) for cy in range(16))


def official_ids(fw, token=None):
    """Catalog ids of the official apps, from every archive/apps/v* folder."""
    def get(path):
        headers = {"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT}
        if token:
            headers["Authorization"] = "Bearer " + token
        url = "https://api.github.com/repos/%s/contents/%s" % (fw["official_repo"], path)
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as response:
            return json.load(response)
    ids = set()
    for entry in get(fw["official_apps"]):
        if entry["type"] == "dir" and re.fullmatch(r"v\d[\w.]*", entry["name"]):
            ids.update(catalog_id(e["name"][:-4]) for e in get(entry["path"]) if e["name"].endswith(".app"))
    return ids


def community_apps(root=os.path.dirname(HERE)):
    """The apps published in the community catalog (apps.json)."""
    path = os.path.join(root, "apps.json")
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return json.load(f)["apps"]


# The suffix is letters then digits (rc1, beta2): UV Studio orders suffixes
# with localeCompare(numeric), whose place for punctuation (rc.1, rc-2) this
# check does not reproduce.
VERSION = re.compile(r"v?(\d+(?:\.\d+)*)(?:[-_]?([a-z]+\d*))?", re.I)


def version_parts(version):
    """(numbers, pre-release suffix) of an app version, None when it is not one."""
    match = VERSION.fullmatch(version.strip())
    return (tuple(int(n) for n in match.group(1).split(".")), (match.group(2) or "").lower()) if match else None


def natural(text):
    return [(0, int(part), "") if part.isdigit() else (1, 0, part) for part in re.findall(r"\d+|\D+", text)]


def compare_versions(a, b):
    """-1, 0 or 1, None when either is not a version: numbers, then an
    optional pre-release suffix, a release coming after its pre-releases
    (1.0-rc1 < 1.0 = 1.0.0 < 1.0.1). The rule of UV Studio
    (js/flash.js appCompareVersions, js/app-catalog.js compareAppVersions),
    which shows a published version as an update only when it is newer by it."""
    pa, pb = version_parts(a), version_parts(b)
    if pa is None or pb is None:
        return None
    width = max(len(pa[0]), len(pb[0]))
    na, nb = pa[0] + (0,) * (width - len(pa[0])), pb[0] + (0,) * (width - len(pb[0]))
    if na != nb:
        return -1 if na < nb else 1
    (sa, sb) = (pa[1], pb[1])
    if sa == sb:
        return 0
    if not sa or not sb:
        return 1 if not sa else -1
    return -1 if natural(sa) < natural(sb) else (1 if natural(sa) > natural(sb) else 0)


def catalog_update(app, owner, published):
    """The community catalog entry the app would replace, None for a new app,
    and what keeps it out as (form field, problem), else None. Only the author
    of the first publication may update an app, with a newer version."""
    old = next((entry for entry in published if entry["id"] == app["id"]), None)
    if old and old["owner"].lower() != owner.lower():
        return old, ("App name", "the catalog id `%s` belongs to the app of %s; rename this one."
                     % (app["id"], esc(old["owner"])))
    if old and (compare_versions(app["version"], old["version"]) or 0) <= 0:
        return old, ("App binary", "version %s is not newer than the published %s."
                     % (esc(app["version"]), esc(old["version"])))
    return old, None


# What UV Studio needs of a published version to install it.
VARIANT_FIELDS = ("version", "file", "size", "codeSize", "assetSize", "sha256", "api", "caps", "flags",
                  "radios", "issue", "published")


def legacy_variant(old):
    """The header version 1 version of a catalog entry, for the firmwares
    without the app pool, once a header version 2 version replaces it: the
    entry itself when it is one (an entry without "hdr" predates header
    version 2), else the one it already keeps, None without any."""
    if old.get("hdr", 1) == 1:
        return dict({key: old[key] for key in VARIANT_FIELDS if key in old}, hdr=1)
    return old.get("legacy")


def check_radios(f, app, old, report):
    """Which radios UV Studio will list the version for, those of them without
    the hardware it uses, and those that lose the app with it."""
    listed = listed_radios(f)
    if not listed:
        return   # check_form has said so
    report.ok("UV Studio lists it for: %s%s" % (radio_names(listed), "" if "radios" in f else
                                                " (the submission does not say which radios it works on)"))
    without = [radio for radio in listed if radio != "k10pro"]
    if app["hardware"] and without:
        report.warn("Uses the %s of the UV-K10 Pro, and is listed for: %s. Ask its author how it does without"
                    % (" and the ".join(app["hardware"]), radio_names(without)))
    if old:
        def served(*versions):
            return {radio for version in versions if version for radio in version.get("radios", FIRST_RADIOS)}
        legacy = legacy_variant(old) if app["hdr"] >= 2 else None
        lost = served(old, old.get("legacy")) - set(listed) - served(legacy)
        if lost:
            report.warn("No longer listed for: %s. The published %s is; tick it too if this version works there"
                        % (radio_names(lost), esc(old["version"])))


def check(body, fw, official, files=None, community=None):
    """The report of a submission. official: catalog ids of the official apps,
    None when unknown. files: local bytes replacing the 'binary' and
    'screenshot' attachments. community: (GitHub login of the submitter,
    community_apps()), None to leave the community catalog out."""
    files = files or {}
    report = Report()
    f = parse_form(body)
    if not check_form(f, report):
        return report
    report.fields = f

    try:
        data = files.get("binary")
        if data is None:
            data = payload(f["binary"], "app", APP_FILE_MAX)
        if data is None:
            data = uploaded(f["binary"])
        if data is None:
            data = attachment(f["binary"], BINARY_MAX)
        report.binary = extract_app(data)
        report.app = check_app(report.binary, fw, report)
    except CheckError as e:
        report.error("**App binary**: %s" % e)
    app = report.app
    if app:
        if not same_name(f["name"], app["name"]):
            report.error('**App name**: the app header names it "%s", the form says "%s". Use the '
                         "header's name: the radio and the catalog show it." % (esc(app["name"]), esc(f["name"])))
        if not app["id"]:
            report.error("**App name**: needs at least one letter or digit.")
        elif app["id"] in (official or frozenset()) or app["id"] in fw.get("reserved_ids", ()):
            report.error("**App name**: an official app already uses the catalog id `%s`; rename the app."
                         % app["id"])
        elif official is None:
            report.warn("Could not read the official app list: name clash checked against the known names only")
        else:
            report.ok("No official app uses the catalog id `%s`" % app["id"])
        old = None
        if app["id"] and community is not None:
            old, problem = catalog_update(app, *community)
            if problem:
                report.error("**%s**: %s" % problem)
                old = None   # it replaces nothing
            elif old:
                report.ok("Updates the published %s %s (#%d)"
                          % (esc(old["name"]), esc(old["version"]), old["issue"]))
                legacy = legacy_variant(old) if app["hdr"] >= 2 else None
                if legacy:
                    report.ok("Radios whose firmware has no app pool keep version %s" % esc(legacy["version"]))
            else:
                report.ok("No community app uses the catalog id `%s`" % app["id"])
        check_radios(f, app, old, report)

    try:
        frame = None if "screenshot" in files else payload(f["screenshot"], "screen", 1024)
        if frame is None:
            report.frame = decode_screenshot(files.get("screenshot") or attachment(f["screenshot"], SHOT_MAX))
            report.ok("Screenshot: decoded as a 128 x 64 Live Viewer screen (preview below)")
        elif len(frame) != 1024 or frame in (bytes(1024), b"\xff" * 1024):
            raise CheckError("the UV Studio screen is blank or not 128 x 64 pixels.")
        else:
            report.frame = frame
            report.ok("Screenshot: 128 x 64 screen sent by UV Studio (preview below)")
    except CheckError as e:
        report.error("**Screenshot**: %s" % e)
    return report


def render(report, fw):
    marks = {"ok": "✅", "warning": "⚠️", "error": "❌"}
    n = report.errors
    head = "✅ ready for review" if not n else "❌ %d problem%s to fix" % (n, "s" if n > 1 else "")
    out = [MARKER]
    if report.review:
        out.append(report.review)
    out.extend(["## Submission check: " + head, ""])
    out += ["- %s %s" % (marks[mark], text) for mark, text in report.lines]
    f, app = report.fields, report.app
    if f and app:
        caps = ", ".join(cap_names(app["caps"], fw)) or "none"
        source = "<%s>" % f["source"] if f["source"] else "not given"
        out += ["", "### App", "",
                "| | |", "|---|---|",
                "| Name | %s %s (catalog id `%s`) |" % (esc(app["name"]), esc(app["version"]), app["id"]),
                "| Author | %s |" % esc(f["author"]),
                "| Category | %s |" % esc(f["category"]),
                "| Description | %s |" % esc(f["description"]),
                "| Header | version %d (%s) |" % (app["hdr"], fw["headers"][str(app["hdr"])]["firmware"]),
                "| Code | %d bytes%s |" % (app["code"], ", paged" if app["hdr"] >= 2 and app["flags"] & FLAG_PAGED else ""),
                "| Assets | %d bytes |" % app["assets"],
                "| App pool | %d KiB%s |" % (app["pages"] * 4, ", %d KiB of record log" % ((app["flags"] & FLAG_LOG_MASK) >> 2)
                                          if app["hdr"] >= 2 and app["flags"] & FLAG_LOG_MASK else ""),
                "| Needs | API level %d, capabilities: %s |" % (app["api"], caps),
                "| Works on | %s |" % (radio_names(declared_radios(f) or []) or "not given"),
                "| Tested on | %s |" % (esc(f["firmware"]) or "not given"),
                "| Source | %s |" % source]
    if report.frame:
        out += ["", "### Screenshot as the catalog reads it", "", "```text", braille(report.frame), "```"]
    out += ["", "---", "Everything is in order: a maintainer will review the app." if not n else
            "Edit this issue to fix the problems: the check runs again after each edit."]
    return "\n".join(out) + "\n"


class GitHub:
    def __init__(self, repo, token):
        self.repo, self.token = repo, token

    def call(self, method, path, data=None):
        request = urllib.request.Request(
            "https://api.github.com/repos/%s/%s" % (self.repo, path), method=method,
            data=None if data is None else json.dumps(data).encode(),
            headers={"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT,
                     "Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read()
        return json.loads(body) if body else None

    def publish(self, issue, text, passed, title):
        """One report comment per issue, updated in place; labels; the issue title."""
        number = issue["number"]
        comments = self.call("GET", "issues/%d/comments?per_page=100" % number)
        mine = [c for c in comments if c["user"]["login"] == BOT and MARKER in (c["body"] or "")]
        if mine:
            self.call("PATCH", "issues/comments/%d" % mine[0]["id"], {"body": text})
        else:
            self.call("POST", "issues/%d/comments" % number, {"body": text})
        for name, (color, description) in LABELS.items():
            try:
                self.call("POST", "labels", {"name": name, "color": color, "description": description})
            except urllib.error.HTTPError as e:
                if e.code != 422:   # 422: the label exists
                    raise
        verdict, stale = ("check-passed", "check-failed") if passed else ("check-failed", "check-passed")
        self.call("POST", "issues/%d/labels" % number, {"labels": ["app-submission", verdict]})
        if any(label["name"] == stale for label in issue.get("labels", [])):
            self.call("DELETE", "issues/%d/labels/%s" % (number, stale))
        if title and issue["title"] != title:
            self.call("PATCH", "issues/%d" % number, {"title": title})


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--event", help="GitHub event JSON: check its issue and report on it")
    ap.add_argument("--body", help="issue body file to check locally")
    ap.add_argument("--app", help="local .zip or .app instead of the binary attachment")
    ap.add_argument("--screenshot", help="local image instead of the screenshot attachment")
    ap.add_argument("--offline", action="store_true", help="skip the official app list")
    ap.add_argument("--owner", help="with --body: GitHub login of the submitter, to check against apps.json")
    args = ap.parse_args()
    if bool(args.event) == bool(args.body):
        ap.error("give --event or --body")

    fw = load_firmware()
    token = os.environ.get("GITHUB_TOKEN")
    issue = None
    owner = args.owner
    if args.event:
        with open(args.event) as f:
            issue = json.load(f)["issue"]
        body = issue.get("body") or ""
        owner = issue["user"]["login"]
    else:
        with open(args.body) as f:
            body = f.read()
    files = {}
    for key, path in (("binary", args.app), ("screenshot", args.screenshot)):
        if path:
            with open(path, "rb") as f:
                files[key] = f.read()
    official = None
    if not args.offline:
        try:
            official = official_ids(fw, token)
        except Exception as e:
            print("official app list: %s" % e, file=sys.stderr)

    report = check(body, fw, official, files, (owner, community_apps()) if owner else None)
    if issue and not report.errors:
        report.review = review_mark(body)
    text = render(report, fw)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(text)
    if issue:
        app = report.app
        title = "[App] %s %s" % (app["name"], app["version"]) if app else None
        GitHub(os.environ["GITHUB_REPOSITORY"], token).publish(issue, text, not report.errors, title)


if __name__ == "__main__":
    main()
