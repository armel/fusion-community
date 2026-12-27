# UV Studio Community Worker

The Worker signs authors in with GitHub, receives the raw .app from UV Studio over HTTPS and opens the Community issue. A private SQLite-backed Durable Object keeps each pending file. The GitHub Actions bot reads the exact file and verified author for that issue, records its check, and publishes only when a maintainer adds **approved**. Once GitHub confirms the catalog commit, the bot removes the pending copy. Unpublished uploads expire after 30 days.

## Production setup

1. Deploy this directory as a separate Workers application on the existing Cloudflare account. The SQLite migration and the per-author rate limit are in `wrangler.jsonc`. Use `npx wrangler deploy`.
2. Register a private GitHub App with webhooks disabled. Grant **Issues: read and write** and install it on **only** `armel/fusion-community`. Separately register a GitHub OAuth App for author sign-in, with a callback URL equal to the deployed Worker origin followed by `/oauth/callback`. The OAuth flow requests no scopes and only verifies public GitHub identity. The private App opens issues and the catalog Actions token commits published files.
3. Configure `PUBLIC_ORIGIN`, `GITHUB_APP_ID` and `GITHUB_INSTALLATION_ID` for the private App, and the OAuth App's `GITHUB_CLIENT_ID`. Add the OAuth App's `GITHUB_CLIENT_SECRET` and the private App's `GITHUB_PRIVATE_KEY` as Worker secrets. Add two distinct random secrets of at least 32 characters named `SESSION_SECRET` and `BOT_TOKEN`. The public Worker returns HTTP 503 from `/health` until configured.
4. On `fusion-community`, set the Actions variables `COMMUNITY_WORKER_URL` and `COMMUNITY_APP_LOGIN` to the Worker origin and the App bot login. Add the Actions secret `COMMUNITY_WORKER_TOKEN` with the same value as the Worker `BOT_TOKEN`. The token can only retrieve and purge the submitted file bound to an issue.
5. After the Worker and GitHub bot are ready, set the `uvstudio-community-intake` meta tag in UV Studio to the Worker origin. Then publish the site.

The cap for header version 2 is 65 flash pages, or 260 KiB. The existing inline issue path remains available on a site with no configured Worker. Set the GitHub repository's Watch setting to Issues to receive new submission notifications.
