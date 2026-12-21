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
# Topics, in the order a reader would learn them. Each post belongs to one topic.
TOPICS = [
    ("tips", "security-basics", "Security basics for everyone",
     "Two-minute fixes anyone can use: scam emails, QR codes, lost phones, shared PCs."),
    ("identity", "identity-and-data-protection", "Identity & data protection",
     "Conditional Access, MFA, session theft, Copilot oversharing and tenant baselines."),
    ("endpoint", "defender-for-endpoint", "Defender for Endpoint",
     "From licensing and onboarding to hunting, vulnerability management and sensor health."),
    ("cloud", "defender-for-cloud", "Defender for Cloud",
     "One-page overview, readiness checklist and the problems that show up after you switch it on."),
    ("sentinel", "microsoft-sentinel", "Microsoft Sentinel",
     "Data connectors, pricing, analytics rules, playbooks and real case studies."),
    ("networking", "azure-networking", "Azure networking",
     "Network security in Azure, step by step."),
    ("threats", "attacks-explained", "Attacks explained",
     "Real attacks broken down step by step, and the Microsoft settings that stop them."),
    ("exam", "sc-500-exam-practice", "SC-500 exam practice",
     "Weekly practice questions and deep dives for SC-500 (formerly AZ-500)."),
    ("licensing", "licensing-and-cost", "Licensing & cost",
     "Which Microsoft 365 licence each user really needs, and how to stop paying twice."),
    ("ignite", "microsoft-ignite", "Microsoft Ignite",
     "What Ignite announcements mean for your tenant."),
    ("devops", "devops-labs", "DevOps labs",
     "Docker, Kubernetes, Kafka and monitoring, built step by step with real failure stories."),
    ("ai", "ai-and-coding", "AI security & coding",
     "How attackers fool AI models and agents and the Microsoft controls that stop them, plus what AI can and can't do when you build software."),
]
TOPIC = {k: {"key": k, "slug": s, "name": n, "blurb": b} for k, s, n, b in TOPICS}
TOPICS_FILE = os.path.join(ROOT, "scripts", "devto-topics.json")
# post id -> topic key, hand-checked. A value can also be [topic, "YYYY-MM-DD"] to move a post
# within its topic: the date is used only for the reading order.
TOPICS_DIR = os.path.join(BLOG_DIR, "topics")

# Topic rules for new posts that are not in devto-topics.json yet. First match wins.
TOPIC_RULES = [
    ("exam", r"\b(sc|az)-?500\b"),
    ("endpoint", r"defender for endpoint|\bmde\b"),
    ("cloud", r"defender for cloud"),
    ("sentinel", r"\bsentinel\b"),
    ("ignite", r"\bignite\b"),
    ("devops", r"\b(docker|kubernetes|k8s|kafka|podman|prometheus|grafana|helm|terraform|devops)\b"),
    ("networking", r"\b(vnet|nsg|azure firewall|private endpoint|front door|networking)\b"),
    ("licensing", r"licen[cs]|finops"),
]


