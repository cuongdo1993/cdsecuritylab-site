# CD Security Lab

Landing page for cdsecuritylab.com. Static HTML, served by GitHub Pages.

## Blog posts from Dev.to

`scripts/devto_sync.py` copies every published post from dev.to/cdsecuritylab
into `blog/<slug>.html`, and rebuilds `blog/index.html`, the blog part of
`sitemap.xml` and the lab list in `llms.txt`. The workflow
`.github/workflows/devto-sync.yml` runs it every day at 08:00 Vietnam time,
or on demand from the Actions tab (Run workflow).

- A post's page address comes from its Dev.to `canonical_url` when that already
  points to `https://cdsecuritylab.com/blog/<slug>`. Otherwise it is the Dev.to
  slug without the random ending.
- Set the Dev.to `canonical_url` to the blog address, so search engines count
  the blog copy as the original.
- An edited Dev.to post is copied again. Pages are never deleted automatically.
- Hand-written guides live in the `GUIDES` list at the top of the script.
