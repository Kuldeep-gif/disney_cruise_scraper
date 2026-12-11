"""
Disney Cruise Line (India) sailing scraper.

Flow
  1. Open the site and accept the consent banner (if any)
  2. Optionally choose filters, then click "View Dates"
  3. Wait for the result cards
  4. Scroll to the end (and click any "load more") so every card is loaded,
     then read every card
  5. Clean: trim, require non-empty fields (incl. location), de-duplicate
  6. Save ALL cruises to results.csv, then print the answers to the task questions
requirements:- 
Local:   pip install -r requirements.txt && playwright install chromium
         python disney_cruise_scraper.py
Colab:   !pip -q install playwright pandas
         !playwright install --with-deps chromium
         !python disney_cruise_scraper.py --headless
"""
import argparse
import logging
import re
import sys
import time

import pandas as pd
from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

# ----------------------------------------------------------------------------
# CONFIG
# ----------------------------------------------------------------------------
URL = "https://disneycruise.disney.go.com/en-in/"
OUTPUT_CSV = "results.csv"
RAW_JSON = "results_raw.json"               # temporary data before cleaning
MIN_RECORDS = 35                            # minimum number of cards required
MAX_SCROLL_ROUNDS = 300                     # safety cap for the scroll loop
TIMEOUT_MS = 30_000
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

# Used for the task questions
PACIFIC_RE = re.compile(r"pacific", re.I)          # "Sailing to" tiles to select
HOLIDAY_FILTER_RE = re.compile(r"holiday", re.I)   # option inside "More Filters"
# Cards whose text mentions a holiday / seasonal sailing
HOLIDAY_RE = re.compile(
    r"\b(?:merrytime|halloween|holidays?|christmas|new year|thanksgiving|easter|"
    r"valentine|fourth of july|mardi gras|spring break)\b", re.I)
PANEL_ALIASES = {"Sailing to": ["Any Destination"], "Departing from": ["Any Port"],
                 "Leaving": ["Any Date"]}
MIAMI_LONDON_RE = re.compile(r"miami|london", re.I)

CONSENT_TEXTS = ["Agree", "Accept All", "Accept", "I Agree"]
SEARCH_TEXT = "View Dates"
LOAD_MORE_TEXTS = ["Load more", "Show more", "View more"]

COLUMNS = [
    "Title", "Departing From", "Duration", "Sailing To", "Offer Badge",
    "Holiday Cruise", "Price (USD)", "Price (INR)", "Guests", "Available Dates", "Booking URL",
]
REQUIRED = ["Title", "Departing From", "Duration", "Sailing To",
            "Guests", "Available Dates"]
PRICE_COLS = ["Price (USD)", "Price (INR)"]   # a card needs at least ONE of these
OPTIONAL = ["Offer Badge"] + PRICE_COLS       # not shown on every card / in every region

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("disney")

# Each card contains exactly one "Show N Dates" button. For every such button
# we climb to the largest ancestor that still holds only that one button: this
# is the card, whatever its class names are.
COLLECT_JS = """
() => {
  const re = /^Show\\s+\\d+\\s+Dates?$/i;
  const isBtn = b => re.test((b.innerText || '').trim());
  const sel = 'button, a, [role=button]';
  return [...document.querySelectorAll(sel)].filter(isBtn).map(btn => {
    let card = btn;
    while (card.parentElement && card.parentElement.tagName !== 'BODY') {
      const p = card.parentElement;
      if ([...p.querySelectorAll(sel)].filter(isBtn).length > 1) break;
      card = p;
    }
    // Visible leaf elements in DOM order: keeps neighbouring spans (e.g. two
    // destinations) as separate items instead of gluing them together.
    const leaves = [...card.querySelectorAll('*')]
      .filter(e => e.children.length === 0 && e.getClientRects().length > 0)
      .map(e => (e.innerText || '').trim()).filter(Boolean);
    const own = btn.tagName === 'A' ? btn.href : '';
    const attrs = [...card.querySelectorAll('[alt],[aria-label],[title]')]
      .map(e => e.getAttribute('alt') || e.getAttribute('aria-label') || e.getAttribute('title'))
      .filter(Boolean);
    return {leaves: leaves, text: card.innerText || '', attrs: attrs, href: own};
  });
}
"""


