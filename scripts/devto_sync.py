#!/usr/bin/env python3
"""Copy CD Security Lab's Dev.to posts onto cdsecuritylab.com/blog/.

Runs daily from .github/workflows/devto-sync.yml. Standard library only.

For every published Dev.to article by DEVTO_USER it writes blog/<slug>.html
in the same design as the rest of the site, then rebuilds blog/index.html and
the blog part of sitemap.xml. State lives in scripts/devto-posts.json so an
article body is only downloaded again when Dev.to says it was edited.

Slugs: if the Dev.to canonical_url already points at
https://cdsecuritylab.com/blog/<slug>, that slug is used. Otherwise the Dev.to
slug without its random ending ("my-post-4k8l" -> "my-post").
Pages are never deleted automatically.
"""
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = "https://cdsecuritylab.com"
DEVTO_USER = os.environ.get("DEVTO_USER", "cdsecuritylab")
API = "https://dev.to/api"
STATE_FILE = os.path.join(ROOT, "scripts", "devto-posts.json")
BLOG_DIR = os.path.join(ROOT, "blog")
TEMPLATE_PAGE = os.path.join(BLOG_DIR, "m365-security-assessment-guide.html")
SITEMAP = os.path.join(ROOT, "sitemap.xml")
LLMS = os.path.join(ROOT, "llms.txt")
ORG_ID = SITE + "/#organization"
PERSON_ID = SITE + "/#cuong-do"
RESERVED = {"index", "m365-security-assessment-guide"}
# Hand-written guides that stay on the blog index above the Dev.to posts.
GUIDES = [{
    "slug": "m365-security-assessment-guide",
    "title": "How to run a Microsoft 365 security assessment for a client",
    "description": "A step-by-step guide for MSPs: read-only access, ScubaGear and Maester scans, "
                   "what to fix first, and a 30-day plan your client will actually follow.",
    "date": "2026-12-16",
}]
LAB_MINUTES = 4  # posts this long or longer are listed as lab write-ups

FIXTURE_DIR = os.environ.get("DEVTO_FIXTURE_DIR")  # for local tests without network


# ---------------------------------------------------------------- Dev.to API
def api_get(path):
    if FIXTURE_DIR:
        name = path.strip("/").replace("/", "_").split("?")[0]
        if "page=" in path:
            name += "_p" + re.search(r"[?&]page=(\d+)", path).group(1)
        fn = os.path.join(FIXTURE_DIR, name + ".json")
        if not os.path.exists(fn):
            return []
        with open(fn) as f:
            return json.load(f)
    req = urllib.request.Request(API + path, headers={
        "User-Agent": "cdsecuritylab-blog-sync (+https://cdsecuritylab.com)",
        "Accept": "application/vnd.forem.api-v1+json",
    })
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:
                time.sleep(5 * (attempt + 1))
                continue
            raise
        except urllib.error.URLError:
            time.sleep(5 * (attempt + 1))
    raise RuntimeError("Dev.to API kept failing for " + path)


def list_articles():
    out, page = [], 1
    while True:
        batch = api_get(f"/articles?username={DEVTO_USER}&per_page=100&page={page}")
        if not batch:
            break
        out.extend(batch)
        if len(batch) < 100:
            break
        page += 1
        time.sleep(1)
    return out


# ------------------------------------------------------------ HTML cleaning
ALLOWED = {
    "p", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "a", "b", "strong", "i", "em",
    "code", "pre", "blockquote", "img", "br", "hr", "table", "thead", "tbody", "tr",
    "th", "td", "figure", "figcaption", "sup", "sub", "del", "kbd", "details", "summary",
    "span", "div", "iframe",
}
DROP_WITH_CONTENT = {"script", "style", "svg", "button", "form", "input", "textarea",
                     "select", "noscript", "object", "embed", "template", "head", "title"}
VOID = {"img", "br", "hr"}
YOUTUBE = re.compile(r"^https://(www\.)?(youtube\.com|youtube-nocookie\.com)/embed/[\w-]+")


