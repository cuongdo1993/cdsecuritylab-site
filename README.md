# CD Security Lab

Landing page for cdsecuritylab.com. Static HTML, served by GitHub Pages.

## Blog posts from Dev.to

`scripts/devto_sync.py` copies every published post from dev.to/cdsecuritylab
into `blog/<slug>.html`, and rebuilds `blog/index.html`, the topic pages, the blog part of
`sitemap.xml` and the lab list in `llms.txt`. The workflow
`.github/workflows/devto-sync.yml` runs it every day at 08:00 Vietnam time,
or on demand from the Actions tab (Run workflow).

- A post's page address comes from its Dev.to `canonical_url` when that already
  points to `https://cdsecuritylab.com/blog/<slug>`. Otherwise it is the Dev.to
  slug without the random ending.
- When the repository secret `DEVTO_API_KEY` exists (a Dev.to API key from
  Settings > Extensions on Dev.to), the same job sets each copied post's Dev.to
  `canonical_url` to its blog address, so search engines count the blog copy as
  the original. Posts whose canonical already points to cdsecuritylab.com are
  left alone. Without the secret this step does nothing.
- An edited Dev.to post is copied again. Pages are never deleted automatically.
- Hand-written guides live in the `GUIDES` list at the top of the script.
- Posts are grouped into topics (the `TOPICS` list in the script), shown on
  `/blog/` and on one page per topic at `/blog/topics/<topic>`, oldest post
  first so a reader can follow them in order. Each post page links to the
  previous and next post in its topic.
- `scripts/devto-topics.json` says which topic each post belongs to. A new post
  that is not in that file gets a topic from its title and tags (`TOPIC_RULES`);
  to move it, add its id to the file. A value can also be `[topic, "YYYY-MM-DD"]`
  to change where the post sits in its topic's reading order.