def classify(a):
    tags = [t.lower() for t in (a.get("tag_list") or a.get("tags") or [])]
    text = (a.get("title", "") + " " + " ".join(tags)).lower()
    minutes = a.get("reading_time_minutes") or a.get("minutes") or 0
    if "beginners" in tags and minutes <= 3:
        return "tips"
    if re.search(r"\b(sc|az)-?500\b|\bignite\b", text):
        return "exam" if re.search(r"\b(sc|az)-?500\b", text) else "ignite"
    # AI security series (Dev.to tags ai + security): always the AI topic, even when the title names a Defender product
    if "ai" in tags and "security" in tags:
        return "ai"
    for key, rx in TOPIC_RULES:
        if re.search(rx, text):
            return key
    if "ai" in tags and ("programming" in tags or "beginners" in tags):
        return "ai"
    if re.search(r"entra|conditional access|purview|\bdlp\b|\bmfa\b|2fa|identity|copilot|sharepoint|onedrive", text):
        return "identity"
    return "threats"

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
             ".series{margin:36px 0 8px;padding:20px;background:var(--panel);border:1px solid var(--line);border-radius:var(--r)}"
             ".series .eyebrow a{color:inherit}.series-links{display:grid;grid-template-columns:1fr 1fr;gap:14px}"
             ".series-links a{display:block;color:var(--text);font-size:15px}.series-links a:hover{color:var(--acc)}"
             ".series-links span{display:block;font-size:12px;color:var(--muted);font-family:var(--hfont);margin-bottom:4px}"
             ".series-links .next{text-align:right}@media(max-width:640px){.series-links{grid-template-columns:1fr}.series-links .next{text-align:left}}"
             ".steps{counter-reset:s;list-style:none;padding:0;margin:0;display:grid;gap:12px}"
             ".steps li{counter-increment:s}.steps a{display:grid;grid-template-columns:44px 1fr;column-gap:12px;padding:14px 16px;"
             "background:var(--panel);border:1px solid var(--line);border-radius:var(--r);color:var(--text)}"
             ".steps a:before{content:counter(s);grid-row:span 3;font-family:var(--hfont);font-weight:800;font-size:22px;color:var(--acc)}"
             ".steps a:hover{border-color:var(--acc)}.steps span{font-size:13px;color:var(--muted);font-family:var(--hfont)}"
             ".steps em{font-style:normal;font-size:14px;color:var(--muted)}"
             ".card .first{font-size:13px;color:var(--muted);margin-top:10px}"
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


BODY_START, BODY_END = "<!--post-body-->", "<!--/post-body-->"
DUPLICATE_MARK = "<!--duplicate-post-->"


def stored_body(slug):
    """The cleaned post body from the page we wrote last time, so unchanged posts need no API call."""
    path = os.path.join(BLOG_DIR, slug + ".html")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        s = f.read()
    if DUPLICATE_MARK in s:
        return ""  # redirect page for a duplicate Dev.to post; nothing to rebuild
    if BODY_START in s and BODY_END in s:
        return s[s.index(BODY_START) + len(BODY_START):s.index(BODY_END)]
    start, end = '<div class="wrap prose">', "<hr><p>Need this checked"  # pages from before topics
    if start in s and end in s:
        return s[s.index(start) + len(start):s.index(end)]
    return None


def write_if_changed(path, text):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            if f.read() == text:
                return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return True


def topic_path(t):
    return f"/blog/topics/{t['slug']}"


def series_nav(post, series):
    t = TOPIC[post["topic"]]
    i = next(n for n, p in enumerate(series) if p["id"] == post["id"])
    prev_p = series[i - 1] if i > 0 else None
    next_p = series[i + 1] if i + 1 < len(series) else None
    out = (f'<nav class="series" aria-label="{html.escape(t["name"])}">'
           f'<p class="eyebrow">Part {i + 1} of {len(series)} · <a href="{topic_path(t)}">{html.escape(t["name"])}</a></p>'
           '<div class="series-links">')
    out += (f'<a href="/blog/{prev_p["slug"]}"><span>← Previous</span>{html.escape(prev_p["title"])}</a>'
            if prev_p else '<span></span>')
    out += (f'<a class="next" href="/blog/{next_p["slug"]}"><span>Next →</span>{html.escape(next_p["title"])}</a>'
            if next_p else f'<a class="next" href="{topic_path(t)}"><span>Done with this topic</span>See all {len(series)} posts</a>')
    return out + "</div></nav>"


