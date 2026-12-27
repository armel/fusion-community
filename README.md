# Fusion community apps

Overlay apps for the F4HWN firmware (UV-K1 / UV-K5 V3, UV-K10 Pro), shared by their authors and listed in the **Community** tab of the [UV Studio](https://armel.github.io/uvstudio/) Apps view.

> [!WARNING]
> Community apps are not reviewed by F4HWN. An overlay app runs native code with full access to the radio, transmitter included. Install only apps whose author you trust, and transmit only where your licence allows it.

## Submit an app

The easiest way is UV Studio: **Apps > Community > Propose an app**. It checks your `.app`, captures its screen from the radio and opens a prefilled issue on GitHub. If the binary does not fit in the link, UV Studio downloads a ZIP for you. Attach it under **App binary** and click **Create**.

On installations with the [optional ZIP intake](intake/README.md), sign in when prompted. UV Studio uploads the ZIP and fills in **App binary** with its link.

By hand:

1. Build your `.app` against the current `app_api.h` of the [firmware](https://github.com/armel/uv-k1-k5v3-firmware-custom) and test it on your radio.
2. While it runs, open the UV Studio Live Viewer and press **Space** to save a screenshot (PNG).
3. Put the `.app` in a `.zip`: GitHub does not accept `.app` attachments.
4. [Open a submission](https://github.com/armel/fusion-community/issues/new?template=submit-app.yml) and fill in the form: name, author, category, a one-sentence description, the screenshot and the zip.

A bot checks the submission within a minute or two and replies with a report. Edit the issue to fix what it reports: the check runs again after each edit. Once the check passes, a maintainer reviews the app; once published, it is listed in [`apps.json`](apps.json), which UV Studio reads, and the issue is closed.

To update your app, submit the new version the same way: it replaces the published one when it comes from the same GitHub account with a higher version number. The check report says so ("Updates the published …"), or what keeps it out.

## Two kinds of apps

- **Header version 1**, built for the fixed app slots of the firmwares up to v7.0.0: 4096 bytes of code and 3840 bytes of assets at most, API level 4 at most. It installs on every firmware: UV Studio converts it when the radio's firmware has the app pool.
- **Header version 2**, built with the current app SDK for the app pool: paged code, more assets, a record log, API level 5 at most. It installs only on a firmware with the app pool. An app can take **up to 260 KiB** in flash: one header page and up to 64 pages for code, assets past the header page and its record log.

UV Studio lists each radio the apps it can run, with nothing to choose: on a firmware without the app pool, the header version 2 apps are left out. When a header version 2 version replaces a header version 1 one, that one stays in the catalog for those firmwares, which go on installing and updating it.

## What the check looks at

- **The form**: the required fields filled in, within their lengths, and the three boxes ticked.
- **The binary**: the ZIP holds one `.app` that passes the loader checks for header version, ABI, API level, capabilities, link address, flags, sizes, CRCs, the leaf directory of a paged app and the app pool page limit. A silent service (flag 0x4000) is for official apps only. The report warns of an app that claims a resident app's shortcut or needs an API level some radios do not have yet.
- **The name**: the one in the app header, not the name of an official app (released or announced), and not the name of someone else's community app.
- **An update**: a version newer than the published one, in the order UV Studio uses to offer updates: numbers, then an optional suffix of letters and digits (`rc1`, `beta2`), a release after its pre-releases (`1.0-rc1` < `1.0` = `1.0.0` < `1.0.1`). A version it cannot compare is refused.
- **The screenshot**: a Live Viewer screen it can read back as 128 × 64 pixels. The report shows it as text, the way the catalog will draw it.

## Rules

- One app per submission.
- The description is in English and is shown as written: official apps are translated, community apps are not.
- You keep the rights to your app; submitting it allows its redistribution through UV Studio. Sharing the source code is encouraged: the card of an app with a source link shows it.
- A maintainer can refuse or remove an app at any time, for example if it misbehaves on the air.

## Maintainers

- **Publish** an app: add the `approved` label to its submission once the check passes. The *Publish or remove app* workflow checks it again, stores the `.app` under `apps/<id>/<version>/`, adds or updates its entry in `apps.json`, commits, then comments and closes the issue. An update keeps the files of earlier versions, which UV Studio may still link to for a few minutes (GitHub caches `apps.json`), and takes the `published` label off the issue of the version it replaces, with a link to the new one. A refusal (check failing, someone else's app id, version not newer) is explained in a comment and the label is taken off.
- **Refuse** a submission: close the issue with a comment.
- **Remove** a published app: add the `removed` label to the issue of its publication (or to any other submission of it by its author), even closed. The same workflow deletes its entry from `apps.json` and its folder under `apps/` (every version), commits, then comments, takes the `published` label off and closes the issue if it is open; with nothing to remove, it says so and takes the label off. UV Studio stops listing the app within about 5 minutes (GitHub caches `apps.json`); radios that installed it keep it. Its id is free again: a new submission under that name is published only if you approve it.
- `tools/firmware.json` holds what the firmwares accept for each header version (ABI, API level, capabilities, sizes and app pool pages), the API level of each radio, the shortcut names and the ids of the official apps, released or announced. Update it when the firmware's app API changes or an official app is added, together with the same limits in UV Studio's `js/app-submit.js` and `APP_DETAILS` in `js/app-catalog.js`.
- An entry of `apps.json` gives its header version (`hdr`, 1 when missing) and, after a header version 2 update of a header version 1 app, that app under `legacy`, whose file stays under `apps/<id>/`.
- Keep blank issues enabled (`.github/ISSUE_TEMPLATE/config.yml`): UV Studio opens a blank issue prefilled with the submission.
- Check a submission locally:

  ```sh
  pip install -r tools/requirements.txt
  python tools/check_submission.py --body issue.md --app App.zip --screenshot shot.png
  ```

- Run the tests with `python -m unittest discover -s tests`.