# ----------------------------------------------------------------------------
# Navigation helpers
# ----------------------------------------------------------------------------
def click_by_text(page, texts, timeout=5_000):
    """Click the first visible element (button/link/any) matching any text.

    Polls until `timeout`, searches iframes too, and falls back to a forced
    click if an overlay intercepts the normal one.
    """
    end = time.time() + timeout / 1000
    while True:
        for text in texts:
            pat = text if isinstance(text, re.Pattern) else re.compile(re.escape(text), re.I)
            for frame in page.frames:
                for loc in (frame.get_by_role("button", name=pat),
                            frame.get_by_role("link", name=pat),
                            frame.get_by_text(pat)):
                    try:
                        if not loc.count() or not loc.first.is_visible():
                            continue
                        el = loc.first
                        el.scroll_into_view_if_needed(timeout=2_000)
                        try:
                            el.click(timeout=3_000)
                        except Exception:
                            el.click(force=True, timeout=3_000)
                        return True
                    except Exception:
                        continue
        if time.time() >= end:
            return False
        page.wait_for_timeout(500)


def dump_debug(page, name="debug"):
    """Save a screenshot + HTML for offline inspection."""
    try:
        page.screenshot(path=f"{name}.png", full_page=True)
        with open(f"{name}.html", "w", encoding="utf-8") as fh:
            fh.write(page.content())
        log.info("Saved %s.png / %s.html", name, name)
    except Exception as exc:
        log.warning("Could not save debug files: %s", exc)


def wait_for_results(page, new_pages, timeout_s=60):
    """Wait until sailing cards exist, on this tab or on any newly opened tab.

    If nothing appears after 15 s, click 'View Dates' once more (the first
    click may only have closed the port panel). Returns the page with cards.
    """
    start, retried = time.time(), False
    while time.time() - start < timeout_s:
        for candidate in [page] + list(new_pages):
            try:
                if not candidate.is_closed() and candidate.evaluate(COLLECT_JS):
                    candidate.bring_to_front()
                    log.info("Results found at %s", candidate.url)
                    return candidate
            except Exception:
                pass                      # page is mid-navigation; try again
        if not retried and time.time() - start > 15:
            retried = True
            log.info("No cards yet (url=%s) - clicking '%s' again", page.url, SEARCH_TEXT)
            click_by_text(page, [SEARCH_TEXT], timeout=3_000)
        page.wait_for_timeout(1_000)
    raise RuntimeError(f"No result cards after {timeout_s}s. Current URL: {page.url} "
                       f"(open tabs: {1 + len(new_pages)}). See debug.png / debug.html")


# ----------------------------------------------------------------------------
# Loading + extraction
# ----------------------------------------------------------------------------
def load_all_cards(page):
    """Scroll to the end (and press 'load more') until the card count is stable."""
    last, stable = -1, 0
    for round_no in range(1, MAX_SCROLL_ROUNDS + 1):
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.mouse.wheel(0, 3_000)
        page.wait_for_timeout(1_200)
        click_by_text(page, LOAD_MORE_TEXTS, timeout=500)   # no-op if absent

        count = len(page.evaluate(COLLECT_JS))
        log.info("Scroll round %d: %d cards loaded", round_no, count)
        stable = stable + 1 if count == last else 0
        last = count
        if stable >= 4:          # no growth for 4 consecutive rounds = the end
            break
    return last


# Lines that end the "Sailing to" block when reading the card text.
STOP_LINE = re.compile(
    r"^(price from|rate details|show\s+\d+\s+dates?|\d+\s+guests?|usd|inr|convert)", re.I)