def render_post(post, body_html, series, styles, header, tail):
    slug, title = post["slug"], post["title"]
    t = TOPIC[post["topic"]]
    desc = post["description"] or title
    path = f"/blog/{slug}"
    pub = post["date"]
    mod = post.get("modified") or pub
    ld = {"@context": "https://schema.org", "@graph": [
        {"@type": "BlogPosting", "headline": title[:110], "description": desc, "datePublished": pub,
         "dateModified": mod, "url": SITE + path, "mainEntityOfPage": SITE + path, "articleSection": t["name"],
         "image": post.get("image") or SITE + "/og.png", "keywords": ", ".join(post.get("tags", [])),
         "author": {"@id": PERSON_ID, "@type": "Person", "name": "Cuong Do", "url": SITE + "/"},
         "publisher": {"@id": ORG_ID}},
        breadcrumb_ld([("Home", "/"), ("Blog", "/blog/"), (t["name"], topic_path(t)), (title, path)])]}
    page_title = f"{title} | CD Security Lab"
    out = head(page_title, desc, path, ld, styles, og_type="article", image=post.get("image"))
    out += header
    tags = "".join(f"<span>#{html.escape(tag)}</span>" for tag in post.get("tags", []))
    short = title if len(title) < 50 else title[:47] + "…"
    out += ('<div class="wrap hero" style="text-align:left"><div class="htext" style="margin:0;max-width:760px">'
            + crumbs([("Home", "/"), ("Blog", "/blog/"), (t["name"], topic_path(t)), (short, None)])
            + f"<h1>{html.escape(title)}</h1>"
            + f'<p class="lead" style="margin-left:0">{html.escape(desc)}</p>'
            + f'<p class="crumbs">By Cuong Do (Asher), AZ-500 certified · <time datetime="{pub}">{human_date(pub)}</time>'
            + (f' · {post["minutes"]} min read' if post.get("minutes") else "") + "</p>"
            + (f'<div class="tags">{tags}</div>' if tags else "")
            + "</div></div>")
    out += f'<section style="padding-top:10px"><div class="wrap prose">{BODY_START}{body_html}{BODY_END}'
    out += series_nav(post, series)
    out += ('<hr><p>Need this checked in a client tenant? I run Microsoft 365 and Azure security reviews '
            '<a href="/m365-security-assessment">white-label for MSPs</a>, under your name.</p></div></section>')
    out += contact() + tail
    return write_if_changed(os.path.join(BLOG_DIR, slug + ".html"), out)


def group_by_topic(posts):
    groups = {k: [] for k in TOPIC}
    order = lambda p: (p.get("order") or p["date"], p.get("published") or "", p["id"])
    for p in sorted(posts, key=order):  # oldest first = learning order
        groups[p["topic"]].append(p)
    return [(TOPIC[k], groups[k]) for k in TOPIC if groups[k]]


def write_topic(t, series, styles, header, tail):
    path = topic_path(t)
    title = f"{t['name']}: all posts in order | CD Security Lab"
    desc = f"{t['blurb']} {len(series)} posts, in the order to read them."
    ld = {"@context": "https://schema.org", "@graph": [
        {"@type": "CollectionPage", "name": t["name"], "description": t["blurb"], "url": SITE + path,
         "isPartOf": {"@type": "Blog", "url": SITE + "/blog/"},
         "mainEntity": {"@type": "ItemList", "itemListOrder": "https://schema.org/ItemListOrderAscending",
                        "numberOfItems": len(series), "itemListElement": [
                            {"@type": "ListItem", "position": n + 1, "url": f"{SITE}/blog/{p['slug']}",
                             "name": p["title"][:110]} for n, p in enumerate(series)]}},
        breadcrumb_ld([("Home", "/"), ("Blog", "/blog/"), (t["name"], path)])]}
    out = head(title, desc, path, ld, styles) + header
    out += ('<div class="wrap hero"><div class="htext">' + crumbs([("Home", "/"), ("Blog", "/blog/"), (t["name"], None)])
            + f'<span class="tag">Topic · {len(series)} posts</span><h1>{html.escape(t["name"])}</h1>'
            + f'<p class="lead">{html.escape(t["blurb"])} Read them in this order.</p></div></div>')
    out += '<section class="tight"><div class="wrap"><ol class="steps">'
    for p in series:
        mins = f' · {p["minutes"]} min' if p.get("minutes") else ""
        out += (f'<li><a href="/blog/{p["slug"]}"><strong>{html.escape(p["title"])}</strong>'
                f'<span>{short_date(p["date"])}{mins}</span>'
                + (f'<em>{html.escape(p["description"])}</em>' if p.get("description") else "") + "</a></li>")
    out += '</ol><p style="margin-top:28px"><a class="btn ghost sm" href="/blog/">← All topics</a></p></div></section>'
    out += contact() + tail
    return write_if_changed(os.path.join(TOPICS_DIR, t["slug"] + ".html"), out)


