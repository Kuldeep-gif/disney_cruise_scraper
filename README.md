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
