# Disney Cruise Line (India) Sailings Scraper

Collects every cruise card listed on <https://disneycruise.disney.go.com/en-in/>,
cleans the data, saves it to `results.csv`, and prints the answers to the
assignment questions in the terminal.

## Files

| File | Purpose |
|---|---|
| `disney_cruise_scraper.py` | The scraper (Playwright + pandas) |
| `requirements.txt` | Python dependencies |
| `results.csv` | Final cleaned output (generated) |
| `results_raw.json` | Raw cards before cleaning, with debugging fields (generated) |
| `debug_*.png` / `debug_*.html` / `panel_*.png` | Screenshots saved on failure or when a filter panel is opened (generated) |

## How it works

1. **Navigate and agree:** opens the site and accepts the consent banner if one appears.
2. **Search:** clicks **View Dates** (optionally after choosing filters).
3. **Wait:** waits until the sailing cards exist. It also follows a new tab if the site opens one, and clicks the button again if nothing shows after 15 seconds.
4. **Collect:** scrolls to the end of the list (and presses any "load more" button) until the card count stops growing. Each card is found through its **Show N Dates** button, so the code does not depend on the site's CSS class names.
5. **Clean:** see the rules below.
6. **Store:** writes `results.csv` (UTF-8 with BOM, so Excel opens it correctly).

After the main run, the script performs two extra searches that use the site's own filters (**Sailing to** = Pacific, and a holiday option under **More Filters**). If a filter is missing, or it returns every cruise, the script says so and falls back to counting from the CSV data.

## Setup

Python 3.9 or newer.

```bash
pip install -r requirements.txt
playwright install chromium
```

## Run

```bash
python disney_cruise_scraper.py
```

Options:

| Flag | Meaning |
|---|---|
| `--headless` | Run without a browser window |
| `--skip-filter-runs` | Skip the extra Pacific and holiday filter searches (faster; only the CSV and keyword-based answers) |

A visible browser window (no `--headless`) is more reliable, because the site may block headless browsers.

## Output columns (`results.csv`)

| Column | Content |
|---|---|
| Title | Card heading, e.g. `3-Night Bahamian Cruise from Port Canaveral` |
| Departing From | Departure port taken from the title |
| Duration | Number of nights |
| Sailing To | Destination(s) as shown on the card, joined with ` \| ` |
| Offer Badge | Offer label shown on the card, or `No Offer` |
| Holiday Cruise | `Yes` if the card is a holiday-themed sailing (Very Merrytime, Halloween on the High Seas, etc.), otherwise `No` |
| Price (INR) | Price text as displayed, e.g. `₹1,67,726 INR`, or `N/A` if the card shows none |
| Guests | Number of guests the price is for |
| Available Dates | The number in the "Show N Dates" button |

A `Price (USD)` column and a `Booking URL` column are added only if the site shows
USD prices, or gives each sailing its own link. In the India session used here,
neither was available, so they were left out.

## Data cleaning rules

- Whitespace is trimmed in every field.
- Required fields (title, departure port, duration, **sailing-to location**, guests, number of dates) must not be empty. Cards missing one are removed.
- Exact duplicate rows are removed.
- Remaining optional blanks are filled (`No Offer`, `N/A`) so no cell is empty.
- Columns that are empty on every card are dropped.

The script logs how many rows each rule removed.

## Answers to the assignment questions

From the run on 5 December 2026 (150 cards listed on the site, 148 after cleaning):

| # | Question | Answer |
|---|---|---|
| i | Cruises with Pacific as destination | **2** (both "Pacific Coast" cruises, San Diego ↔ Vancouver) |
| ii | Total cruises | **148** (150 cards were listed; 2 Singapore cruises have no destination and were removed) |
| iii | Holiday cruises | **58** |
| iv | Cruises offering more than 2 dates | **56** |
| v | Cruises departing from Miami or London | **0** (no such ports are offered) |

The counts reflect the site on that day. Availability and prices change, so a new run may differ.

## Notes and limitations

- **Google Colab:** the site (behind Akamai bot protection) returns `Access Denied` to Colab's servers, so the scrape could not run there. The script was run on a local machine, and `results.csv` was uploaded to the Colab notebook along with the code. The script itself supports `--headless` for environments where access is allowed.
- **Selectors:** the site's markup may change. All page-specific matching is in `COLLECT_JS`, `parse_card()` and the config block at the top of the script.
- **Holiday detection:** the site's own holiday filter was not usable, so the flag comes from event labels and image descriptions on each card (matched as whole words). `results_raw.json` stores the matched text in `_holiday_match` for checking.
- **"Pages":** the site shows one long scrolling list rather than numbered pages, so the script loads the full list.
- **Responsible use:** the script waits between actions and makes a small number of searches. Check the site's terms of use before scraping at larger scale, and do not try to bypass access blocks.

## Troubleshooting

| Problem | Likely cause / fix |
|---|---|
| `'View Dates' not found` | The page did not load normally. Open `debug_all.png`. `Access Denied` means the site blocked this machine or network; use a normal home connection without `--headless`. |
| Fewer cruises than expected | The scroll loop stopped early or a card format changed. Check `results_raw.json` and the log line `N cards parsed`. |
| Filter step says `filter not found` | The option name differs. See the logged `page text with panel open` line and `panel_*.png`, then change `PACIFIC_RE` or `HOLIDAY_FILTER_RE` at the top of the script. |
| `ModuleNotFoundError: playwright` | Run `pip install -r requirements.txt` and `playwright install chromium`. |