LATEST_COUNT = 9  # cards in "Latest articles" on /blog/ (3 x 3)
LATEST_CSS = (
    '.bhero{text-align:left;padding-bottom:36px}.bhero .htext{max-width:none;display:grid;grid-template-columns:minmax(0,1fr) 340px;'
    'gap:40px;align-items:center}.bhero h1{margin-bottom:22px}.bhero .crumbs{margin-bottom:18px}'
    '.bhero .eyebrow{font-family:var(--hfont);font-size:13px;font-weight:700;letter-spacing:.12em;text-transform:uppercase;color:var(--acc2);margin:0 0 14px}'
    '.bhero .acts{display:flex;flex-wrap:wrap;gap:12px;align-items:center}'
    '.bhero .acts .ghost{display:inline-flex;align-items:center;padding:13px 22px;border-radius:var(--r2);border:1px solid var(--line2);color:var(--text);font-weight:600;text-decoration:none}'
    '.bhero .acts .ghost:hover{border-color:var(--acc)}'
    '.who{text-align:center}.who img{width:300px;height:300px;border-radius:50%;object-fit:cover;border:3px solid rgba(234,241,255,.75);'
    'box-shadow:0 0 0 10px rgba(35,114,255,.12),0 20px 60px rgba(0,0,0,.45);display:block;margin:0 auto 18px}'
    '.who b{display:block;font:800 22px/1.2 var(--hfont);color:var(--text)}.who span{display:block;font-size:15px;color:var(--muted);margin-top:6px}'
    '@media(max-width:860px){.bhero .htext{grid-template-columns:1fr;gap:28px}.bhero{text-align:center}.bhero .acts{justify-content:center}'
    '.who img{width:200px;height:200px}}'
    '.sec-head{display:flex;align-items:baseline;justify-content:space-between;gap:16px;flex-wrap:wrap;margin-bottom:22px}'
    '.sec-head h2{margin:0}.sec-head .all{font-family:var(--hfont);font-size:13px;color:var(--muted)}'
    '.posts{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:20px}'
    '.post{display:flex;flex-direction:column;background:var(--panel);border:1px solid var(--line);border-radius:var(--r);'
    'overflow:hidden;color:var(--text);text-decoration:none;transition:border-color .25s,transform .25s}'
    '.post:hover{border-color:var(--acc);transform:translateY(-2px)}'
    '.post .pic{display:block;aspect-ratio:1000/420;background:#0f1b33;border-bottom:1px solid var(--line)}'
    '.post .pic img{width:100%;height:100%;object-fit:cover;display:block}'
    '.post .pic.ph{display:flex;align-items:center;justify-content:center;font-family:var(--hfont);font-weight:800;color:var(--acc2);font-size:30px;'
    'background:linear-gradient(135deg,#102046,#0b1226)}'
    '.post .txt{display:flex;flex-direction:column;gap:8px;padding:16px 18px 18px}'
    '.post .topic{font-family:var(--hfont);font-size:12px;font-weight:700;color:var(--ok);letter-spacing:.04em;text-transform:uppercase}'
    '.post h3{font:700 17px/1.35 var(--font);margin:0;overflow-wrap:anywhere}'
    '.post .pmeta{margin-top:auto;padding-top:4px;font-family:var(--hfont);font-size:12.5px;color:var(--muted)}'
    '.guide{display:grid;grid-template-columns:auto minmax(0,1fr);gap:18px;align-items:center;margin-top:22px;padding:18px 22px;'
    'background:var(--panel);border:1px solid var(--line);border-radius:var(--r);color:var(--text);text-decoration:none;transition:border-color .25s}'
    '.guide:hover{border-color:var(--acc)}.guide .ic{width:52px;height:52px;border-radius:12px;background:var(--acc);'
    'display:flex;align-items:center;justify-content:center;font-family:var(--hfont);font-weight:800;font-size:20px;color:var(--btnt)}'
    '.guide h3{font:700 18px/1.35 var(--font);margin:0 0 4px}.guide p{margin:0;font-size:14px;line-height:1.5;color:var(--muted)}'
    '.topics{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;margin-top:22px}'
    '.topics a{display:flex;align-items:center;gap:14px;padding:14px 16px;background:var(--panel);border:1px solid var(--line);'
    'border-radius:var(--r);color:var(--text);text-decoration:none;min-width:0;transition:border-color .25s,transform .25s}'
    '.topics a:hover{border-color:var(--acc);transform:translateY(-2px)}'
    '.topics .ic{flex:none;width:44px;height:44px;border-radius:11px;display:flex;align-items:center;justify-content:center;'
    'font-family:var(--hfont);font-weight:800;font-size:15px;color:#fff;background:var(--tc,var(--acc))}'
    '.topics b{display:block;font:700 16px/1.3 var(--font)}'
    '.topics span{display:block;font-family:var(--hfont);font-size:12.5px;color:var(--muted);margin-top:3px}'
    '@media(max-width:960px){.topics{grid-template-columns:repeat(2,minmax(0,1fr))}}'
    '@media(max-width:600px){.topics{grid-template-columns:1fr}}'
    '@media(max-width:960px){.posts{grid-template-columns:repeat(2,minmax(0,1fr))}}'
    '@media(max-width:600px){.posts{grid-template-columns:1fr}}')


