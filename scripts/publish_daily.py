#!/usr/bin/env python3
"""
Heron Report — Daily Publishing Script
Runs in GitHub Actions. Publishes 3 new stories to each of:
  - section-politics.html
  - section-business.html
  - section-investigations.html

Rules per page follow the editorial guidelines set for The Heron Report.
No stories are deleted. New sections are prepended (newest-first).
Deduplication prevents republishing the same article URL.
"""

import sys, os, re, json, time
from datetime import datetime, date, timezone
import requests

sys.path.insert(0, os.path.dirname(__file__))
from utils import (
    search_news, get_og_image, verify_image, get_topic_fallback,
    build_day_section, inject_section_before, today_label,
    load_published_ids, save_published_ids, mark_published,
    is_duplicate, append_run_log, FALLBACK_IMGS, HEADERS
)

SITE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TODAY = datetime.now(timezone.utc).strftime('%B %d, %Y').replace(' 0',' ')
TODAY_ISO = date.today().isoformat()

# ─── Story Queries ────────────────────────────────────────────────────────────

POLITICS_QUERIES = [
    # Florida local — always first
    "Gulf County Franklin County Bay County Florida government news 2026",
    "Florida legislature law policy news 2026",
    "Florida governor DeSantis state government 2026",
    # National — centrist, issue-first framing (avoid partisan-outlet language)
    "US Congress bipartisan legislation news 2026",
    "US economy jobs inflation consumer prices analysis 2026",
    "US national security defense policy explainer 2026",
    "US foreign policy diplomacy news analysis 2026",
    "US Supreme Court ruling decision explained 2026",
    "Ukraine Russia war ceasefire diplomacy news 2026",
    "Middle East foreign policy news analysis 2026",
    "border immigration policy news 2026",
    "federal budget spending Congress news 2026",
    "US energy policy oil gas prices news 2026",
    "healthcare Medicare Medicaid policy news 2026",
    "US elections voting news nonpartisan 2026",
    "federal courts judiciary news 2026",
    "White House policy news both parties react 2026",
]

# Max single-topic-figure articles per daily publish run (keeps Politics balanced,
# not dominated by coverage of any one person/administration)
MAX_TRUMP_PER_RUN = 2
# Max total articles shown on Politics page at one time
MAX_POLITICS_ARTICLES = 18

BUSINESS_QUERIES = [
    "artificial intelligence industry news 2026",
    "AI startup funding investment news 2026",
    "AI warfare military technology news 2026",
    "Pentagon defense department AI autonomous weapons 2026",
    "defense contractor technology deal news 2026",
    "AI chip semiconductor industry news 2026",
    "tech industry business earnings news 2026",
    "big tech company AI product launch 2026",
]

INVESTIGATIONS_QUERIES = [
    "Florida government corruption fraud investigation 2026",
    "federal official indicted charged fraud 2026",
    "taxpayer waste government accountability 2026",
    "Florida public official misconduct arrested 2026",
    "DOJ FBI investigation corruption 2026",
    "government contractor fraud abuse 2026",
]

# ─── Category Config ─────────────────────────────────────────────────────────

def categorize_politics(title, url):
    t = title.lower()
    # Florida local — keep first/highest priority
    if any(k in t for k in ['sheriff','fire','ems','rescue','bay county','gulf county','franklin']):
        return 'Local — FL Panhandle', '#0f766e'
    if 'florida' in t:
        return 'Florida', '#0f766e'
    # National — neutral, issue-based categories (not framed around one official/party)
    if any(k in t for k in ['pentagon','defense department','military','nato']):
        return 'Defense & Security', '#374151'
    if any(k in t for k in ['state department','diplomacy','foreign policy','ukraine','russia','israel','iran','middle east']):
        return 'Foreign Policy', '#374151'
    if any(k in t for k in ['doj','department of justice','attorney general','court','judiciary','judge','ruling']):
        return 'Justice & Courts', '#374151'
    if any(k in t for k in ['border','immigration','deportation']):
        return 'Immigration', '#374151'
    if any(k in t for k in ['tariff','trade','federal reserve','economy','inflation','jobs','spending','budget','debt']):
        return 'Economy', '#1e3a8a'
    if any(k in t for k in ['health','fda','cdc','vaccine','medicare','medicaid']):
        return 'Health Policy', '#166534'
    if any(k in t for k in ['energy','oil','gas','fuel','epa','environment']):
        return 'Energy & Environment', '#166534'
    if any(k in t for k in ['agriculture','farm','food supply']):
        return 'Agriculture', '#166534'
    if any(k in t for k in ['congress','senate','house','legislation','bill']):
        return 'Congress', '#374151'
    if any(k in t for k in ['election','vote','ballot','campaign']):
        return 'Elections', '#374151'
    if any(k in t for k in ['white house','administration','executive order','president','trump']):
        return 'White House', '#374151'
    return 'Politics', '#374151'

