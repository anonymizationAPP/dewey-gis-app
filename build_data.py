"""
Build the aggregated JSON files used by app/index.html.

Reads data/dewey_data.db (tables job_usa, job_records_usa) and
analysis/education/tables/edu_records.csv, and writes compact aggregates to
app/data/. Only shares and counts are exported: no job descriptions, titles,
company names, URLs or any other record-level text leave this script.

Definitions follow the manuscript and the analysis/ scripts:
  * 12 O*NET occupations (Geodetic Surveyors, 17-1022.01, excluded)
  * postings dated 2014-2025 (year = first 4 chars of CREATED)
  * prevalence = share of postings in the cell that mention the indicator
  * early = 2014-2017, late = 2022-2025
  * Bach+ = minimum required degree is Bachelor's, Master's or Doctoral,
    among all postings (postings with no stated minimum are in the denominator)

Usage:  python -I app/build_data.py [--skip-products]
"""

import ast
import json
import sqlite3
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "data" / "dewey_data.db"
EDU_CSV = ROOT / "analysis" / "education" / "tables" / "edu_records.csv"
SW_CODE_DIR = ROOT / "analysis" / "software" / "code"
OUT_DIR = ROOT / "app" / "data"

YEARS = list(range(2014, 2026))
EARLY = set(range(2014, 2018))
LATE = set(range(2022, 2026))
MIN_N = 100
TOP_FIELDS = 25
TOP_PRODUCTS = 30

# Paper order (Table 1), paper display names
OCCUPATIONS = [
    ("19-3051.00", "Urban & Regional Planners"),
    ("17-3031.00", "Surveying & Mapping Technicians"),
    ("15-1299.02", "GIS Technologists & Technicians"),
    ("19-2042.00", "Geoscientists"),
    ("19-4043.00", "Geological Technicians"),
    ("17-1021.00", "Cartographers & Photogrammetrists"),
    ("25-1064.00", "Geography Teachers"),
    ("19-3099.01", "Transportation Planners"),
    ("19-2099.01", "Remote Sensing Scientists"),
    ("19-2041.02", "Environmental Restoration Planners"),
    ("19-3092.00", "Geographers"),
    ("19-4099.03", "Remote Sensing Technicians"),
]
OCC_CODES = [c for c, _ in OCCUPATIONS]

STATE_NAMES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware",
    "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii",
    "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah",
    "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming", "PR": "Puerto Rico", "GU": "Guam",
}

LANGUAGES = [
    ("prog_python", "Python"), ("prog_sql", "SQL"), ("prog_r", "R"),
    ("prog_vb_vba", "VB/VBA"), ("prog_javascript", "JavaScript"),
    ("prog_c_family", "C/C++/C#"), ("prog_arcade", "Arcade"),
    ("prog_assembly", "Assembly"), ("prog_matlab", "MATLAB"), ("prog_java", "Java"),
    ("prog_fortran", "Fortran"), ("prog_stata", "STATA"), ("prog_php", "PHP"),
    ("prog_swift", "Swift"), ("prog_perl", "Perl"), ("prog_ruby", "Ruby"),
    ("prog_go", "Go"),
]

SOFTWARE = [
    ("sw_esri", "Esri"),
    ("sw_opensource", "Open-Source GIS"),
    ("sw_remote_sensing", "Remote Sensing"),
    ("sw_lidar", "LiDAR / Photogrammetry"),
    ("sw_surveying", "Surveying / GNSS"),
    ("sw_engineering", "Engineering / Design"),
    ("sw_etl", "ETL"),
    ("sw_geology", "Geology / Energy"),
    ("sw_hydrology", "Hydrology / Environmental"),
    ("sw_transport", "Transportation"),
    ("sw_visualization", "Visualization"),
    ("sw_utilities", "Utilities"),
]

DATATYPES = [
    (1, "Satellite & Aerial Imagery"),
    (2, "LiDAR & 3D Scanning"),
    (3, "Ground Survey & Field Collected Data"),
    (4, "Monitoring Sensor Systems"),
    (5, "Engineering & Design Systems"),
    (6, "Government & Authoritative Sources"),
    (7, "Crowdsourced & Web Data"),
]

