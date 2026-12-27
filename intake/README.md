# Optional ZIP intake for UV Studio

The intake accepts the ZIP made by UV Studio and checks the author's GitHub account. It uploads the file to a transit release and redirects the author to the prefilled Community issue. The author clicks **Create**. The maintainer publishes with **approved** as usual.

## Set up the pilot

1. Prepare a dedicated public GitHub repository and a published, mutable release for incoming files. The ZIP is public once uploaded. Keep assets while their issues are open, then remove them as needed. The catalog keeps its own copy of an approved app.
2. Register a GitHub OAuth app with a callback URL of `https://YOUR-INTAKE-HOST/oauth/callback`. For a test with a local server, use `http://127.0.0.1:8787/oauth/callback` and serve UV Studio over HTTP on loopback.
3. Give the service a fine-grained GitHub token with **Contents: write** access to the transit repository only. The OAuth credentials and this token stay on the server.
4. Run `node intake/server.mjs` on Node.js 22 or later. Expose it through HTTPS for a hosted UV Studio instance. Set the following environment variables on the server.

| Variable | Value |
|---|---|
| `INTAKE_PUBLIC_URL` | Service origin, for example `https://YOUR-INTAKE-HOST` |
| `INTAKE_STUDIO_ORIGIN` | `https://armel.github.io` in production, or an exact loopback origin for development |
| `INTAKE_RELEASE_REPO` | Transit repo, in `OWNER/REPO` form |
| `INTAKE_RELEASE_TAG` | Transit release tag |
| `INTAKE_GITHUB_CLIENT_ID` | GitHub OAuth app client ID |
| `INTAKE_GITHUB_CLIENT_SECRET` | GitHub OAuth app client secret |
| `INTAKE_GITHUB_RELEASE_TOKEN` | Repo-scoped upload token |
| `INTAKE_ALLOWED_LOGINS` | Optional comma-separated GitHub logins for the pilot |
| `PORT`, `HOST` | Optional listener settings, default `8787` and `127.0.0.1` |

5. In `fusion-community`, set the GitHub Actions repository variables `INTAKE_RELEASE_REPO` and `INTAKE_RELEASE_TAG` to the same values.
6. In UV Studio's `index.html`, set the `uvstudio-community-intake` meta tag content to the service URL ending in `/submit`. A blank value keeps the manual ZIP workflow. The download and the direct GitHub link remain available on hosted installations with intake enabled.

The service keeps only pending sign-ins in memory for five minutes. Run a single instance for the pilot. Restarting it invalidates in-progress uploads. The user's OAuth token is used to fetch their account and is discarded. The validator only accepts ZIP links from the configured release, with the uploader's login matching the issue author.

Run the local tests with `node --test intake/server.test.mjs`. They use a loopback server and mock GitHub. To check a staged ZIP with the Python CLI, set the two release variables and pass `--owner` with the uploader's GitHub login.