def categorize_business(title):
    t = title.lower()
    if any(k in t for k in ['warfare','autonomous weapon','military ai','drone swarm','lethal autonomous']):
        return 'AI Warfare', '#7c2d12'
    if any(k in t for k in ['pentagon','defense department','defense contractor','military contract']):
        return 'Defense Tech', '#374151'
    if any(k in t for k in ['chip','semiconductor','nvidia','gpu','hardware']):
        return 'AI Hardware', '#1e3a8a'
    if any(k in t for k in ['funding','raise','valuation','ipo','acquisition','merger','invest']):
        return 'Tech Funding', '#166534'
    if any(k in t for k in ['layoff','earnings','quarterly','stock','shares']):
        return 'Tech Business', '#0f766e'
    if any(k in t for k in ['artificial intelligence',' ai ','ai ','machine learning','chatbot','llm']):
        return 'Artificial Intelligence', '#7c2d12'
    return 'Technology', '#1e3a8a'

def categorize_investigation(title):
    t = title.lower()
    if any(k in t for k in ['florida','orlando','miami','tampa','jacksonville','bay county','gulf county']):
        return 'Florida', '#c2410c'
    if any(k in t for k in ['fbi','doj','federal','cia']):
        return 'Federal', '#1e3a8a'
    if any(k in t for k in ['fraud','embezzle','steal','theft']):
        return 'Fraud / Theft', '#7c2d12'
    if any(k in t for k in ['corruption','misconduct','abuse']):
        return 'Misconduct', '#7c3aed'
    return 'Investigation', '#374151'


# ─── Story Processor ─────────────────────────────────────────────────────────

def process_story(raw, page_type, published_ids):
    url = raw['url']
    if is_duplicate(url, published_ids):
        return None

    title = raw.get('title', '').strip()
    if not title or len(title) < 15:
        return None

    # Get article image
    img = get_og_image(url)
    img_fit = 'cover'
    img_credit = raw.get('source', '')

    if not img:
        # Try harder — search for og:image with longer timeout
        time.sleep(0.5)
        try:
            import urllib.request
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=12) as resp:
                html2 = resp.read().decode('utf-8', errors='ignore')
                import re as re2
                m2 = re2.search(r'<meta[^>]*og:image[^>]*content=["\']([^"\']+)', html2, re2.IGNORECASE)
                if m2 and m2.group(1).startswith('http'):
                    img = get_og_image(m2.group(1))
        except: pass
    if not img:
        # No real image found — skip this story entirely rather than use placeholder
        return None
    img_fit = 'cover'  # always cover

    # Build summary from RSS description
    desc = raw.get('desc', '')
    if desc:
        # Strip HTML tags from description
        desc = re.sub(r'<[^>]+>', '', desc).strip()
        if len(desc) > 300:
            desc = desc[:300].rsplit(' ', 1)[0] + '…'
    else:
        desc = f"Read the full story at {raw.get('source', 'the source')}."

    # Parse date
    pub_date = raw.get('date', '')
    try:
        import email.utils
        t = email.utils.parsedate_to_datetime(pub_date)
        pub_date = t.strftime('%b %-d, %Y')
    except Exception:
        pub_date = TODAY

    return {
        'url': url,
        'headline': title,
        'summary': desc,
        'source_name': raw.get('source', ''),
        'date': pub_date,
        'img': img,
        'img_fit': img_fit,
        'img_credit': img_credit,
        'location': detect_location(title),
    }

def detect_location(title):
    t = title.lower()
    locations = {
        'miami': 'Miami, FL', 'orlando': 'Orlando, FL', 'tampa': 'Tampa, FL',
        'jacksonville': 'Jacksonville, FL', 'tallahassee': 'Tallahassee, FL',
        'pensacola': 'Pensacola, FL', 'fort lauderdale': 'Fort Lauderdale, FL',
        'bay county': 'Bay County, FL', 'gulf county': 'Gulf County, FL',
        'franklin county': 'Franklin County, FL', 'panama city': 'Panama City, FL',
        'clearwater': 'Clearwater, FL', 'sarasota': 'Sarasota, FL',
        'washington': 'Washington, D.C.', 'white house': 'Washington, D.C.',
        'florida': 'Florida',
    }
    for key, val in locations.items():
        if key in t:
            return val
    return 'National'


# ─── Per-page publishers ──────────────────────────────────────────────────────