ACRONYMS = [
    (r"\bGiscience\b", "GIScience"),
    (r"\bGis\b", "GIS"),
    (r"\bStem\b", "STEM"),
    (r"\bIt\b", "IT"),
    (r"\bCad\b", "CAD"),
]

DEGREES = [
    (1, "req_hs", "High School"),
    (2, "req_assoc", "Associate"),
    (3, "req_bach", "Bachelor's"),
    (4, "req_master", "Master's"),
    (5, "req_phd", "Doctoral"),
    (6, "req_nm", "Not Mentioned"),
]


# ── helpers ───────────────────────────────────────────────────────────────────

def pct_list(num, den):
    """Element-wise 100*num/den rounded to 2 dp; None where den == 0."""
    out = []
    for a, b in zip(num, den):
        out.append(None if b == 0 else round(100.0 * float(a) / float(b), 2))
    return out


def period_of(year):
    if year in EARLY:
        return "early"
    if year in LATE:
        return "late"
    return None


def aggregate(df, ind_cols):
    """
    df columns: year (int), occ (str), state (str or NaN), plus 0/1 ind_cols.
    Returns dict with by_year, by_occ, by_state blocks.
    """
    df = df.copy()
    df["early"] = df["year"].isin(EARLY).astype(int)
    df["late"] = df["year"].isin(LATE).astype(int)

    # by year: ALL and per occupation
    by_year = {}

    def year_block(sub):
        g = sub.groupby("year")
        n = g.size().reindex(YEARS, fill_value=0)
        s = g[ind_cols].sum().reindex(YEARS, fill_value=0)
        return {
            "n": [int(x) for x in n.tolist()],
            "ind": {c: pct_list(s[c].tolist(), n.tolist()) for c in ind_cols},
        }

    by_year["ALL"] = year_block(df)
    for code in OCC_CODES:
        by_year[code] = year_block(df[df["occ"] == code])

    # by occupation: pooled / early / late
    by_occ = {}

    def period_block(sub):
        n_all = len(sub)
        e = sub[sub["early"] == 1]
        l = sub[sub["late"] == 1]
        n_e, n_l = len(e), len(l)
        block = {"n": [n_all, n_e, n_l], "ind": {}}
        for c in ind_cols:
            block["ind"][c] = pct_list(
                [sub[c].sum(), e[c].sum(), l[c].sum()], [n_all, n_e, n_l]
            )
        return block

    by_occ["ALL"] = period_block(df)
    for code in OCC_CODES:
        by_occ[code] = period_block(df[df["occ"] == code])

    # by state (pooled / early / late); postings with no state are dropped
    by_state = {}
    sdf = df[df["state"].notna() & (df["state"] != "")]
    for st, sub in sdf.groupby("state"):
        by_state[st] = period_block(sub)

    return {"by_year": by_year, "by_occ": by_occ, "by_state": by_state}


def write_json(name, obj):
    path = OUT_DIR / name
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, separators=(",", ":"), ensure_ascii=False)
    print(f"  wrote {path.relative_to(ROOT)}  ({path.stat().st_size/1024:,.0f} KB)")


# ── load DB (scripting, software, data types) ─────────────────────────────────

def load_db_frame():
    lang_cols = [c for c, _ in LANGUAGES]
    sw_cols = [c for c, _ in SOFTWARE]
    cols = ", ".join(f"j.{c}" for c in lang_cols + sw_cols)
    conn = sqlite3.connect(DB_PATH)
    df = pd.read_sql_query(
        f"""
        SELECT j.JOB_HASH, j.datatype_regex, {cols},
               r.STATE AS state, substr(r.CREATED, 1, 4) AS year,
               r.ONET_OCCUPATION_CODE AS occ
        FROM job_usa j
        JOIN job_records_usa r ON j.JOB_HASH = r.JOB_HASH
        WHERE r.CREATED IS NOT NULL
        """,
        conn,
    )
    conn.close()
    df["year"] = pd.to_numeric(df["year"], errors="coerce")
    df = df[df["year"].between(2014, 2025) & df["occ"].isin(OCC_CODES)].copy()
    df["year"] = df["year"].astype(int)

    def parse_cats(s):
        try:
            v = json.loads(s) if s else []
            return v if isinstance(v, list) else []
        except Exception:
            return []

    cats = df["datatype_regex"].apply(parse_cats)
    for cid, _ in DATATYPES:
        df[f"dt_{cid}"] = cats.apply(lambda c, cid=cid: int(cid in c))
    df["dt_any"] = cats.apply(lambda c: int(len(c) > 0))
    df["prog_any"] = df[lang_cols].max(axis=1)
    df["sw_any"] = df[sw_cols].max(axis=1)
    df = df.drop(columns=["datatype_regex"])
    return df


