# static-deploy-kit

Ship hand-built static pages to a WordPress server without breaking it: SFTP upload with a dated backup, a SHA-256 check on every file, a per-URL Cloudflare cache purge, and the `.htaccess` pattern that serves static HTML at WordPress URLs.

I use this to run landing pages that are faster and easier to test than the WordPress pages they replace, on the same domain, without touching the theme.

## What it does

```
python deploy.py build/ --dry-run     # what would change
python deploy.py build/               # deploy
python deploy.py --rollback backups/20261124-153012
```

For each file in `build/` (its layout mirrors the web root):

1. Hash it locally with SHA-256. Files that already match the server are skipped.
2. If the server has a copy, download it to `backups/<date-time>/` first.
3. Upload it to `<name>.deploying`, then rename it over the live file, so nobody gets a half-written page.
4. Read it back from the server and compare the SHA-256. A mismatch stops the deploy and points you at the backup.
5. Purge exactly the changed URLs from Cloudflare: `/page/` and `/page` for an `index.html`, and every partial, CSS and JS file as its own URL.

Nothing is deleted on the server. Unknown host keys are refused.

## Setup

```sh
pip install -r requirements.txt       # paramiko
cp .env.example .env                  # server, web root, site URL, Cloudflare zone + token
python -m unittest discover tests     # no server needed
```

Use a Cloudflare API token scoped to **Zone → Cache Purge** on the one zone. Without one, the script prints the URLs for you to purge by hand.

## Serving static HTML at a WordPress URL

Put the page at `/campaign-page/index.html` and add a block to the root `.htaccess` **above** `# BEGIN WordPress`:

```apache
# BEGIN static: campaign-page
<IfModule mod_rewrite.c>
RewriteEngine On
RewriteRule ^campaign-page/?$ /campaign-page/index.html [L]
</IfModule>
# END static: campaign-page
```

WordPress sends every URL it doesn't know to `index.php`, so a rule placed below its block never runs. `[L]` stops rewriting, so WordPress never sees the request. To roll back, delete the block. More examples, plus per-folder security headers, are in [`htaccess/`](htaccess/).

## Gotchas (each one cost me a deploy)

**`scp` on Windows needs `-O`.** OpenSSH 9+ (which Windows ships) runs `scp` over the SFTP protocol by default. Some managed hosts accept SFTP but break on that mode, and the copy fails or hangs. `scp -O` forces the legacy SCP protocol. This kit sidesteps it by using SFTP directly through paramiko, but if you copy one file by hand: `scp -O -i ~/.ssh/key page.html user@host:/public_html/page/`.

**Chrooted SFTP paths are not server paths.** On many managed hosts the per-application SFTP user is chrooted to the application folder. For that user the web root is `/public_html`, not `/home/master/applications/<app>/public_html`. Use the absolute path with a chrooted user and you either get "no such file" or create a stray folder tree that nothing serves. A master or account-level user is usually *not* chrooted and needs the absolute path. Set `REMOTE_ROOT` to the path **as your SFTP user sees it**: log in with `sftp` and run `pwd` once.

**Purge partials separately.** Cloudflare caches by URL. Purging `/campaign-page/` does not purge `/partials/header.html`, `/assets/site.css` or anything else the page loads. A page that pulls in a changed header or stylesheet keeps serving the old one until each file's own URL is purged. The script purges every changed file's URL, including partials. If you purge by hand, list them all. Also purge both `/page/` and `/page`, because they're cached separately. If the host has its own page cache (Varnish, a WordPress cache plugin), clear that too.

**Hash, don't eyeball.** A deploy that "looks fine" in the browser may be the cached old page. The read-back SHA-256 tells you the server has exactly the bytes you built; the purge makes sure visitors get them.

## Licence

MIT. See [LICENSE](LICENSE).