class Cleaner(HTMLParser):
    """Keeps a small allowlist of tags and attributes from Dev.to's body_html."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.out = []
        self.skip = 0  # depth inside a dropped element
        self.stack = []

    def _drop_div(self, attrs):
        cls = dict(attrs).get("class", "") or ""
        return any(c in cls for c in ("highlight__panel", "js-actions-panel"))

    def handle_starttag(self, tag, attrs):
        if self.skip:
            if tag not in VOID:
                self.skip += 1
            return
        if tag in DROP_WITH_CONTENT or (tag == "div" and self._drop_div(attrs)):
            if tag not in VOID:
                self.skip = 1
            return
        if tag == "h1":
            tag = "h2"
        if tag not in ALLOWED:
            return
        a = dict(attrs)
        keep = []
        if tag == "a":
            href = (a.get("href") or "").strip()
            if a.get("name") and not href.startswith("http"):
                return  # Dev.to heading anchors
            if href.startswith(("https://", "http://", "/", "#", "mailto:")):
                keep.append(("href", href))
                if href.startswith("http") and not href.startswith(SITE):
                    keep += [("target", "_blank"), ("rel", "noopener")]
        elif tag == "img":
            src = (a.get("src") or "").strip()
            if not src.startswith("https://"):
                return
            keep += [("src", src), ("alt", a.get("alt") or ""), ("loading", "lazy")]
        elif tag == "iframe":
            src = (a.get("src") or "").strip()
            if not YOUTUBE.match(src):
                self.skip = 1
                return
            keep += [("src", src), ("title", "Video"), ("loading", "lazy"),
                     ("allowfullscreen", None),
                     ("style", "width:100%;aspect-ratio:16/9;border:0;border-radius:8px")]
        elif tag in ("td", "th"):
            for k in ("colspan", "rowspan"):
                if a.get(k, "").isdigit():
                    keep.append((k, a[k]))
        attr_s = "".join(f' {k}' if v is None else f' {k}="{html.escape(v, quote=True)}"' for k, v in keep)
        self.out.append(f"<{tag}{attr_s}>")
        if tag not in VOID:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if not self.skip and tag not in VOID and self.stack and self.stack[-1] == tag:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.skip:
            if tag not in VOID:
                self.skip -= 1
            return
        if tag == "h1":
            tag = "h2"
        if tag in VOID or tag not in ALLOWED:
            return
        if tag in self.stack:
            while self.stack:
                t = self.stack.pop()
                self.out.append(f"</{t}>")
                if t == tag:
                    break

    def handle_data(self, data):
        if not self.skip:
            self.out.append(html.escape(html.unescape(data), quote=False))

    def handle_entityref(self, name):
        if not self.skip:
            self.out.append(f"&{name};")

    def handle_charref(self, name):
        if not self.skip:
            self.out.append(f"&#{name};")

    def result(self):
        while self.stack:
            self.out.append(f"</{self.stack.pop()}>")
        s = "".join(self.out)
        s = re.sub(r"<(span|div)>", "", s)
        s = re.sub(r"</(span|div)>", "", s)
        s = re.sub(r"<p>\s*</p>", "", s)
        return s.strip()


def clean_html(body):
    c = Cleaner()
    c.feed(body or "")
    c.close()
    return c.result()


# ---------------------------------------------------------------- templates
def load_template():
    with open(TEMPLATE_PAGE, encoding="utf-8") as f:
        s = f.read()
    head_end = s.index("</head>")
    styles = "".join(re.findall(r"<style>.*?</style>", s[:head_end], flags=re.S))
    body_start = s.index("<body>")
    bg = '<div class="bgfx" aria-hidden="true"></div>'
    header = s[body_start:s.index(bg) + len(bg)]
    tail = s[s.index("</main>"):]
    extra = ("<style>.prose img{max-width:100%;height:auto;border-radius:8px;margin:8px 0}"
             ".prose blockquote{margin:18px 0;padding:4px 18px;border-left:3px solid var(--acc)}"
             ".prose table{border-collapse:collapse;width:100%;font-size:15px;display:block;overflow-x:auto}"
             ".prose th,.prose td{border:1px solid var(--line);padding:6px 10px;text-align:left;color:var(--muted)}"
             ".postlist{list-style:none;padding:0;margin:0;display:grid;gap:10px}"
             ".postlist a{display:flex;justify-content:space-between;gap:16px;padding:12px 16px;background:var(--panel);"
             "border:1px solid var(--line);border-radius:var(--r);color:var(--text)}"
             ".postlist a:hover{border-color:var(--acc)}.postlist span{color:var(--muted);font-size:13px;white-space:nowrap;font-family:var(--hfont)}"
             ".tags{margin-top:6px}.tags span{display:inline-block;font-size:12px;color:var(--muted);margin-right:10px;font-family:var(--hfont)}</style>")
    return styles + extra, header, tail


def head(title, desc, path, jsonld, styles, og_type="website", image=None):
    url = SITE + path
    e = lambda x: html.escape(x, quote=True)
    img = image or SITE + "/og.png"
    ld_json = json.dumps(jsonld, ensure_ascii=False).replace("</", "<\\/")
    size = '<meta property="og:image:width" content="1200"><meta property="og:image:height" content="630">' if not image else ""
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f'<title>{e(title)}</title>\n<meta name="description" content="{e(desc)}">\n'
        f'<link rel="canonical" href="{url}"><link rel="icon" type="image/png" href="/avatar.png"><link rel="apple-touch-icon" href="/avatar.png">\n'
        f'<meta property="og:type" content="{og_type}"><meta property="og:url" content="{url}"><meta property="og:site_name" content="CD Security Lab">'
        f'<meta property="og:title" content="{e(title)}"><meta property="og:description" content="{e(desc)}"><meta property="og:image" content="{e(img)}">{size}'
        '<meta name="twitter:card" content="summary_large_image">\n'
        '<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>\n'
        '<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600&family=JetBrains+Mono:wght@500;700;800&display=swap" rel="stylesheet">\n'
        f'<script type="application/ld+json">{ld_json}</script>\n'
        f'{styles}</head>'
    )


def crumbs(items):
    parts = [f'<a href="{h}">{html.escape(n)}</a>' if h else f'<span>{html.escape(n)}</span>' for n, h in items]
    return '<p class="crumbs">' + " / ".join(parts) + "</p>"


def breadcrumb_ld(items):
    return {"@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": i + 1, "name": n, "item": SITE + h} for i, (n, h) in enumerate(items)]}


def contact(h2="Have a client asking about this?",
            sub="Tell me the number of users and the country. I aim to reply within one business day."):
    return ('<section id="contact" class="contact"><div class="wrap"><div class="cbox rv"><p class="eyebrow" style="justify-content:center">Let\'s talk security</p>'
            f'<h2>{h2}</h2><p class="sub">{sub}</p>'
            '<div class="cta"><a class="btn" href="/book">Book a 30-min call</a><a class="btn ghost" href="mailto:ad@cdsecuritylab.com?subject=Security%20health%20check">Contact: ad@cdsecuritylab.com</a></div></div></div></section>')


def human_date(iso):
    d = datetime.strptime(iso[:10], "%Y-%m-%d")
    return f"{d.day} {d.strftime('%B %Y')}"


def short_date(iso):
    d = datetime.strptime(iso[:10], "%Y-%m-%d")
    return f"{d.day} {d.strftime('%b %Y')}"


# ---------------------------------------------------------------- pages
def slug_for(a, taken):
    canon = (a.get("canonical_url") or "").rstrip("/")
    m = re.match(re.escape(SITE) + r"/blog/([a-z0-9][a-z0-9-]*)$", canon)
    if m and m.group(1) not in RESERVED:
        return m.group(1)
    # Dev.to always ends a slug with a short random code ("-4k8l", "-l69").
    base = a["slug"].rsplit("-", 1)[0] if "-" in a["slug"] else a["slug"]
    base = re.sub(r"[^a-z0-9-]", "", base.lower()).strip("-")
    if len(base) > 80:  # cut long slugs at a word break
        base = base[:81].rsplit("-", 1)[0]
    base = base or str(a["id"])
    slug = base
    if slug in RESERVED or slug in taken:
        slug = f"{base}-{a['id']}"
    return slug


def write_post(post, body_html, styles, header, tail):
    slug, title = post["slug"], post["title"]
    desc = post["description"] or title
    path = f"/blog/{slug}"
    pub = post["date"]
    mod = post.get("modified") or pub
    ld = {"@context": "https://schema.org", "@graph": [
        {"@type": "BlogPosting", "headline": title[:110], "description": desc, "datePublished": pub,
         "dateModified": mod, "url": SITE + path, "mainEntityOfPage": SITE + path,
         "image": post.get("image") or SITE + "/og.png", "keywords": ", ".join(post.get("tags", [])),
         "author": {"@id": PERSON_ID, "@type": "Person", "name": "Cuong Do", "url": SITE + "/"},
         "publisher": {"@id": ORG_ID}},
        breadcrumb_ld([("Home", "/"), ("Blog", "/blog/"), (title, path)])]}
    page_title = f"{title} | CD Security Lab"
    out = head(page_title, desc, path, ld, styles, og_type="article", image=post.get("image"))
    out += header
    tags = "".join(f"<span>#{html.escape(t)}</span>" for t in post.get("tags", []))
    out += ('<div class="wrap hero" style="text-align:left"><div class="htext" style="margin:0;max-width:760px">'
            + crumbs([("Home", "/"), ("Blog", "/blog/"), (title if len(title) < 50 else title[:47] + "…", None)])
            + f"<h1>{html.escape(title)}</h1>"
            + f'<p class="lead" style="margin-left:0">{html.escape(desc)}</p>'
            + f'<p class="crumbs">By Cuong Do (Asher), AZ-500 certified · <time datetime="{pub}">{human_date(pub)}</time>'
            + (f' · {post["minutes"]} min read' if post.get("minutes") else "") + "</p>"
            + (f'<div class="tags">{tags}</div>' if tags else "")
            + "</div></div>")
    out += f'<section style="padding-top:10px"><div class="wrap prose">{body_html}'
    out += ('<hr><p>Need this checked in a client tenant? I run Microsoft 365 and Azure security reviews '
            '<a href="/m365-security-assessment">white-label for MSPs</a>, under your name.</p></div></section>')
    out += contact() + tail
    with open(os.path.join(BLOG_DIR, slug + ".html"), "w", encoding="utf-8") as f:
        f.write(out)


def write_index(posts, styles, header, tail):
    labs = [p for p in posts if (p.get("minutes") or 0) >= LAB_MINUTES]
    tips = [p for p in posts if (p.get("minutes") or 0) < LAB_MINUTES]
    title = "Microsoft 365 Security Guides for MSPs | CD Security Lab"
    desc = ("Practical Microsoft 365 and Azure security guides for MSPs: assessments, Purview and DLP, "
            "Copilot readiness, Conditional Access, Defender and Sentinel, from lab builds.")
    entries = [{"@type": "BlogPosting", "headline": g["title"], "url": f"{SITE}/blog/{g['slug']}",
                "datePublished": g["date"]} for g in GUIDES]
    entries += [{"@type": "BlogPosting", "headline": p["title"][:110], "url": f"{SITE}/blog/{p['slug']}",
                 "datePublished": p["date"]} for p in posts]
    ld = {"@context": "https://schema.org", "@graph": [
        {"@type": "Blog", "name": "CD Security Lab blog", "url": SITE + "/blog/", "publisher": {"@id": ORG_ID},
         "blogPost": entries},
        breadcrumb_ld([("Home", "/"), ("Blog", "/blog/")])]}
    out = head(title, desc, "/blog/", ld, styles) + header
    out += ('<div class="wrap hero"><div class="htext">' + crumbs([("Home", "/"), ("Blog", None)])
            + '<span class="tag">Blog</span><h1>Microsoft 365 security guides <em>for MSPs</em></h1>'
            + '<p class="lead">Practical guides and lab write-ups from my own test tenant. Plain English, no customer data.</p></div></div>')

    def card(p, meta):
        return (f'<a class="card rv" href="/blog/{p["slug"]}"><span class="meta">{meta}</span>'
                f'<h2 style="font-size:19px">{html.escape(p["title"])}</h2><p>{html.escape(p.get("description") or "")}</p></a>')

    out += '<section class="tight"><div class="wrap"><h2>Guides</h2><div class="grid two">'
    out += "".join(card(g, short_date(g["date"])) for g in GUIDES) + "</div></div></section>"
    if labs:
        out += '<section class="tight"><div class="wrap"><h2>Lab write-ups</h2><div class="grid two">'
        out += "".join(card(p, f'{short_date(p["date"])} · {p["minutes"]} min') for p in labs)
        out += "</div></div></section>"
    if tips:
        out += '<section class="tight"><div class="wrap"><h2>Quick tips</h2><ul class="postlist">'
        out += "".join(f'<li><a href="/blog/{p["slug"]}">{html.escape(p["title"])}<span>{short_date(p["date"])}</span></a></li>'
                       for p in tips)
        out += "</ul></div></section>"
    out += contact() + tail
    with open(os.path.join(BLOG_DIR, "index.html"), "w", encoding="utf-8") as f:
        f.write(out)


def write_sitemap(posts):
    with open(SITEMAP, encoding="utf-8") as f:
        s = f.read()
    managed = {f"{SITE}/blog/{p['slug']}" for p in posts}
    lines = [l for l in s.splitlines()
             if not any(f"<loc>{u}</loc>" in l for u in managed) and "</urlset>" not in l]
    latest = max([p.get("modified") or p["date"] for p in posts] + [g["date"] for g in GUIDES])
    lines = [re.sub(r"(<loc>" + re.escape(SITE) + r"/blog/</loc><lastmod>)[^<]*", r"\g<1>" + latest, l) for l in lines]
    for p in posts:
        lines.append(f"  <url><loc>{SITE}/blog/{p['slug']}</loc><lastmod>{p.get('modified') or p['date']}</lastmod></url>")
    lines.append("</urlset>")
    with open(SITEMAP, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def write_llms(posts):
    if not os.path.exists(LLMS):
        return
    with open(LLMS, encoding="utf-8") as f:
        s = f.read()
    start, end = "<!-- devto-posts:start -->", "<!-- devto-posts:end -->"
    labs = [p for p in posts if (p.get("minutes") or 0) >= LAB_MINUTES]
    block = start + "\n## Lab write-ups\n" + "".join(
        f"- [{p['title']}]({SITE}/blog/{p['slug']})\n" for p in labs) + end
    if start in s and end in s:
        s = s[:s.index(start)] + block + s[s.index(end) + len(end):]
    else:
        s = s.rstrip("\n") + "\n\n" + block + "\n"
    with open(LLMS, "w", encoding="utf-8") as f:
        f.write(s)


# ------------------------------------------------- canonical URLs on Dev.to
def api_write(method, path, key, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(API + path, data=data, method=method, headers={
        "User-Agent": "cdsecuritylab-blog-sync (+https://cdsecuritylab.com)",
        "Accept": "application/vnd.forem.api-v1+json",
        "Content-Type": "application/json",
        "api-key": key,
    })
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:
                time.sleep(10 * (attempt + 1))
                continue
            raise RuntimeError(f"Dev.to said {e.code} for {method} {path}") from None
    raise RuntimeError(f"Dev.to kept failing for {method} {path}")


def with_canonical_front_matter(md, url):
    """If the Markdown has front matter that sets canonical_url, Dev.to uses it
    over the API field, so change it there too. Returns None when not needed."""
    if not md.startswith("---"):
        return None
    end = md.find("\n---", 3)
    if end < 0:
        return None
    fm, rest = md[:end], md[end:]
    if not re.search(r"^canonical_url:", fm, flags=re.M):
        return None
    fm = re.sub(r"^canonical_url:.*$", f"canonical_url: {url}", fm, flags=re.M)
    return fm + rest


def set_canonicals():
    """Point each copied post's Dev.to canonical_url at its blog page.

    Needs DEVTO_API_KEY (a GitHub secret). Posts whose canonical already
    points anywhere on cdsecuritylab.com are left alone."""
    key = os.environ.get("DEVTO_API_KEY", "").strip()
    if not key:
        print("No DEVTO_API_KEY; skipping canonical URLs.")
        return 0
    with open(STATE_FILE, encoding="utf-8") as f:
        state = {p["id"]: p for p in json.load(f)}
    mine, page = [], 1
    while True:
        batch = api_write("GET", f"/articles/me/published?per_page=100&page={page}", key)
        if not batch:
            break
        mine.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    done = failed = 0
    for a in mine:
        post = state.get(a["id"])
        if not post or not os.path.exists(os.path.join(BLOG_DIR, post["slug"] + ".html")):
            continue
        current = (a.get("canonical_url") or "").strip()
        if current.startswith(SITE + "/"):
            continue
        target = f"{SITE}/blog/{post['slug']}"
        article = {"canonical_url": target}
        md = with_canonical_front_matter(a.get("body_markdown") or "", target)
        if md is not None:
            article["body_markdown"] = md
        try:
            res = api_write("PUT", f"/articles/{a['id']}", key, {"article": article})
        except RuntimeError as e:
            print(f"could not update {post['slug']}: {e}")
            failed += 1
            continue
        if (res.get("canonical_url") or "").rstrip("/") == target:
            done += 1
            print(f"canonical -> {target} (was {current or 'Dev.to'})")
        else:
            failed += 1
            print(f"Dev.to kept another canonical for {post['slug']}: {res.get('canonical_url')}")
        time.sleep(4)  # stay well under Dev.to's write limit
    print(f"{done} canonical URL(s) changed, {failed} failed.")
    return 1 if failed else 0


# ---------------------------------------------------------------- main
def main():
    if "--set-canonical" in sys.argv:
        return set_canonicals()
    state = {}
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, encoding="utf-8") as f:
            state = {str(p["id"]): p for p in json.load(f)}
    articles = list_articles()
    if not articles:
        print("Dev.to returned no articles; leaving the blog as it is.")
        return 0
    styles, header, tail = load_template()
    taken = {p["slug"] for p in state.values()}
    changed = 0
    for a in sorted(articles, key=lambda x: x.get("published_at") or ""):
        if not a.get("published_at"):
            continue
        key = str(a["id"])
        old = state.get(key)
        edited = a.get("edited_at") or a.get("published_at")
        page_exists = old and os.path.exists(os.path.join(BLOG_DIR, old["slug"] + ".html"))
        if old and page_exists and old.get("edited_at") == edited:
            continue
        slug = old["slug"] if old else slug_for(a, taken)
        taken.add(slug)
        full = api_get(f"/articles/{a['id']}")
        time.sleep(0.5 if not FIXTURE_DIR else 0)
        post = {
            "id": a["id"], "slug": slug, "title": a["title"].strip(),
            "description": (a.get("description") or "").strip(),
            "date": a["published_at"][:10],
            "modified": (a.get("edited_at") or a["published_at"])[:10],
            "edited_at": edited, "minutes": a.get("reading_time_minutes"),
            "tags": a.get("tag_list") or [], "devto_url": a.get("url"),
            "image": a.get("cover_image") or a.get("social_image") or None,
        }
        if post["image"] and "dev.to/social_previews" in post["image"]:
            post["image"] = None  # Dev.to's auto card shows Dev.to branding
        write_post(post, clean_html(full.get("body_html", "")), styles, header, tail)
        state[key] = post
        changed += 1
        print(f"wrote blog/{slug}.html")
    posts = sorted(state.values(), key=lambda p: (p["date"], p["id"]), reverse=True)
    write_index(posts, styles, header, tail)
    write_sitemap(posts)
    write_llms(posts)
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(state.values(), key=lambda p: p["id"]), f, indent=1, ensure_ascii=False)
        f.write("\n")
    print(f"{changed} post(s) written, {len(posts)} Dev.to posts on the blog.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