# ── education ─────────────────────────────────────────────────────────────────

def parse_fields(val):
    if pd.isna(val) or str(val).strip() in ("", "[]"):
        return []
    try:
        v = ast.literal_eval(val)
        return v if isinstance(v, list) else []
    except Exception:
        return []


def load_edu_frame():
    df = pd.read_csv(EDU_CSV)
    df = df.rename(columns={"STATE": "state", "ONET_OCCUPATION_CODE": "occ"})
    df = df[df["year"].between(2014, 2025) & df["occ"].isin(OCC_CODES)].copy()
    df["year"] = df["year"].astype(int)
    for code, col, _ in DEGREES:
        df[col] = (df["min_degree"] == code).astype(int)
    df["bach_plus"] = df["min_degree"].isin([3, 4, 5]).astype(int)
    df["master_plus"] = df["min_degree"].isin([4, 5]).astype(int)
    df["pref_bach_plus"] = df["preferred_degree"].isin([3, 4, 5]).astype(int)
    df["pref_master_plus"] = df["preferred_degree"].isin([4, 5]).astype(int)
    df["field_list"] = df["field_of_study"].apply(parse_fields)
    return df


def top_fields(df, k=TOP_FIELDS):
    """Top-k fields of study (title-cased, 'related field' dropped), as in fields.py.
    pct is relative to all postings in the group."""
    n = len(df)
    ex = df[["field_list"]].explode("field_list")
    ex = ex[ex["field_list"].notna()].copy()
    ex["field"] = ex["field_list"].astype(str).str.strip().str.title()
    ex = ex[~ex["field"].str.contains("related field", case=False, na=False)]
    # restore acronyms that str.title() lower-cases (display only; counts unchanged)
    for pat, rep in ACRONYMS:
        ex["field"] = ex["field"].str.replace(pat, rep, regex=True)
    vc = ex["field"].value_counts().head(k)
    return [[f, int(c), round(100.0 * c / n, 2) if n else None] for f, c in vc.items()]


# ── software products (named tools) ───────────────────────────────────────────

def build_products(denoms):
    """Stream job descriptions through the paper's extractor; keep only counts."""
    sys.path.insert(0, str(SW_CODE_DIR))
    import step1_regex_extractor as sw  # noqa: E402

    label_of = dict(SOFTWARE)
    # counts[name] -> {"cat": col, "all": int, "early": int, "late": int,
    #                  "year": [12], "occ": {code: [all, early, late]}}
    counts = {}

    def bucket(name, col):
        b = counts.get(name)
        if b is None:
            b = {"cat": col, "all": 0, "early": 0, "late": 0,
                 "year": [0] * len(YEARS),
                 "occ": {c: [0, 0, 0] for c in OCC_CODES}}
            counts[name] = b
        return b

    conn = sqlite3.connect(DB_PATH)
    cur = conn.execute(
        """
        SELECT j.JOB_DESCRIPTION, r.ONET_OCCUPATION_CODE, substr(r.CREATED, 1, 4)
        FROM job_usa j JOIN job_records_usa r ON j.JOB_HASH = r.JOB_HASH
        WHERE r.CREATED IS NOT NULL
        """
    )
    t0 = time.time()
    n = 0
    for text, occ, ystr in cur:
        try:
            year = int(ystr)
        except (TypeError, ValueError):
            continue
        if year < 2014 or year > 2025 or occ not in OCC_CODES:
            continue
        n += 1
        _, evidence = sw.extract_detailed(text)
        per = period_of(year)
        yi = year - YEARS[0]
        for col, names in evidence.items():
            for name in names:
                b = bucket(name, col)
                b["all"] += 1
                b["year"][yi] += 1
                o = b["occ"][occ]
                o[0] += 1
                if per == "early":
                    b["early"] += 1
                    o[1] += 1
                elif per == "late":
                    b["late"] += 1
                    o[2] += 1
        if n % 20000 == 0:
            print(f"    products: {n:,} postings scanned ({time.time()-t0:,.0f}s)")
    conn.close()
    print(f"    products: {n:,} postings scanned in {time.time()-t0:,.0f}s")

    N_all, N_e, N_l = denoms["ALL"]["n"]
    N_year = denoms["ALL_year_n"]
    rows = []
    for name, b in sorted(counts.items(), key=lambda kv: -kv[1]["all"])[:TOP_PRODUCTS]:
        rows.append({
            "name": name,
            "category": label_of.get(b["cat"], b["cat"]),
            "n": b["all"],
            "pct": pct_list([b["all"], b["early"], b["late"]], [N_all, N_e, N_l]),
            "by_year": pct_list(b["year"], N_year),
            "by_occ": {
                code: pct_list(b["occ"][code], denoms[code]["n"]) for code in OCC_CODES
            },
        })
    return {"products": rows, "n_products_total": len(counts)}