def post_summary(post, limit=160):
    """One sentence for a post card: the first real paragraph of the post (Dev.to cuts descriptions mid-sentence)."""
    body = stored_body(post["slug"]) or ""
    text = ""
    for para in re.findall(r"<p>(.*?)</p>", body, flags=re.S):
        t = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", para))).strip()
        if t and not t.lower().startswith(("source:", "sources:")):
            text = t
            break
    if not text:
        text = re.sub(r"\s*(\.\.\.|…)$", "", post.get("description") or "").strip()
    m = re.match(r"(.+?[.!?])(\s|$)", text)
    if m and len(m.group(1)) >= 40:
        text = m.group(1)
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return text


def norm_title(t):
    return re.sub(r"\s+", " ", t).strip().lower()


def split_duplicates(posts):
    """Dev.to sometimes gets the same article published more than once. Keep the first copy only.

    Returns (unique posts, {duplicate slug: original post})."""
    first, dups = {}, {}
    for p in sorted(posts, key=lambda p: (p.get("published") or p["date"], p["id"])):
        key = norm_title(p["title"])
        if key in first:
            dups[p["slug"]] = first[key]
        else:
            first[key] = p
    keep = {id(p) for p in first.values()}
    return [p for p in posts if id(p) in keep], dups


def write_redirect(slug, target):
    url = f"{SITE}/blog/{target['slug']}"
    e = html.escape(url, quote=True)
    out = ('<!doctype html><html lang="en">' + DUPLICATE_MARK + '<head><meta charset="utf-8">'
           f'<title>{html.escape(target["title"])} | CD Security Lab</title>'
           f'<link rel="canonical" href="{e}"><meta name="robots" content="noindex">'
           f'<meta http-equiv="refresh" content="0; url={e}"></head>'
           f'<body><p>This post moved to <a href="{e}">{html.escape(target["title"])}</a>.</p></body></html>\n')
    return write_if_changed(os.path.join(BLOG_DIR, slug + ".html"), out)


TOPIC_COLORS = ["#2372FF", "#7c3aed", "#0ea5a4", "#e0582b", "#0891b2", "#c2410c", "#4f46e5", "#be185d", "#15803d", "#b45309", "#1d4ed8"]