def parse_card(leaves, href, page_url, text_block=""):
    """Turn one card's visible text into a record (None if it is not a sailing)."""
    lines = [l.strip() for l in leaves if l.strip() and l.strip() != "|"]
    text = " ".join(lines)

    # Title is the line directly above "What's Included on a Disney Cruise?"
    inc = next((i for i, l in enumerate(lines)
                if re.match(r"what.s included", l, re.I)), None)
    if inc:
        t_idx = inc - 1
    else:
        t_idx = next((i for i, l in enumerate(lines) if re.search(r"\d+-Night", l)), None)
    if t_idx is None:
        return None
    title = lines[t_idx]

    # Badges ("Guaranteed with Restrictions", "Very Merrytime", ...) sit above the title
    # Badges are not always leaf elements, so read them from the card's visible
    # text. Long strings are tooltip/legal text and "Learn More" is a link label.
    block = [l.strip() for l in text_block.splitlines() if l.strip()]
    head = block[:block.index(title)] if title in block else lines[:t_idx]
    badges = []
    for l in head:
        if (STOP_LINE.match(l) or re.search(r"[$₹]", l) or len(l) > 70
                or re.fullmatch(r"learn more", l, re.I) or l in badges):
            continue
        # two badges can be glued together ("Double DipGuaranteed with ...")
        for part in re.sub(r"(?<=[a-z])(?=[A-Z])", "\n", l).split("\n"):
            if part and part not in badges:
                badges.append(part)

    # Locations: every line after the "Sailing to" label until the price block
    sailing = []
    if "Sailing to" in lines:
        for l in lines[lines.index("Sailing to") + 1:]:
            if STOP_LINE.match(l) or re.search(r"[$₹]", l):
                break
            sailing.append(l)

    def grab(pattern, group=0):
        m = re.search(pattern, text, re.I)
        return m.group(group).strip() if m else ""

    haystack = text + " " + " ".join(block)
    holiday_hit = HOLIDAY_RE.search(haystack)
    nights = grab(r"(\d+)-Night", 1)
    return {
        "Title": title,
        "Departing From": (re.search(r"\bfrom\s+(.+?)(?:\s+(?:with|ending)\b.*)?$", title) or [None, ""])[1],
        "Duration": f"{nights} Night{'s' if nights != '1' else ''}" if nights else "",
        "Sailing To": " | ".join(sailing),
        "Offer Badge": "; ".join(badges),
        "Holiday Cruise": "Yes" if holiday_hit else "No",
        "Price (USD)": grab(r"\$\s*[\d,]+(?:\.\d+)?(?:\s*USD)?"),
        "Price (INR)": grab(r"₹\s*[\d,]+(?:\.\d+)?(?:\s*INR)?"),
        "Guests": (grab(r"(\d+)\s*Guests?", 1) + " Guests") if grab(r"(\d+)\s*Guests?") else "",
        "Available Dates": grab(r"Show\s+(\d+)\s+Dates?", 1),
        "Booking URL": href or page_url,
        "_raw": " | ".join(lines),      # kept in the raw JSON only, for debugging
        "_holiday_match": (haystack[max(0, holiday_hit.start() - 40):holiday_hit.end() + 40]
                           if holiday_hit else ""),
    }


# ----------------------------------------------------------------------------
# Cleaning
# ----------------------------------------------------------------------------
def clean(records):
    df = pd.DataFrame(records, columns=COLUMNS)

    # Normalise whitespace in every column
    for col in df.columns:
        df[col] = df[col].astype(str).str.replace(r"\s+", " ", regex=True).str.strip()
    df = df.replace({"": pd.NA, "nan": pd.NA, "None": pd.NA})

    # A column the site never showed (e.g. USD for an Indian session) is dropped
    # rather than left as a column of placeholders.
    for col in OPTIONAL:
        if df[col].isna().all():
            log.info("Column '%s' is empty on every card - dropping it", col)
            df = df.drop(columns=col)
    if "Offer Badge" in df:
        df["Offer Badge"] = df["Offer Badge"].fillna("No Offer")
    # The site gives no per-sailing link; a constant URL column adds nothing
    if df["Booking URL"].nunique() <= 1:
        log.info("Booking URL is identical on every row - dropping the column")
        df = df.drop(columns="Booking URL")

    # Required fields (including the location) must be present
    before = len(df)
    df = df.dropna(subset=REQUIRED)
    log.info("Dropped %d rows with empty required fields", before - len(df))

    # Prices: a card may show USD, INR, both, or neither. The cruise is real in
    # every case, so it stays in the data (and in the question counts); a missing
    # price is filled with N/A so no cell is empty.
    price_cols = [c for c in PRICE_COLS if c in df]
    for _, row in df[df[price_cols].isna().all(axis=1)].iterrows():
        log.warning("No price shown on card (kept, prices set to N/A): %s (%s dates)",
                    row["Title"], row["Available Dates"])
    df[price_cols] = df[price_cols].fillna("N/A")

    # Remove duplicates
    before = len(df)
    df = df.drop_duplicates()
    log.info("Dropped %d duplicate rows", before - len(df))

    return df.fillna("N/A").reset_index(drop=True)


