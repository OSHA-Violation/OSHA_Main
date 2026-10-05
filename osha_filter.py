"""
DS Capstone: cut the full DOL downloads down to what the project needs

Reads the four zips in data/osha/ directly (no unzipping) and writes smaller
CSVs to data/osha/filtered/.

RUN (from the DS_Capstone folder)
    .venv/bin/python osha_filter.py

WHAT IT KEEPS
    inspections   opened in START_YEAR or later
    violations    belonging to those inspections
    accidents     dated START_YEAR or later
    wage & hour   cases with findings dated START_YEAR or later

IT ALSO WRITES (small files, for checking and for the slides)
    osha_summary.csv         rows read and rows kept per dataset
    osha_columns.csv         every column, share missing, an example value
    osha_by_year.csv         rows kept per year per dataset
    osha_establishments.csv  one row per distinct workplace name + location,
                             with its inspection count: the list we match to firms
"""

import io
import re
import time
import zipfile
from collections import Counter
from pathlib import Path

import pandas as pd

# ----------------------------------------------------------------------------
START_YEAR = 2010
HERE = Path(__file__).resolve().parent
IN = HERE / "data" / "osha"
OUT = IN / "filtered"
# ----------------------------------------------------------------------------

summary, columns_log, by_year = [], [], []


def natural(name):
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", name)]


def chunks(zip_name):
    """Yield every CSV inside a zip as a text DataFrame, all with the same columns."""
    path = IN / zip_name
    if not path.exists():
        print(f"   !! {zip_name} not found in {IN}")
        return
    with zipfile.ZipFile(path) as z:
        members = sorted((m for m in z.namelist() if m.lower().endswith(".csv")), key=natural)
        header = None
        for m in members:
            raw = z.read(m)
            first = raw.split(b"\n", 1)[0].decode("utf-8", "replace").strip()
            if header is None:
                header = first
                names = pd.read_csv(io.StringIO(first), dtype=str).columns.tolist()
            has_header = first == header
            df = pd.read_csv(
                io.BytesIO(raw), dtype=str, encoding="utf-8", encoding_errors="replace",
                header=0 if has_header else None, names=None if has_header else names,
                on_bad_lines="skip",
            )
            df.columns = [c.strip().lower() for c in df.columns]
            yield df


def pick(df, candidates):
    for c in candidates:
        if c in df.columns:
            return c
    return None


def year_of(series):
    yr = pd.to_numeric(series.astype(str).str.slice(0, 4), errors="coerce")
    if yr.between(1900, 2100).mean() < 0.5:      # not year-first: parse properly
        yr = pd.to_datetime(series, errors="coerce").dt.year
    return yr


def run(label, zip_name, out_name, keep, on_kept=None):
    """Stream one zip through `keep` (df -> filtered df) and write the result."""
    print(f"\n[{label}]")
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    out = OUT / out_name
    if out.exists():
        out.unlink()
    read = kept = 0
    missing, example, cols = Counter(), {}, []
    for df in chunks(zip_name):
        read += len(df)
        cols = cols or df.columns.tolist()
        sub = keep(df)
        if sub is None or sub.empty:
            continue
        sub.to_csv(out, mode="a", index=False, header=not out.exists())
        kept += len(sub)
        missing.update(sub.isna().sum().to_dict())
        for c in sub.columns:
            if c not in example:
                vals = sub[c].dropna()
                if len(vals):
                    example[c] = str(vals.iloc[0])[:60]
        if on_kept:
            on_kept(sub)
    summary.append({"dataset": label, "source_zip": zip_name, "rows_in_full_file": read,
                    "rows_kept": kept, "columns": len(cols), "output_file": out_name})
    for c in cols:
        columns_log.append({"dataset": label, "column": c,
                            "share_missing": round(missing[c] / kept, 4) if kept else None,
                            "example": example.get(c, "")})
    print(f"   read {read:,} rows, kept {kept:,}, {len(cols)} columns  ({time.time() - t0:.0f}s)")
    print(f"   columns: {', '.join(cols)}")