TOPIC_ICONS = {  # 24px stroke icons, one per topic key
    "tips": '<path d="M12 3l8 3v6c0 5-3.5 8.5-8 9-4.5-.5-8-4-8-9V6z"/><path d="M9 12l2 2 4-4"/>',
    "identity": '<circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 3.5-7 8-7s8 3 8 7"/><path d="M16 11l1.5 1.5L21 9"/>',
    "endpoint": '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M2 20h20"/><path d="M9 10l2 2 4-4"/>',
    "cloud": '<path d="M7 18a4 4 0 0 1-.5-8 5.5 5.5 0 0 1 10.6-1.5A4.5 4.5 0 0 1 17.5 18z"/>',
    "sentinel": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="4"/><path d="M12 3v4M12 17v4M3 12h4M17 12h4"/>',
    "networking": '<circle cx="12" cy="5" r="2"/><circle cx="5" cy="19" r="2"/><circle cx="19" cy="19" r="2"/><path d="M12 7v5M12 12l-6 5M12 12l6 5"/>',
    "threats": '<path d="M12 3l9.5 17h-19z"/><path d="M12 10v4M12 17.5v.5"/>',
    "exam": '<path d="M3 9l9-4 9 4-9 4z"/><path d="M7 11v4c0 1.5 2.5 3 5 3s5-1.5 5-3v-4"/><path d="M21 9v5"/>',
    "licensing": '<path d="M4 4h16v16l-2-1.5L16 20l-2-1.5L12 20l-2-1.5L8 20l-2-1.5L4 20z"/><path d="M8 9h8M8 13h5"/>',
    "ignite": '<path d="M12 3c1 3 4 5 4 9a4 4 0 0 1-8 0c0-1.5.5-2.5 1-3.5.5 1 1 1.5 2 1.5 0-3 0-5 1-7z"/>',
    "devops": '<path d="M4 5l5 4-5 4"/><path d="M11 13h7"/><rect x="2" y="2" width="20" height="20" rx="3"/>',
    "ai": '<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/><path d="M19 16l.8 2.2L22 19l-2.2.8L19 22l-.8-2.2L16 19l2.2-.8z"/>',
}