def prune_to_max_articles(html, max_articles, css_class):
    """Remove oldest day-sections to keep total article count at max_articles.
    Sections are sliced by day-sep START positions (one section = from this
    day-sep to the next), not by a naive non-greedy regex spanning into
    card-grid — that old approach stopped at the FIRST nested </div> inside
    the first card and silently matched almost nothing.

    Guards against the legacy backlog (cards published before day-sep date
    headers existed, so they sit after the newest day-sep with no day-sep of
    their own bounding them): any candidate "section" bigger than a normal
    day's batch is almost certainly that whole backlog swept in by the slice,
    not one day's stories -- skip pruning entirely rather than risk deleting
    most of the page's real content in one `html.replace`."""
    cards = re.findall(rf'<article\b[^>]*class="{css_class}"[^>]*>.*?</article>', html, re.DOTALL)
    if len(cards) <= max_articles:
        return html
    starts = [m.start() for m in re.finditer(r'<div class="day-sep">', html)]
    if not starts:
        return html
    ends = starts[1:] + [len(html)]
    sections = [html[s:e] for s, e in zip(starts, ends)]
    excess = len(cards) - max_articles
    removed = 0
    for section in reversed(sections):
        if removed >= excess:
            break
        section_cards = re.findall(rf'<article\b[^>]*class="{css_class}"', section)
        if not section_cards:
            continue
        if len(section_cards) > 10:
            print(f"  prune: skipping abnormal {len(section_cards)}-card section "
                  f"(likely legacy backlog, not a real day) -- leaving it alone")
            break
        html = html.replace(section, '', 1)
        removed += len(section_cards)
    return html

def find_stories(queries, page_type, published_ids, target=3, max_per_query=4):
    """Search queries until we have `target` new unique stories.
    For politics: caps Trump-named stories at MAX_TRUMP_PER_RUN.
    """
    collected = []
    trump_count = 0

    for query in queries:
        if len(collected) >= target:
            break
        results = search_news(query, limit=max_per_query)
        for raw in results:
            if len(collected) >= target:
                break
            # Cap Trump-specific articles
            if page_type == 'politics':
                title_l = raw.get('title','').lower()
                is_trump = 'trump' in title_l
                if is_trump and trump_count >= MAX_TRUMP_PER_RUN:
                    continue
                story = process_story(raw, page_type, published_ids)
                if story:
                    if is_trump:
                        trump_count += 1
                    collected.append(story)
            else:
                story = process_story(raw, page_type, published_ids)
                if story:
                    collected.append(story)
        time.sleep(1)
    return collected[:target]

def publish_page(filename, queries, page_type, css_class, categorizer, published_ids):
    path = os.path.join(SITE_DIR, filename)
    if not os.path.exists(path):
        print(f"  ERROR: {filename} not found")
        return 0, []

    print(f"\n  → {filename}")
    stories = find_stories(queries, page_type, published_ids)

    if len(stories) < 3:
        print(f"  ⚠ Only found {len(stories)}/3 new stories (shortage)")
        if not stories:
            return 0, []

    # Apply category colors — filter out None (stories with no image)
    stories = [s for s in stories if s is not None]
    for s in stories:
        cat, color = categorizer(s['headline'])
        s['category'] = cat
        s['cat_color'] = color

    with open(path, encoding='utf-8') as f:
        html = f.read()

    section = build_day_section(TODAY, stories, css_class)
    if stories:
        html = inject_section_before(html, section)

    # Prune to MAX_POLITICS_ARTICLES total if this is the politics page
    if page_type == 'politics':
        html = prune_to_max_articles(html, MAX_POLITICS_ARTICLES, css_class)

    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)

    urls = [s['url'] for s in stories]
    for s in stories:
        mark_published(s['url'], published_ids)

    print(f"  ✓ {len(stories)} stories added to {filename}")
    for s in stories:
        print(f"    • {s['headline'][:65]}")

    return len(stories), urls


# ─── Main ────────────────────────────────────────────────────────────────────

def main():
    print(f"\n{'='*60}")
    print(f"Heron Report Daily Publisher — {TODAY}")
    print(f"{'='*60}")

    published_ids = load_published_ids()
    run_entry = {
        'date': TODAY_ISO,
        'time_utc': datetime.now(timezone.utc).isoformat(),
        'pages': {},
        'errors': [],
    }

    # Politics
    n, urls = publish_page(
        'section-politics.html', POLITICS_QUERIES, 'politics',
        'pol-card', lambda t: categorize_politics(t, ''), published_ids
    )
    run_entry['pages']['politics'] = {'count': n, 'urls': urls}

    # Business — auto-publish Florida business stories daily
    n, urls = publish_page(
        'section-business.html', BUSINESS_QUERIES, 'business',
        'pol-card', lambda t: categorize_business(t), published_ids
    )
    run_entry['pages']['business'] = {'count': n, 'urls': urls}

    # Local News (Investigations) — MANUAL ONLY. John Watts or Lisa add stories. No auto-publish.
    run_entry['pages']['investigations'] = {'count': 0, 'urls': []}

    # Save dedup state and log
    save_published_ids(published_ids)
    append_run_log(run_entry)

    total = sum(v.get('count', 0) for v in run_entry['pages'].values())
    print(f"\n{'='*60}")
    print(f"Run complete: {total} stories published across 3 pages")
    print(f"{'='*60}\n")

    if total == 0:
        print("ERROR: No stories published. Check search connectivity.")
        sys.exit(1)


if __name__ == '__main__':
    main()