# ----------------------------------------------------------------------------
# Filters + one complete scrape
# ----------------------------------------------------------------------------
def apply_filter(page, panel, option_re, tag):
    """Open a search-bar panel (e.g. 'Sailing to') and click every visible
    option whose text matches `option_re`. Takes a screenshot of the open
    panel so the available options can be checked. Returns True if clicked."""
    # The search-bar fields show their current value ("Any Destination") as well
    # as their label, so try both ways of opening the panel.
    openers = [panel] + PANEL_ALIASES.get(panel, [])
    if not click_by_text(page, openers, timeout=8_000):
        log.warning("[%s] panel '%s' not found", tag, panel)
        return False
    page.wait_for_timeout(1_500)
    try:   # show what the open panel offers, so option names can be checked
        visible = " | ".join(l.strip() for l in page.inner_text("body").splitlines() if l.strip())
        log.info("[%s] page text with panel open: %s", tag, visible[:1200])
    except Exception:
        pass
    dump_name = f"panel_{tag}"
    try:
        page.screenshot(path=f"{dump_name}.png")
    except Exception:
        pass
    matches, clicked = page.get_by_text(option_re), []
    for i in range(min(matches.count(), 10)):
        el = matches.nth(i)
        try:
            if el.is_visible():
                label = el.inner_text().strip()
                el.click(timeout=3_000)
                clicked.append(label)
                page.wait_for_timeout(400)
        except Exception:
            continue
    if clicked:
        log.info("[%s] selected in '%s': %s", tag, panel, clicked)
        return True
    log.warning("[%s] no option matching %s in '%s' (see %s.png)",
                tag, option_re.pattern, panel, dump_name)
    return False


def scrape(pw, headless, filters, tag):
    """Open a fresh browser, apply `filters` [(panel, option_regex)], search,
    load every card and return (records, filters_applied_ok)."""
    launch_args = ["--disable-blink-features=AutomationControlled"]
    try:   # prefer installed Chrome (less likely to be bot-blocked)
        browser = pw.chromium.launch(channel="chrome", headless=headless, args=launch_args)
    except Exception:
        browser = pw.chromium.launch(headless=headless, args=launch_args)
    ctx = browser.new_context(viewport={"width": 1600, "height": 900},
                              locale="en-IN", user_agent=USER_AGENT)
    new_pages = []                       # tabs opened by the site (e.g. results)
    ctx.on("page", lambda p: new_pages.append(p))   # plain function, not list.append
    page = ctx.new_page()
    new_pages.clear()
    page.set_default_timeout(TIMEOUT_MS)
    applied = True

    try:
        # Step 1: navigate + agree
        page.goto(URL, wait_until="domcontentloaded")
        try:
            page.wait_for_load_state("networkidle", timeout=20_000)
        except PWTimeout:
            pass
        if click_by_text(page, CONSENT_TEXTS, timeout=6_000):
            log.info("[%s] consent accepted", tag)
            page.wait_for_timeout(1_500)

        # Step 2: filters + View Dates
        for panel, option_re in filters:
            applied = apply_filter(page, panel, option_re, tag) and applied
        if not click_by_text(page, [SEARCH_TEXT], timeout=20_000):
            raise RuntimeError("'View Dates' not found - see debug.png / debug.html")

        # Step 3: wait for cards (follows a new tab if the site opens one)
        page = wait_for_results(page, new_pages)

        # Step 4: scroll to the end, then read every card
        load_all_cards(page)
        cards = page.evaluate(COLLECT_JS)
        page_url = page.url
    except Exception:
        dump_debug(page, f"debug_{tag}")
        raise
    finally:
        browser.close()

    records = [r for r in (parse_card(c["leaves"], c["href"], page_url,
                                       c["text"] + "\n" + "\n".join(c["attrs"]))
                           for c in cards) if r]
    log.info("[%s] %d cards parsed", tag, len(records))
    return records, applied