def topic_icon(key):
    body = TOPIC_ICONS.get(key) or TOPIC_ICONS["tips"]
    return ('<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" '
            f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{body}</svg>')


def topic_abbr(name):
    """Two letters for a topic tile: 'Defender for Cloud' -> 'DC', 'SC-500 exam practice' -> 'SC'."""
    words = [w for w in re.split(r"[\s/&-]+", name) if w and w.lower() not in ("for", "and", "the", "of", "&")]
    if len(words) >= 2:
        return (words[0][0] + words[1][0]).upper()
    return name[:2].upper()


def post_pic(post, topic_name, eager=False):
    """Cover image of a post, or a placeholder tile with the topic's first letter."""
    if post.get("image"):
        load = 'loading="eager" fetchpriority="high"' if eager else 'loading="lazy"'
        return (f'<span class="pic"><img src="{html.escape(post["image"], quote=True)}" alt="" width="1000" height="420" '
                f'{load} decoding="async"></span>')
    return f'<span class="pic ph" aria-hidden="true">{html.escape(topic_name[:1])}</span>'


def write_index(posts, styles, header, tail):
    topics = group_by_topic(posts)
    title = "Microsoft 365 Security Guides for MSPs | CD Security Lab"
    desc = ("Practical Microsoft 365 and Azure security guides for MSPs, sorted by topic: Defender, Sentinel, "
            "identity, licensing, SC-500 practice and DevOps labs, from lab builds.")
    entries = [{"@type": "BlogPosting", "headline": g["title"], "url": f"{SITE}/blog/{g['slug']}",
                "datePublished": g["date"]} for g in GUIDES]
    entries += [{"@type": "BlogPosting", "headline": p["title"][:110], "url": f"{SITE}/blog/{p['slug']}",
                 "datePublished": p["date"]} for p in posts]
    ld = {"@context": "https://schema.org", "@graph": [
        {"@type": "Blog", "name": "CD Security Lab blog", "url": SITE + "/blog/", "publisher": {"@id": ORG_ID},
         "blogPost": entries},
        breadcrumb_ld([("Home", "/"), ("Blog", "/blog/")])]}
    out = head(title, desc, "/blog/", ld, styles + f"<style>{LATEST_CSS}</style>") + header
    out += ('<div class="wrap hero bhero"><div class="htext"><div>' + crumbs([("Home", "/"), ("Blog", None)])
            + '<p class="eyebrow">Microsoft 365 &amp; Azure security</p>'
            + '<h1>Microsoft 365 security, <em>made simple.</em></h1>'
            + '<p class="acts"><a class="btn" href="#latest">Read articles</a><a class="ghost" href="#topics">By topic</a>'
              '<a class="ghost" href="https://dev.to/cdsecuritylab" rel="me">Follow on Dev.to ↗</a></p></div>'
            + '<div class="who"><img src="cuong-asher.jpg" alt="Cuong (Asher) Do" width="300" height="300">'
              '<b>Cuong (Asher) Do</b><span>M365 / Azure security engineer</span></div>'
            + '</div></div>')
    out += '<section class="tight" id="latest"><div class="wrap"><div class="sec-head"><h2>Latest articles</h2>'
    out += f'<a class="all" href="#topics">All {len(posts)} posts by topic ↓</a></div><div class="posts">'
    for i, p in enumerate(posts[:LATEST_COUNT]):
        topic_name = html.escape(TOPIC[p["topic"]]["name"])
        meta = f'<time datetime="{p["date"]}">{short_date(p["date"])}</time>'
        if p.get("minutes"):
            meta += f' · {p["minutes"]} min read'
        out += (f'<a class="post" href="/blog/{p["slug"]}">{post_pic(p, topic_name, eager=(i < 3))}<span class="txt">'
                f'<span class="topic">{topic_name}</span><h3>{html.escape(p["title"])}</h3>'
                f'<span class="pmeta">{meta}</span></span></a>')
    out += '</div></div></section>'
    out += '<section class="tight"><div class="wrap"><h2>Start here</h2>'
    out += "".join(f'<a class="guide" href="/blog/{g["slug"]}"><span class="ic">01</span><span><h3>{html.escape(g["title"])}</h3>'
                   f'<p>{html.escape(g["description"])}</p></span></a>' for g in GUIDES)
    out += '</div></section>'
    out += '<section class="tight" id="topics"><div class="wrap"><h2>Topics</h2><div class="topics">'
    for i, (t, series) in enumerate(topics):
        out += (f'<a href="{topic_path(t)}" style="--tc:{TOPIC_COLORS[i % len(TOPIC_COLORS)]}">'
                f'<span class="ic">{topic_icon(t["key"])}</span><span><b>{html.escape(t["name"])}</b>'
                f'<span>{len(series)} post{"s" if len(series) != 1 else ""}</span></span></a>')
    out += '</div></div></section>'
    out += tail  # no contact box on the blog index (CD, 21/12)
    return write_if_changed(os.path.join(BLOG_DIR, "index.html"), out)


def write_sitemap(posts, duplicates=()):
    with open(SITEMAP, encoding="utf-8") as f:
        s = f.read()
    managed = {f"{SITE}/blog/{p['slug']}" for p in posts} | {f"{SITE}/blog/{d}" for d in duplicates}
    topic_prefix = f"<loc>{SITE}/blog/topics/"
    lines = [l for l in s.splitlines()
             if not any(f"<loc>{u}</loc>" in l for u in managed) and topic_prefix not in l and "</urlset>" not in l]
    latest = max([p.get("modified") or p["date"] for p in posts] + [g["date"] for g in GUIDES])
    lines = [re.sub(r"(<loc>" + re.escape(SITE) + r"/blog/</loc><lastmod>)[^<]*", r"\g<1>" + latest, l) for l in lines]
    for t, series in group_by_topic(posts):
        mod = max(p.get("modified") or p["date"] for p in series)
        lines.append(f"  <url><loc>{SITE}{topic_path(t)}</loc><lastmod>{mod}</lastmod></url>")
    for p in posts:
        lines.append(f"  <url><loc>{SITE}/blog/{p['slug']}</loc><lastmod>{p.get('modified') or p['date']}</lastmod></url>")
    lines.append("</urlset>")
    write_if_changed(SITEMAP, "\n".join(lines) + "\n")


def write_llms(posts):
    if not os.path.exists(LLMS):
        return
    with open(LLMS, encoding="utf-8") as f:
        s = f.read()
    start, end = "<!-- devto-posts:start -->", "<!-- devto-posts:end -->"
    block = start + "\n"
    for t, series in group_by_topic(posts):
        block += f"\n## {t['name']} ({SITE}{topic_path(t)})\n"
        block += "".join(f"- [{p['title']}]({SITE}/blog/{p['slug']})\n" for p in series)
    block += end
    if start in s and end in s:
        s = s[:s.index(start)] + block + s[s.index(end) + len(end):]
    else:
        s = s.rstrip("\n") + "\n\n" + block + "\n"
    write_if_changed(LLMS, s)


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
    overrides = {}
    if os.path.exists(TOPICS_FILE):
        with open(TOPICS_FILE, encoding="utf-8") as f:
            for k, v in json.load(f).items():
                topic, order = (v[0], v[1]) if isinstance(v, list) else (v, None)
                if topic in TOPIC:
                    overrides[k] = (topic, order)
    articles = list_articles()
    if not articles:
        print("Dev.to returned no articles; leaving the blog as it is.")
        return 0
    styles, header, tail = load_template()
    taken = {p["slug"] for p in state.values()}
    bodies, fetched = {}, 0
    for a in sorted(articles, key=lambda x: x.get("published_at") or ""):
        if not a.get("published_at"):
            continue
        key = str(a["id"])
        old = state.get(key)
        edited = a.get("edited_at") or a.get("published_at")
        body = stored_body(old["slug"]) if old else None
        if old and body is not None and old.get("edited_at") == edited:
            bodies[key] = body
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
            "published": a["published_at"],
            "topic": (old or {}).get("topic") or classify(a),
        }
        if post["image"] and "dev.to/social_previews" in post["image"]:
            post["image"] = None  # Dev.to's auto card shows Dev.to branding
        bodies[key] = clean_html(full.get("body_html", ""))
        state[key] = post
        fetched += 1
    for key, post in state.items():
        topic, order = overrides.get(key, (None, None))
        post["topic"] = topic or post.get("topic") or classify(post)
        post.pop("order", None)
        if order:
            post["order"] = order
    # Posts whose page we can't rebuild (removed from Dev.to and no page on disk) drop out of lists.
    posts = sorted((p for k, p in state.items() if k in bodies or stored_body(p["slug"]) is not None),
                   key=lambda p: (p["date"], p["id"]), reverse=True)
    posts, duplicates = split_duplicates(posts)
    for slug, original in duplicates.items():
        if write_redirect(slug, original):
            print(f"blog/{slug}.html is a duplicate of {original['slug']}; now a redirect")
    written = 0
    for t, series in group_by_topic(posts):
        for post in series:
            body = bodies.get(str(post["id"]))
            if body is None:
                body = stored_body(post["slug"])
            if render_post(post, body, series, styles, header, tail):
                written += 1
                print(f"wrote blog/{post['slug']}.html")
        if write_topic(t, series, styles, header, tail):
            print(f"wrote blog/topics/{t['slug']}.html")
    write_index(posts, styles, header, tail)
    write_sitemap(posts, duplicates)
    write_llms(posts)
    write_if_changed(STATE_FILE, json.dumps(sorted(state.values(), key=lambda p: p["id"]),
                                            indent=1, ensure_ascii=False) + "\n")
    print(f"{fetched} post(s) fetched, {written} page(s) updated, {len(posts)} Dev.to posts on the blog.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