# ----------------------------------------------------------------------------
# 1. Inspections
# ----------------------------------------------------------------------------
kept_inspections = set()
estabs = {}   # (name, city, state, zip, naics) -> [count, first_year, last_year]
insp_years = Counter()


def keep_inspections(df):
    date = pick(df, ["open_date", "open_dt"])
    if date is None:
        raise SystemExit(f"No open date column in inspections. Columns: {list(df.columns)}")
    yr = year_of(df[date])
    sub = df[yr >= START_YEAR].copy()
    sub["open_year"] = yr[yr >= START_YEAR].astype(int)
    return sub


def track_inspections(sub):
    kept_inspections.update(sub["activity_nr"].astype(str))
    insp_years.update(sub["open_year"].tolist())
    key_cols = [c for c in ["estab_name", "site_city", "site_state", "site_zip", "naics_code"]
                if c in sub.columns]
    grouped = sub.groupby(key_cols, dropna=False)["open_year"].agg(["size", "min", "max"])
    for key, (n, lo, hi) in zip(grouped.index, grouped.values):
        cur = estabs.get(key)
        if cur is None:
            estabs[key] = [int(n), int(lo), int(hi)]
        else:
            cur[0] += int(n); cur[1] = min(cur[1], int(lo)); cur[2] = max(cur[2], int(hi))
    track_inspections.key_cols = key_cols


run("inspections", "OSHA_inspection.zip", "osha_inspections.csv", keep_inspections, track_inspections)
by_year += [{"dataset": "inspections", "year": y, "rows": n} for y, n in sorted(insp_years.items())]

if estabs:
    est = pd.DataFrame([list(k) + v for k, v in estabs.items()],
                       columns=track_inspections.key_cols + ["n_inspections", "first_year", "last_year"])
    est.sort_values("n_inspections", ascending=False).to_csv(OUT / "osha_establishments.csv", index=False)
    print(f"   distinct workplaces (name + location): {len(est):,}")

# ----------------------------------------------------------------------------
# 2. Violations: only those tied to the inspections we kept
# ----------------------------------------------------------------------------
viol_years = Counter()


def keep_violations(df):
    return df[df["activity_nr"].astype(str).isin(kept_inspections)]


def track_violations(sub):
    date = pick(sub, ["issuance_date", "issuance_dt"])
    if date:
        viol_years.update(year_of(sub[date]).dropna().astype(int).tolist())


run("violations", "OSHA_violation.zip", "osha_violations.csv", keep_violations, track_violations)
by_year += [{"dataset": "violations", "year": y, "rows": n} for y, n in sorted(viol_years.items())]

# ----------------------------------------------------------------------------
# 3. Accidents and 4. Wage & Hour: filter on their own dates
# ----------------------------------------------------------------------------
def by_date(label, candidates):
    years = Counter()

    def keep(df):
        date = pick(df, candidates)
        if date is None:
            return df          # no usable date column: keep everything
        yr = year_of(df[date])
        years.update(yr[yr >= START_YEAR].astype(int).tolist())
        return df[yr >= START_YEAR]

    return keep, years


keep_acc, acc_years = by_date("accidents", ["event_date"])
run("accidents", "OSHA_accident.zip", "osha_accidents.csv", keep_acc)
by_year += [{"dataset": "accidents", "year": y, "rows": n} for y, n in sorted(acc_years.items())]

keep_whd, whd_years = by_date("wage_hour", ["findings_end_date", "findings_start_date"])
run("wage_hour", "WHD_enforcement.zip", "whd_enforcement.csv", keep_whd)
by_year += [{"dataset": "wage_hour", "year": y, "rows": n} for y, n in sorted(whd_years.items())]

# ----------------------------------------------------------------------------
pd.DataFrame(summary).to_csv(OUT / "osha_summary.csv", index=False)
pd.DataFrame(columns_log).to_csv(OUT / "osha_columns.csv", index=False)
pd.DataFrame(by_year).to_csv(OUT / "osha_by_year.csv", index=False)
print(f"\nDone. Files are in {OUT}")