# ── validation against the manuscript ─────────────────────────────────────────

def validate(agg_s, agg_sw, agg_dt, agg_edu):
    checks = [
        ("Any scripting language, pooled", 8.1, agg_s["by_occ"]["ALL"]["ind"]["prog_any"][0]),
        ("Python, pooled", 5.41, agg_s["by_occ"]["ALL"]["ind"]["prog_python"][0]),
        ("SQL, pooled", 2.88, agg_s["by_occ"]["ALL"]["ind"]["prog_sql"][0]),
        ("R, pooled", 1.31, agg_s["by_occ"]["ALL"]["ind"]["prog_r"][0]),
        ("Any software, pooled", 39.1, agg_sw["by_occ"]["ALL"]["ind"]["sw_any"][0]),
        ("Esri, pooled", 19.8, agg_sw["by_occ"]["ALL"]["ind"]["sw_esri"][0]),
        ("Esri, early", 18.7, agg_sw["by_occ"]["ALL"]["ind"]["sw_esri"][1]),
        ("Esri, late", 20.6, agg_sw["by_occ"]["ALL"]["ind"]["sw_esri"][2]),
        ("Engineering / Design, pooled", 22.2, agg_sw["by_occ"]["ALL"]["ind"]["sw_engineering"][0]),
        ("Engineering / Design, early", 17.7, agg_sw["by_occ"]["ALL"]["ind"]["sw_engineering"][1]),
        ("Engineering / Design, late", 25.0, agg_sw["by_occ"]["ALL"]["ind"]["sw_engineering"][2]),
        ("Any data type, pooled", 66.8, agg_dt["by_occ"]["ALL"]["ind"]["dt_any"][0]),
        ("Government & Authoritative, pooled", 31.1, agg_dt["by_occ"]["ALL"]["ind"]["dt_6"][0]),
        ("Ground Survey, early", 20.7, agg_dt["by_occ"]["ALL"]["ind"]["dt_3"][1]),
        ("Ground Survey, late", 29.7, agg_dt["by_occ"]["ALL"]["ind"]["dt_3"][2]),
        ("Urban planners % Bach. (req.)", 66.7, agg_edu["by_occ"]["19-3051.00"]["ind"]["req_bach"][0]),
        ("Urban planners % Master+ pref.", 36.3, agg_edu["by_occ"]["19-3051.00"]["ind"]["pref_master_plus"][0]),
        ("Surveying techs % HS (req.)", 47.9, agg_edu["by_occ"]["17-3031.00"]["ind"]["req_hs"][0]),
        ("GIS techs % Bach. (req.)", 52.4, agg_edu["by_occ"]["15-1299.02"]["ind"]["req_bach"][0]),
    ]
    e = agg_edu["by_occ"]["19-3051.00"]["ind"]["bach_plus"]
    checks.append(("Urban planners delta Bach+ (pp)", 10.7, round(e[2] - e[1], 2)))
    e = agg_edu["by_occ"]["15-1299.02"]["ind"]["bach_plus"]
    checks.append(("GIS techs delta Bach+ (pp)", 5.4, round(e[2] - e[1], 2)))

    print("\nValidation against manuscript values")
    print(f"  {'check':<40} {'paper':>7} {'app':>7} {'diff':>6}")
    worst = 0.0
    for label, paper, mine in checks:
        d = (mine - paper) if mine is not None else float("nan")
        worst = max(worst, abs(d))
        flag = "" if abs(d) <= 0.2 else "  <-- check"
        print(f"  {label:<40} {paper:>7.2f} {mine:>7.2f} {d:>+6.2f}{flag}")
    print(f"  max |diff| = {worst:.2f} pp")
    return checks


