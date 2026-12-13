# Interactive supplement (static dashboard)

A self-contained static page that shows aggregated results of the manuscript
on GIS workforce skill demands in U.S. job postings, 2014-2025: education
requirements, scripting languages, software categories and products, and data
types, by year, occupation and state.

## Files

- `build_data.py` - reads `data/dewey_data.db` and
  `analysis/education/tables/edu_records.csv` and writes aggregated JSON to
  `app/data/`. Only shares and counts are exported; no posting text, titles,
  employers or URLs. Run from the repo root:

      python -I app/build_data.py            # full build (product scan takes a few minutes)
      python -I app/build_data.py --skip-products

- `index.html` - the page. Vanilla JS, Plotly.js loaded from the CDN; no build
  step and no other external calls.
- `data/*.json` - the aggregates loaded by the page.

## Preview locally

Browsers block `fetch()` of local files opened via `file://`, so serve the
folder over HTTP:

    cd app
    python -m http.server 8000

then open <http://localhost:8000/>.

## Deploy

Copy the `app/` folder (including `data/`) to any static host, or point GitHub

