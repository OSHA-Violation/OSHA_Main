"""
DS Capstone: WRDS data pull
Causes and Consequences of Labor and OSHA Violations in U.S. Companies

Pulls every WRDS dataset the project needs for the S&P 1500 and saves each one
as a CSV in data/wrds/ next to this script.

SETUP (once)
    pip install wrds pandas

RUN
    python wrds_pull.py                 # everything, in order
    python wrds_pull.py universe        # one step
    python wrds_pull.py compustat esg   # several steps

The first run asks for your WRDS username and password and sends a Duo push.
Say yes when it offers to create a .pgpass file so you are not asked again.

STEPS (the universe step must run first, the rest read its output)
    universe      S&P 1500 firm list                       -> sp1500_universe.csv
    compustat     annual financials + company header       -> compustat_funda.csv, compustat_company.csv
    execucomp     executive pay                            -> execucomp_anncomp.csv
    esg           S&P Global ESG scores                    -> esg_scores.csv
    boardex       boards, directors, education             -> boardex_*.csv
    subsidiaries  parent -> subsidiary names (Exhibit 21)  -> subsidiaries.csv

Every step also adds a line to pull_summary.csv (rows, columns, share missing),
which is what the data presentation asks for.

WRDS data is licensed: keep these files inside the team, not in a public repo.
"""

import sys
import time
from pathlib import Path

import pandas as pd
import wrds

# ----------------------------------------------------------------------------
# Settings: change these, nothing else should need editing
# ----------------------------------------------------------------------------
START_YEAR = 2010
END_YEAR = 2025
WRDS_USERNAME = "pergolsa"   # so the script stops asking for it
OUT = Path(__file__).resolve().parent / "data" / "wrds"

# S&P Global ESG: the score lines we keep (out of roughly 860 available).
ESG_ASPECTS = [
    "S&P Global ESG Score",
    "Environmental Dimension",
    "Social Dimension",
    "Economic Governance Dimension",
    "Occupational Health & Safety",
    "Labor Practice Indicators",
    "Human Capital Development",
    "Human Rights",
    "Living Wage",
    "Corporate Governance",
]

# ----------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------
def save(df, name, note=""):
    """Write a CSV and log its shape and missingness to pull_summary.csv."""
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{name}.csv"
    df.to_csv(path, index=False)
    missing = round(float(df.isna().mean().mean()), 4) if len(df) else None
    row = pd.DataFrame([{
        "file": path.name, "rows": len(df), "columns": df.shape[1],
        "share_missing": missing, "note": note,
        "pulled": time.strftime("%Y-%m-%d %H:%M"),
    }])
    log = OUT / "pull_summary.csv"
    if log.exists():
        old = pd.read_csv(log)
        row = pd.concat([old[old["file"] != path.name], row], ignore_index=True)
    row.to_csv(log, index=False)
    print(f"   saved {path.name}: {len(df):,} rows x {df.shape[1]} columns")
    return df


def sql_list(values):
    """Turn Python values into a quoted SQL list: 'a','b','c'."""
    return ",".join("'" + str(v).replace("'", "''") + "'" for v in values)


def load_universe():
    path = OUT / "sp1500_universe.csv"
    if not path.exists():
        sys.exit("Run the universe step first:  python wrds_pull.py universe")
    return pd.read_csv(path, dtype={"gvkey": str})


def gvkeys():
    return sql_list(load_universe()["gvkey"].str.zfill(6).unique())


# ----------------------------------------------------------------------------
# 1. Universe: who counts as S&P 1500
# ----------------------------------------------------------------------------
def universe(db):
    """
    S&P removed historical index membership from Compustat in 2020, so the
    list is built from two sources:
      a) current members of the S&P 500 / MidCap 400 / SmallCap 600
      b) every firm ExecuComp covered in our years. ExecuComp tracks the
         S&P 1500, so this is the standard stand-in for past membership.
    """
    idx = db.raw_sql("select * from comp.wrds_idx_cst_current")
    save(idx[["indexname"]].drop_duplicates().sort_values("indexname"),
         "index_names_available", "all index names in the table, for reference")
    # exact names of the three headline indexes that make up the S&P 1500
    headline = ["S&P 500", "S&P 400", "S&P 600"]
    cur = idx[idx["indexname"].str.strip().isin(headline)].copy()
    cur["gvkey"] = cur["gvkey"].astype(str).str.strip().str.zfill(6)
    cur_firms = (cur.groupby("gvkey")
                    .agg(sp_index_current=("indexname", lambda s: "; ".join(sorted(set(s)))),
                         ciq_companyid=("companyid", "first"))
                    .reset_index())
    cur_firms["in_sp1500_current"] = 1
    print(f"   current S&P members found: {len(cur_firms):,} (expect about 1,500)")

    ex = db.raw_sql(f"""
        select gvkey, min(year) as execucomp_first_year, max(year) as execucomp_last_year
        from comp_execucomp.anncomp
        where year between {START_YEAR} and {END_YEAR}
        group by gvkey
    """)
    ex["gvkey"] = ex["gvkey"].astype(str).str.zfill(6)

    uni = cur_firms.merge(ex, on="gvkey", how="outer")
    uni["in_sp1500_current"] = uni["in_sp1500_current"].fillna(0).astype(int)
    uni["in_execucomp"] = uni["execucomp_first_year"].notna().astype(int)

    head = db.raw_sql(f"select * from comp.company where gvkey in ({sql_list(uni['gvkey'])})")
    keep = ["gvkey", "conm", "tic", "cik", "ein", "sic", "naics", "gsector", "gind",
            "state", "city", "addzip", "loc", "fic", "ipodate", "dldte"]
    head = head[[c for c in keep if c in head.columns]]
    uni = uni.merge(head, on="gvkey", how="left")
    save(uni, "sp1500_universe", "one row per firm: current S&P 1500 plus ExecuComp history")


