# UV Studio Community Worker

Carries the `.app` of a submission from UV Studio to the GitHub bot: a file of up to 260 KiB fits neither a link nor an issue. It knows nothing of GitHub, and nobody signs in to it. The author of a submission is the GitHub account that opens the issue.

1. UV Studio posts the raw `.app` to `/apps` and gets its SHA-256.
2. It opens the GitHub issue already written, with a line `uvstudio-upload:1:<SHA-256>`. The author clicks **Create**.
3. The bot reads the file back with `GET /apps/<SHA-256>` and its token, and checks it against that SHA-256: the file cannot change after the review.
4. Once the app is published, the bot erases the file with `DELETE /apps/<SHA-256>`.

New files share one SQLite-backed Durable Object. A write that takes its database over 1,000,000,000 bytes is rolled back and returns `storage_full` (HTTP 507). Previous uploads can still be read and deleted from their original objects until their retention expires. A file expires 2 days after the upload if the bot never read it, and 30 days after the last read otherwise. The Worker accepts only files with the header and the size of an app, at a rate of 6 per minute per IP address and Cloudflare location.

## Setup

1. In this directory, `npx wrangler deploy`, then `npx wrangler secret put BOT_TOKEN` with a random value of at least 32 characters. Without it, the Worker hands nothing out.
2. On `fusion-community`, set the Actions variable `COMMUNITY_WORKER_URL` to the origin of the Worker, and the Actions secret `COMMUNITY_WORKER_TOKEN` to the value of `BOT_TOKEN`.
3. In UV Studio, `UPLOAD_URL` in `js/app-submit.js` is that origin followed by `/apps`.

Run the tests with `node --test test.mjs` using Node.js 22.13 or later.