# ── main ──────────────────────────────────────────────────────────────────────

def main(skip_products=False):
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    print("Loading DB ...")
    df = load_db_frame()
    print(f"  {len(df):,} postings, 2014-2025, 12 occupations")

    print("Loading education records ...")
    edu = load_edu_frame()
    print(f"  {len(edu):,} education records")

    lang_cols = [c for c, _ in LANGUAGES] + ["prog_any"]
    sw_cols = [c for c, _ in SOFTWARE] + ["sw_any"]
    dt_cols = [f"dt_{i}" for i, _ in DATATYPES] + ["dt_any"]
    edu_cols = [c for _, c, _ in DEGREES] + ["bach_plus", "master_plus",
                                             "pref_bach_plus", "pref_master_plus"]

    print("Aggregating ...")
    agg_s = aggregate(df, lang_cols)
    agg_sw = aggregate(df, sw_cols)
    agg_dt = aggregate(df, dt_cols)
    agg_edu = aggregate(edu, edu_cols)

    # fields of study
    fields = {"ALL": top_fields(edu)}
    for code in OCC_CODES:
        fields[code] = top_fields(edu[edu["occ"] == code])

    validate(agg_s, agg_sw, agg_dt, agg_edu)

    # meta
    occ_n = df["occ"].value_counts()
    states_present = sorted(set(agg_s["by_state"]) | set(agg_edu["by_state"]))
    meta = {
        "title": "Interactive supplement: GIS workforce skill demands in U.S. job postings, 2014-2025",
        "n_postings": int(len(df)),
        "n_education_records": int(len(edu)),
        "years": YEARS,
        "periods": {"early": [2014, 2017], "late": [2022, 2025]},
        "min_n": MIN_N,
        "occupations": [
            {"code": c, "name": nm, "n": int(occ_n.get(c, 0))} for c, nm in OCCUPATIONS
        ],
        "states": [{"code": s, "name": STATE_NAMES.get(s, s)} for s in states_present],
        "state_n": {s: agg_s["by_state"][s]["n"] for s in agg_s["by_state"]},
        "indicators": {
            "scripting": [{"key": "prog_any", "label": "Any scripting language"}]
                         + [{"key": c, "label": l} for c, l in LANGUAGES],
            "software": [{"key": "sw_any", "label": "Any GIS software"}]
                        + [{"key": c, "label": l} for c, l in SOFTWARE],
            "datatype": [{"key": "dt_any", "label": "Any data type"}]
                        + [{"key": f"dt_{i}", "label": l} for i, l in DATATYPES],
            "education": [
                {"key": "bach_plus", "label": "Requires Bachelor's or higher"},
                {"key": "master_plus", "label": "Requires Master's or higher"},
                {"key": "pref_bach_plus", "label": "Prefers Bachelor's or higher"},
                {"key": "pref_master_plus", "label": "Prefers Master's or higher"},
            ] + [{"key": c, "label": f"Minimum required: {l}"} for _, c, l in DEGREES],
            "degree_levels": [{"key": c, "label": l} for _, c, l in DEGREES],
        },
    }

    print("Writing JSON ...")
    write_json("meta.json", meta)
    write_json("scripting.json", agg_s)
    write_json("software.json", agg_sw)
    write_json("datatype.json", agg_dt)
    agg_edu["fields"] = fields
    write_json("education.json", agg_edu)

    if skip_products:
        print("  products skipped (--skip-products)")
    else:
        print("Scanning descriptions for named software products ...")
        denoms = dict(agg_sw["by_occ"])
        denoms["ALL_year_n"] = agg_sw["by_year"]["ALL"]["n"]
        products = build_products(denoms)
        write_json("products.json", products)

    total = sum(p.stat().st_size for p in OUT_DIR.glob("*.json"))
    print(f"Done. app/data total: {total/1024:,.0f} KB")


if __name__ == "__main__":
    main(skip_products="--skip-products" in sys.argv[1:])