# ----------------------------------------------------------------------------
# 2. Compustat: financials
# ----------------------------------------------------------------------------
def compustat(db):
    funda = db.raw_sql(f"""
        select gvkey, datadate, fyear, tic, conm, cik, sich, naicsh,
               at, sale, revt, ni, ib, oibdp, oiadp, capx, ppent, xsga, xrd, xlr,
               emp, ceq, lt, dltt, dlc, che, act, lct, prcc_f, csho
        from comp.funda
        where indfmt = 'INDL' and datafmt = 'STD' and popsrc = 'D' and consol = 'C'
          and fyear between {START_YEAR - 1} and {END_YEAR}
          and gvkey in ({gvkeys()})
    """, date_cols=["datadate"])
    # ready-made ratios used in the proposal
    funda["roa"] = funda["ni"] / funda["at"]
    funda["capx_to_assets"] = funda["capx"] / funda["at"]
    funda["leverage"] = (funda["dltt"].fillna(0) + funda["dlc"].fillna(0)) / funda["at"]
    save(funda, "compustat_funda",
         "firm-year financials; $ in millions, emp in thousands; one extra early year for lags")

    comp = db.raw_sql(f"select * from comp.company where gvkey in ({gvkeys()})")
    save(comp, "compustat_company", "company header: names, industry codes, HQ address, EIN, CIK")


# ----------------------------------------------------------------------------
# 3. ExecuComp: executive pay
# ----------------------------------------------------------------------------
def execucomp(db):
    df = db.raw_sql(f"""
        select * from comp_execucomp.anncomp
        where year between {START_YEAR} and {END_YEAR}
          and gvkey in ({gvkeys()})
    """)
    save(df, "execucomp_anncomp",
         "executive-year pay; CEO rows have ceoann = 'CEO'; tdc1 = total pay in $ thousands")


# ----------------------------------------------------------------------------
# 4. S&P Global ESG scores
# ----------------------------------------------------------------------------
def esg_link(db):
    """
    The ESG table identifies firms by S&P's own institutionid, which is not a
    Compustat or Capital IQ id. This looks through the S&P schemas for a table
    that carries institutionid next to gvkey (or next to the Capital IQ
    companyid), tries each one, and keeps whichever matches the most firms.
    """
    cols = db.raw_sql("""
        select table_schema, table_name, column_name
        from information_schema.columns
        where column_name in ('institutionid', 'gvkey', 'companyid')
          and table_schema in ('sp_esg', 'trucost', 'trucost_common', 'trucost_environ',
                               'ciq', 'ciq_common', 'comp', 'comp_na_daily_all')
    """)
    tabs = (cols.groupby(["table_schema", "table_name"])["column_name"]
                .apply(set).reset_index(name="cols"))
    tabs = tabs[tabs["cols"].apply(lambda c: "institutionid" in c and len(c) > 1)]
    tabs = tabs[tabs["table_name"] != "wrds_esg"]
    # mapping tables first, big data tables last
    tabs["rank"] = tabs["table_name"].apply(
        lambda n: 0 if ("compan" in n or "link" in n or "gvkey" in n) else 1)
    tabs = tabs.sort_values(["rank", "table_name"]).head(8)
    save(tabs.assign(cols=tabs["cols"].apply(lambda c: ", ".join(sorted(c)))),
         "esg_link_candidates", "tables tried for the ESG institutionid -> gvkey link")

    best = pd.DataFrame(columns=["institutionid", "gvkey"])
    for _, t in tabs.iterrows():
        src = f"{t.table_schema}.{t.table_name}"
        try:
            if "gvkey" in t.cols:
                m = db.raw_sql(f"""
                    select distinct institutionid, gvkey from {src}
                    where institutionid is not null and gvkey in ({gvkeys()})
                """)
            else:
                m = db.raw_sql(f"""
                    select distinct x.institutionid, g.gvkey
                    from {src} x join ciq_common.wrds_gvkey g on x.companyid = g.companyid
                    where x.institutionid is not null and g.gvkey in ({gvkeys()})
                """)
        except Exception as err:
            print(f"   {src}: skipped ({type(err).__name__})")
            continue
        print(f"   {src}: links {m['gvkey'].nunique():,} firms")
        if m["gvkey"].nunique() > best["gvkey"].nunique():
            best = m
    return best