# ----------------------------------------------------------------------------
# Answers to the task questions
# ----------------------------------------------------------------------------
def answer_questions(df, pacific_df, holiday_df, cards_found):
    """Print the answers to questions (i)-(v) from the cleaned data."""
    dates = pd.to_numeric(df["Available Dates"], errors="coerce")
    miami_london = df[df["Departing From"].str.contains(MIAMI_LONDON_RE, na=False)]

    # (i) Pacific: prefer the site's own "Sailing to" filter; else keyword match
    if pacific_df is not None and len(pacific_df) < len(df):
        pacific, pacific_src = len(pacific_df), "site 'Sailing to' filter"
    else:
        mask = (df["Title"] + " " + df["Sailing To"]).str.contains(PACIFIC_RE)
        pacific, pacific_src = int(mask.sum()), "keyword 'Pacific' in title/destination (filter not found)"
    # (iii) Holiday: prefer the site's filter; else cards whose text names a holiday
    if holiday_df is not None and len(holiday_df) < len(df):
        holiday, holiday_src = len(holiday_df), "site holiday filter"
    else:
        holiday, holiday_src = int((df["Holiday Cruise"] == "Yes").sum()), "holiday keywords in card text"

    print("\n" + "=" * 70)
    print("ANSWERS")
    print("=" * 70)
    print(f"(i)   Total cruises with Pacific as destination : {pacific}   [{pacific_src}]")
    print(f"(ii)  Total cruises                              : {len(df)}")
    if cards_found != len(df):
        print(f"      ({cards_found} cards were listed on the site; {cards_found - len(df)} "
              "had no destination/other required field and were removed by the cleaning rules)")
    print(f"(iii) Holiday cruises                            : {holiday}   [{holiday_src}]")
    print(f"(iv)  Cruises offering more than 2 dates         : {int((dates > 2).sum())}")
    print(f"(v)   Cruises departing from Miami or London     : {len(miami_london)}")
    print("\nDeparture ports found in the data (for question v):")
    print(df["Departing From"].value_counts().to_string())
    print("=" * 70)


# ----------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--headless", action="store_true",
                    help="no browser window (required in Google Colab)")
    ap.add_argument("--skip-filter-runs", action="store_true",
                    help="skip the extra Pacific / holiday filter searches")
    args = ap.parse_args()

    with sync_playwright() as pw:
        # Main run: every cruise, no filters
        records, _ = scrape(pw, args.headless, [], "all")
        if not records:
            sys.exit("No cards parsed - check debug files and parse_card().")

        # Temporary raw data (Step 5)
        pd.DataFrame(records).to_json(RAW_JSON, orient="records", indent=2, force_ascii=False)
        df = clean(records)
        df.to_csv(OUTPUT_CSV, index=False, encoding="utf-8-sig")    # Step 6
        log.info("Saved %d records to %s", len(df), OUTPUT_CSV)

        # Extra runs that use the site's own filters for questions (i) and (iii)
        pacific_df = holiday_df = None
        if not args.skip_filter_runs:
            for tag, filt in (("pacific", ("Sailing to", PACIFIC_RE)),
                              ("holiday", ("More Filters", HOLIDAY_FILTER_RE))):
                try:
                    recs, ok = scrape(pw, args.headless, [filt], tag)
                    if ok and recs:
                        result = clean(recs)
                        if tag == "pacific":
                            pacific_df = result
                        else:
                            holiday_df = result
                except Exception as exc:       # keep going with the keyword fallback
                    log.warning("[%s] filter run failed (%s) - using fallback", tag, exc)

    answer_questions(df, pacific_df, holiday_df, len(records))


if __name__ == "__main__":
    main()