def esg(db):
    link = esg_link(db)
    if link.empty:
        print("   !! no link table found. Paste the lines above to Claude.")
        return
    link["institutionid"] = link["institutionid"].astype("int64")
    link["gvkey"] = link["gvkey"].astype(str).str.zfill(6)
    save(link, "esg_link", "S&P institutionid -> gvkey")
    ids = ",".join(str(i) for i in link["institutionid"].unique())

    df = db.raw_sql(f"""
        select institutionid, assessmentyear, scoredate,
               aspectname, dimensionname, scoretype, csascoretypename,
               scorevalue, scoreweight, industryrank,
               csaindustryname, mostrecentsequence
        from sp_esg.wrds_esg
        where aspectname in ({sql_list(ESG_ASPECTS)})
          and institutionid in ({ids})
    """, date_cols=["scoredate"])
    df["institutionid"] = df["institutionid"].astype("int64")
    df = link.merge(df.drop_duplicates(), on="institutionid", how="inner")
    print(f"   firms with ESG scores: {df['gvkey'].nunique():,}")
    save(df, "esg_scores",
         "firm-year-score lines: total ESG, E/S/G dimensions, and labor/safety criteria; scores 0-100")


# ----------------------------------------------------------------------------
# 5. BoardEx: boards, directors, education
# ----------------------------------------------------------------------------
def boardex(db):
    link = db.raw_sql(f"""
        select * from wrdsapps_link_crsp_comp_bdx.bdxcrspcomplink
        where gvkey in ({gvkeys()})
    """)
    save(link, "boardex_link", "gvkey -> BoardEx companyid; use preferred = 1 when a firm has several")
    ids = ",".join(str(int(x)) for x in link["companyid"].dropna().unique())
    if not ids:
        print("   !! no BoardEx matches, skipping the rest of this step")
        return

    summary = db.raw_sql(f"""
        select * from boardex_na.na_wrds_org_summary
        where companyid in ({ids})
          and annualreportdate >= '{START_YEAR}-01-01'
    """, date_cols=["annualreportdate"])
    save(summary, "boardex_org_summary",
         "director-year rows with board size, gender ratio, tenure, pay")

    comp = db.raw_sql(f"""
        select * from boardex_na.na_wrds_org_composition
        where companyid in ({ids})
          and (dateendrole is null or dateendrole >= '{START_YEAR}-01-01')
    """, date_cols=["datestartrole", "dateendrole"])
    save(comp, "boardex_org_composition", "who held which role and when (directors and senior managers)")

    edu = db.raw_sql(f"""
        select * from boardex_na.na_dir_profile_education
        where directorid in (
            select distinct directorid from boardex_na.na_wrds_org_composition
            where companyid in ({ids})
              and (dateendrole is null or dateendrole >= '{START_YEAR}-01-01')
        )
    """)
    save(edu, "boardex_education",
         "one row per degree; companyname is the school (used for the Jesuit-education flag)")


# ----------------------------------------------------------------------------
# 6. Subsidiaries: needed to match OSHA establishment names to parents
# ----------------------------------------------------------------------------
def subsidiaries(db):
    df = db.raw_sql(f"""
        select gvkey, cik, coname, clean_company as subsidiary_clean,
               country_code, subdiv_code,
               min(extract(year from fdate)) as first_year_listed,
               max(extract(year from fdate)) as last_year_listed
        from wrdsapps_subsidiary.wrds_relationships
        where gvkey in ({gvkeys()})
        group by gvkey, cik, coname, clean_company, country_code, subdiv_code
    """)
    save(df, "subsidiaries",
         "parent-subsidiary pairs from SEC Exhibit 21 with the years each subsidiary was listed")


# ----------------------------------------------------------------------------
STEPS = {
    "universe": universe,
    "compustat": compustat,
    "execucomp": execucomp,
    "esg": esg,
    "boardex": boardex,
    "subsidiaries": subsidiaries,
}

if __name__ == "__main__":
    todo = sys.argv[1:] or list(STEPS)
    unknown = [s for s in todo if s not in STEPS]
    if unknown:
        sys.exit(f"Unknown step(s): {unknown}. Choose from: {', '.join(STEPS)}")

    db = wrds.Connection(wrds_username=WRDS_USERNAME)
    failed = []
    for step in todo:
        print(f"\n[{step}]")
        t0 = time.time()
        try:
            STEPS[step](db)
            print(f"   done in {time.time() - t0:.0f}s")
        except SystemExit:
            raise
        except Exception as err:  # keep going so one bad table does not stop the rest
            failed.append(step)
            print(f"   !! {step} failed: {type(err).__name__}: {str(err)[:600]}")
    db.close()

    print(f"\nFiles are in {OUT}")
    if failed:
        print(f"Failed steps: {', '.join(failed)}. Paste the error lines above to Claude.")
