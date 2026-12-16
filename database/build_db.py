"""
DS Capstone: build the database from the CSVs in data/

RUN
    .venv/bin/python db/build_db.py --target test  --sample 50000 --recreate
    .venv/bin/python db/build_db.py --target cloud --recreate
    .venv/bin/python db/build_db.py --dry-run --sample 50000      (no database)

--target NAME reads DB_<NAME>_* from .env (see db/dbconfig.py), so this runs
against TiDB Cloud today and a plain MySQL 8.0 server later without a code
change. Nothing here is TiDB-only.

--sample N builds a test database that still reproduces the real match numbers:
every inspection and wage case the matcher linked to a firm is kept in full,
plus N randomly chosen unmatched inspections and N unmatched wage cases
(seed 2026) so the all-employers benchmark view has a denominator. Dependent
rows (citations, injuries) follow their parent. The firm tables are small and
are always loaded whole.

--dry-run runs every extract and transform, counts the rows and reports the
column coverage, and touches no database. Use it to check the ETL offline.

The column list for each table is parsed out of db/schema.sql at run time, so
a column added there and not handled here is reported instead of silently
dropped.

NOTHING IN data/ IS WRITTEN. This script only reads.
"""
import argparse
import re
import sys
import time
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dbconfig

ROOT = dbconfig.ROOT
DATA = ROOT / "data"
WRDS = DATA / "wrds"
OSHA = DATA / "osha" / "filtered"
MATCHED = DATA / "matched"
DOCS = ROOT / "docs"
SCHEMA = Path(__file__).resolve().parent / "schema.sql"

SEED = 2026

# Date sanity windows. There is no single window that works for every field:
#   * Firm and deal dates legitimately go back decades -- Capital IQ deals start
#     in 1976 and ipodate can be much older -- so the default has to be wide.
#   * The DOL extracts are filtered to 2010 onward, so anything before 2009 in a
#     PRIMARY event date is junk by construction. That is what nulls the single
#     1996 violation and the WHD year 3021.
#   * Follow-on DOL dates (abatement, contest, final order, case close) can
#     legitimately fall after the inspection, so they get a late ceiling; their
#     junk is unmistakable (years 0018, 0120, 0210, 2103, 2112).
#   * findings_start_date is the exception that proves the rule: 13,952 wage
#     cases legitimately START before 2009 and END in 2010+, which is why the
#     file contains them. It uses the WIDE window. Narrowing it would silently
#     destroy real data.
WIDE = (1900, 2027)        # firm dates, PE deal dates, WHD findings_start_date
DOL_EVENT = (2009, 2027)   # open_date, issuance_date, event_date, findings_end_date
DOL_AFTER = (2000, 2035)   # abate / contest / final_order / close_* dates
MIN_YEAR, MAX_YEAR = WIDE

# The 8 ESG aspects the project uses, and the panel's column names for them.
ESG_ASPECTS = [
    "S&P Global ESG Score", "Environmental Dimension", "Social Dimension",
    "Economic Governance Dimension", "Corporate Governance",
    "Occupational Health & Safety", "Human Rights", "Living Wage",
]


# ---------------------------------------------------------------------------
# transforms
# ---------------------------------------------------------------------------
def _nullify(values, ok, index):
    """Object-dtype Series carrying real None where ok is False, so pymysql
    sends SQL NULL rather than the string 'nan' or a numpy NaN.

    The caller's index is preserved. That matters: the loaders assemble their
    output with pd.DataFrame({...}), which ALIGNS ON INDEX. A helper that
    returned a fresh RangeIndex would silently reindex against source frames
    whose index is not 0..n-1 -- every chunked read and every filtered or
    deduplicated frame -- inventing and dropping rows.
    """
    out = pd.Series(values, index=index, dtype=object)
    out[~np.asarray(ok)] = None
    return out


def txt(s, limit=None):
    """Text as-is, preserving leading zeros. Blank becomes NULL."""
    v = s.astype("string").str.strip()
    if limit:
        v = v.str.slice(0, limit)
    ok = (v.notna() & v.ne("")).to_numpy()
    return _nullify(v.to_numpy(dtype=object), ok, s.index)


def num(s):
    v = pd.to_numeric(s, errors="coerce")
    return _nullify(v.to_numpy(dtype=object), v.notna().to_numpy(), s.index)


def integer(s):
    v = pd.to_numeric(s, errors="coerce")
    return _nullify(v.round().astype("Int64").to_numpy(dtype=object),
                    v.notna().to_numpy(), s.index)


def date(s, window=WIDE):
    """DOL dates arrive as 'YYYY-MM-DD 00:00:00+00:00'. Anything outside the
    field's window becomes NULL rather than failing the load."""
    lo, hi = window
    d = pd.to_datetime(s.astype("string").str.slice(0, 10), errors="coerce")
    ok = (d.notna() & d.dt.year.between(lo, hi)).to_numpy()
    return _nullify(d.dt.strftime("%Y-%m-%d").to_numpy(dtype=object), ok, s.index)


def year_of(s, window=WIDE):
    lo, hi = window
    v = pd.to_numeric(s, errors="coerce")
    ok = (v.notna() & v.between(lo, hi)).to_numpy()
    return _nullify(v.astype("Int64").to_numpy(dtype=object), ok, s.index)


def flag(s, true_value):
    return (s.astype("string") == true_value).astype(int)


def first2(s):
    return txt(s.astype("string").str.slice(0, 2))


# ---------------------------------------------------------------------------
# schema introspection
# ---------------------------------------------------------------------------
def schema_keys(sql_text):
    """{table: [pk column, ...]} parsed from the CREATE TABLE statements."""
    keys = {}
    for stmt in dbconfig.statements(sql_text):
        m = re.match(r"CREATE TABLE\s+(\w+)\s*\(", stmt, re.I | re.S)
        if not m:
            continue
        pk = re.search(r"PRIMARY KEY\s*\(([^)]*)\)", stmt, re.I)
        keys[m.group(1)] = [c.strip() for c in pk.group(1).split(",")] if pk else []
    return keys


def schema_columns(sql_text):
    """{table: [column, ...]} parsed from the CREATE TABLE statements."""
    tables = {}
    for stmt in dbconfig.statements(sql_text):
        m = re.match(r"CREATE TABLE\s+(\w+)\s*\(", stmt, re.I | re.S)
        if not m:
            continue
        body = stmt[m.end():]
        cols = []
        depth = 0
        for line in body.splitlines():
            t = line.strip()
            depth += t.count("(") - t.count(")")
            w = re.match(r"([a-z_][a-z0-9_]*)\s+"
                         r"(CHAR|VARCHAR|TEXT|TINYINT|SMALLINT|INT|BIGINT|DOUBLE|"
                         r"DECIMAL|DATE|TIMESTAMP)", t, re.I)
            if w and not re.match(r"(PRIMARY|UNIQUE|KEY|CONSTRAINT|FOREIGN)", t, re.I):
                cols.append(w.group(1))
        tables[m.group(1)] = cols
    return tables


# ---------------------------------------------------------------------------
# sampling
# ---------------------------------------------------------------------------
class Sample:
    """Which DOL ids survive into a sampled test database."""

    def __init__(self, n=None):
        self.n = n
        self.activity_nr = None     # None = keep everything
        self.summary_nr = None
        self.case_id = None

    @property
    def on(self):
        return self.n is not None

    def prepare(self, matched_activity, matched_cases):
        if not self.on:
            return
        rng = np.random.default_rng(SEED)
        insp = pd.read_csv(OSHA / "osha_inspections.csv", dtype=str,
                           usecols=["activity_nr"])["activity_nr"]
        unmatched = insp[~insp.isin(matched_activity)]
        take = rng.choice(unmatched.values, size=min(self.n, len(unmatched)), replace=False)
        self.activity_nr = set(matched_activity) | set(take)

        whd = pd.read_csv(OSHA / "whd_enforcement.csv", dtype=str,
                          usecols=["case_id"])["case_id"]
        un_w = whd[~whd.isin(matched_cases)]
        take_w = rng.choice(un_w.values, size=min(self.n, len(un_w)), replace=False)
        self.case_id = set(matched_cases) | set(take_w)

        inj = pd.read_csv(OSHA / "osha_accident_injuries.csv", dtype=str,
                          usecols=["summary_nr", "activity_nr"])
        self.summary_nr = set(inj.loc[inj.activity_nr.isin(self.activity_nr), "summary_nr"])
        print(f"   sample: {len(self.activity_nr):,} inspections "
              f"({len(matched_activity):,} matched + {len(take):,} unmatched), "
              f"{len(self.case_id):,} wage cases, {len(self.summary_nr):,} accidents")

    def keep(self, df, col, which):
        ids = getattr(self, which)
        return df if ids is None else df[df[col].isin(ids)]


# ---------------------------------------------------------------------------
# loaders: each returns a DataFrame whose columns are database column names
# ---------------------------------------------------------------------------
def load_firm():
    u = pd.read_csv(WRDS / "sp1500_universe.csv", dtype=str)
    c = pd.read_csv(WRDS / "compustat_company.csv", dtype=str)
    extra = ["conml", "gsubind", "incorp", "costat", "weburl", "busdesc"]
    d = u.merge(c[["gvkey"] + extra], on="gvkey", how="left")
    return pd.DataFrame({
        "gvkey": txt(d.gvkey), "conm": txt(d.conm, 60), "conml": txt(d.conml, 100),
        "cik": txt(d.cik, 10), "cik_int": integer(d.cik), "ein": txt(d.ein, 12),
        "sic": txt(d.sic, 4), "naics": txt(d.naics, 6), "naics2": first2(d.naics),
        "gsector": txt(d.gsector, 2), "gind": txt(d.gind, 6), "gsubind": txt(d.gsubind, 8),
        "state": txt(d.state, 2), "city": txt(d.city, 40), "addzip": txt(d.addzip, 12),
        "loc": txt(d["loc"], 3), "fic": txt(d.fic, 3),
        "incorp": txt(d.incorp, 2), "ipodate": date(d.ipodate), "dldte": date(d.dldte),
        "costat": txt(d.costat, 1), "weburl": txt(d.weburl, 120), "busdesc": txt(d.busdesc),
        "sp_index_current": txt(d.sp_index_current, 10),
        "in_sp1500_current": integer(d.in_sp1500_current.fillna("0")),
        "ciq_companyid": integer(d.ciq_companyid),
        "in_execucomp": integer(d.in_execucomp),
        "execucomp_first_year": year_of(d.execucomp_first_year),
        "execucomp_last_year": year_of(d.execucomp_last_year),
    })


def load_financials():
    f = pd.read_csv(WRDS / "compustat_funda.csv",
                    dtype={"gvkey": str, "cik": str, "sich": str, "naicsh": str},
                    low_memory=False)
    f = f[f.fyear.notna()].copy()
    # the one duplicate firm-year (Victoria's Secret 2020): keep the latest
    # datadate, exactly as build_panel.py does. 36,698 rows -> 36,697.
    before = len(f)
    f = (f.sort_values(["gvkey", "fyear", "datadate"])
          .drop_duplicates(["gvkey", "fyear"], keep="last"))
    if before != len(f):
        print(f"   dropped {before - len(f)} duplicate firm-year(s), keeping the latest datadate")
    fye = pd.to_datetime(f.datadate, errors="coerce")
    items = ["at", "sale", "revt", "ni", "ib", "oibdp", "oiadp", "capx", "ppent", "xsga",
             "xrd", "xlr", "emp", "ceq", "lt", "dltt", "dlc", "che", "act", "lct",
             "prcc_f", "csho", "roa", "capx_to_assets", "leverage"]
    out = pd.DataFrame({
        "gvkey": txt(f.gvkey), "year": year_of(f.fyear), "datadate": date(f.datadate),
        "fye_month": integer(fye.dt.month), "fye_december": (fye.dt.month == 12).astype(int),
        "tic": txt(f.tic, 10), "conm": txt(f.conm, 60), "cik": txt(f.cik, 10),
        "sich": txt(f.sich, 4), "naicsh": txt(f.naicsh, 6),
    })
    for c in items:
        out[c] = num(f[c])
    return out


def load_ceo_year():
    cols = ["gvkey", "year", "execid", "ceoann", "exec_fullname", "tdc1", "salary", "bonus",
            "stock_awards", "option_awards", "age", "gender", "shrown_tot_pct", "becameceo"]
    ex = pd.read_csv(WRDS / "execucomp_anncomp.csv", dtype={"gvkey": str}, usecols=cols)
    ex = ex[(ex.ceoann == "CEO") & ex.year.notna()].copy()
    # is_panel_ceo marks the row build_panel.py uses: of two CEOs in one
    # firm-year (137 cases) it keeps the higher paid.
    ex = ex.sort_values("tdc1")
    panel = ex.drop_duplicates(["gvkey", "year"], keep="last").index
    ex["is_panel_ceo"] = ex.index.isin(panel).astype(int)
    tenure = pd.to_numeric(ex.year, errors="coerce") - pd.to_datetime(
        ex.becameceo, errors="coerce").dt.year
    return pd.DataFrame({
        "gvkey": txt(ex.gvkey), "year": year_of(ex.year), "execid": integer(ex.execid),
        "is_panel_ceo": ex.is_panel_ceo.values,
        "ceo_name": txt(ex.exec_fullname, 80), "ceo_total_pay": num(ex.tdc1),
        "ceo_salary": num(ex.salary), "ceo_bonus": num(ex.bonus),
        "ceo_stock_awards": num(ex.stock_awards), "ceo_option_awards": num(ex.option_awards),
        "ceo_age": integer(ex.age), "ceo_female": flag(ex.gender, "FEMALE"),
        "ceo_tenure": integer(tenure), "ceo_own_pct": num(ex.shrown_tot_pct),
        "becameceo": date(ex.becameceo),
    })


def load_pay_ratio():
    z = sorted(ROOT.glob("CEO_Pay_Ratio_CAM*.zip"))[-1]
    with zipfile.ZipFile(z) as zf:
        member = next(m for m in zf.namelist() if m.endswith("ceo_pay_ratio_data_final.csv"))
        pr = pd.read_csv(zf.open(member), low_memory=False)
    # (CIK, Fiscal_Year) is already unique in the source: nothing to dedupe.
    return pd.DataFrame({
        "cik": integer(pr.CIK), "year": year_of(pr.Fiscal_Year),
        "pay_ratio": num(pr.Pay_Ratio), "pr_ceo_total_pay": num(pr.PEO_Total),
        "pr_median_worker_pay": num(pr.Median_Pay), "cal_pay_ratio": num(pr.Cal_PayRatio),
        "abs_diff": num(pr.Abs_Diff),
        "pay_ratio_checks_out": flag(pr.Is_Close.astype(str).str.lower(), "true"),
        "fdate": date(pr.Fdate), "url_htm": txt(pr.Url_HTM, 255),
    })


def load_esg_score():
    e = pd.read_csv(WRDS / "esg_scores.csv", dtype={"gvkey": str}, low_memory=False)
    e = e[(e.mostrecentsequence == 1) & e.aspectname.isin(ESG_ASPECTS) & e.gvkey.notna()]
    # Both score types are kept: S&P ships a company-reported Raw score AND its
    # own Modeled estimate for every cell. Preferring Raw is the panel
    # builder's job, not this table's.
    return pd.DataFrame({
        "gvkey": txt(e.gvkey), "year": year_of(e.assessmentyear),
        "aspect": txt(e.aspectname, 48), "score_type": txt(e.csascoretypename, 8),
        "score_date": date(e.scoredate, WIDE),          # part of the primary key
        "score_value": num(e.scorevalue), "score_weight": num(e.scoreweight),
        "industry_rank": txt(e.industryrank, 20), "csa_industry": txt(e.csaindustryname, 80),
        "institutionid": integer(e.institutionid),
    })


def load_board_year():
    bl = pd.read_csv(WRDS / "boardex_link.csv", dtype={"gvkey": str})
    bl = bl[bl.preferred == 1][["gvkey", "companyid"]].drop_duplicates()
    b = pd.read_csv(WRDS / "boardex_org_summary.csv",
                    usecols=["rowtype", "ned", "annualreportdate", "companyid", "directorid",
                             "numberdirectors", "genderratio", "nationalitymix",
                             "succession", "attrition", "networksize"])
    b = b[b.rowtype == "Board Member"].copy()
    d = pd.to_datetime(b.annualreportdate, errors="coerce")
    b["year"] = (d.dt.year - (d.dt.month <= 5).astype(int)).astype("Int64")
    b = b[b.annualreportdate == b.groupby(["companyid", "year"])["annualreportdate"].transform("max")]
    g = b.groupby(["companyid", "year"]).agg(
        annualreportdate=("annualreportdate", "first"),
        board_size=("directorid", "nunique"),
        board_independent_share=("ned", lambda s: (s == "Yes").mean()),
        board_male_share=("genderratio", "first"),
        board_nationality_mix=("nationalitymix", "first"),
        board_attrition=("attrition", "first"),
        board_network_size=("networksize", "first")).reset_index()
    g = (g.merge(bl, on="companyid").sort_values("board_size")
          .drop_duplicates(["gvkey", "year"], keep="last"))
    return pd.DataFrame({
        "gvkey": txt(g.gvkey), "year": year_of(g.year), "companyid": integer(g.companyid),
        "annualreportdate": date(g.annualreportdate), "board_size": integer(g.board_size),
        "board_independent_share": num(g.board_independent_share),
        "board_male_share": num(g.board_male_share),
        "board_nationality_mix": num(g.board_nationality_mix),
        "board_attrition": num(g.board_attrition),
        "board_network_size": num(g.board_network_size),
    })


PE_FIRMS_RE = None


def _pe_regex():
    """The buyout / growth-equity name list from build_panel.py, read from the
    script itself so the two can never disagree."""
    global PE_FIRMS_RE
    if PE_FIRMS_RE is None:
        src = (ROOT / "build_panel.py").read_text()
        body = src.split("PE_FIRMS = [", 1)[1].split("]", 1)[0]
        names = re.findall(r'"([^"]+)"', body)
        PE_FIRMS_RE = re.compile(r"\b(" + "|".join(re.escape(n) for n in names) + r")\b")
    return PE_FIRMS_RE


def _investors(text, majority=False):
    rx = _pe_regex()
    out = []
    for item in str(text).split(";") if pd.notna(text) else []:
        name = item.split("(")[0].strip()
        if rx.search(name) and (not majority or "Majority" in item):
            out.append(name)
    return out


def load_pe_snapshot():
    xl = sorted(DATA.glob("SPGlobal_Export_*.xlsx"))[-1]
    pe = pd.read_excel(xl, header=2, dtype=str).iloc[3:]
    pe.columns = ["entity_name", "entity_id", "ownership_status", "current_investors",
                  "prior_investors", "stake_type", "stake_pct", "spciq_id",
                  "exch_ticker", "cusip"]
    pe = pe[pe.entity_name.notna()].copy()
    ciq = pd.to_numeric(pe.spciq_id.str.replace("IQ", "", regex=False), errors="coerce")
    u = pd.read_csv(WRDS / "sp1500_universe.csv", dtype=str)
    ids = u.assign(ciq=pd.to_numeric(u.ciq_companyid, errors="coerce"))[["gvkey", "ciq"]].dropna()
    pe["ciq"] = ciq
    pe = pe.merge(ids, on="ciq", how="left")
    cur, pri = pe.current_investors, pe.prior_investors
    status = pe.ownership_status.fillna("")
    cur_pe = cur.apply(lambda t: len(_investors(t)) > 0)
    pri_pe = pri.apply(lambda t: len(_investors(t)) > 0)
    maj = (cur.apply(lambda t: len(_investors(t, True)) > 0)
           | pri.apply(lambda t: len(_investors(t, True)) > 0))
    names = ["; ".join(dict.fromkeys(_investors(a) + _investors(b))) for a, b in zip(cur, pri)]
    return pd.DataFrame({
        "sp_entity_id": integer(pe.entity_id), "gvkey": txt(pe.gvkey),
        "entity_name": txt(pe.entity_name, 160), "spciq_id": txt(pe.spciq_id, 16),
        "exch_ticker": txt(pe.exch_ticker, 24), "cusip": txt(pe.cusip, 12),
        "ownership_status": txt(pe.ownership_status), "current_investors": txt(cur),
        "prior_investors": txt(pri), "stake_type": txt(pe.stake_type),
        "stake_pct": txt(pe.stake_pct),
        "pe_ciq_sponsor_ever": (status.str.contains("Sponsor-Backed")
                                & ~status.str.contains("Never Sponsor")).astype(int),
        "pe_current": cur_pe.astype(int), "pe_prior": pri_pe.astype(int),
        "pe_ever": (cur_pe | pri_pe).astype(int), "pe_majority_ever": maj.astype(int),
        "pe_firm_names": txt(pd.Series(names, index=pe.index), 500),
    })


def announced(series):
    """Parse SPTR_ANN_DATE however it arrives.

    pandas read_excel converts the column's real date cells to datetimes and
    dtype=str then stringifies them ('2005-08-22 00:00:00'), so the Excel serial
    numbers a raw XML reader sees are already gone. Parsing as a serial yields
    NaT for all 62,585 rows -- which is exactly the bug this replaced, and it
    silently emptied every PE-by-year flag. Try datetimes first and fall back to
    the serial so either form works.
    """
    s = series.astype("string")
    out = pd.to_datetime(s, errors="coerce")
    missing = out.isna() & s.notna()
    if missing.any():
        serial = pd.to_numeric(s.where(missing), errors="coerce")
        ok = serial.notna() & serial.between(1, 80000)      # 1900-2119, no overflow
        if ok.any():
            out = out.fillna(pd.Series(
                pd.Timestamp("1899-12-30") + pd.to_timedelta(serial.where(ok), unit="D"),
                index=series.index))
    return out

def load_pe_deal():
    xl = DATA / "PE_Capital_IQ.xlsx"
    d = pd.read_excel(xl, header=4, dtype=str)
    d.columns = ["target_name", "transaction_id", "ann_date", "status", "transaction_value",
                 "buyers", "investors", "target_entity", "geography", "pe_involvement",
                 "transaction_value2"][:len(d.columns)]
    d = d[d.target_name.notna() & d.transaction_id.notna()].copy()
    # There is no closing date in this export, so every by-year PE flag is based
    # on the ANNOUNCED date.
    ann = announced(d.ann_date)
    return pd.DataFrame({
        "transaction_id": txt(d.transaction_id, 20), "target_name": txt(d.target_name, 200),
        "announced_date": date(ann.dt.strftime("%Y-%m-%d")), "announced_year": year_of(ann.dt.year),
        "status": txt(d.status, 12), "transaction_value": num(d.transaction_value),
        "buyers": txt(d.buyers), "investors": txt(d.investors),
        "target_entity": txt(d.target_entity, 255), "geography": txt(d.geography, 60),
        "pe_involvement": txt(d.pe_involvement, 3),
    })


def load_pe_deal_firm():
    """PE deal target -> gvkey, produced by db/pe_match.py.

    Only buyer-side matches are in the file. The semantics column there splits
    firm_itself from unit_of_firm; both are loaded, because which one feeds the
    panel flags is an analysis choice, not a storage one.
    """
    path = MATCHED / "pe_deal_firm.csv"
    if not path.exists():
        print("   skipped: run db/pe_match.py first")
        return pd.DataFrame(columns=["transaction_id", "gvkey", "match_rule",
                                     "matched_name", "name_used", "confidence"])
    d = pd.read_csv(path, dtype=str)
    return pd.DataFrame({
        "transaction_id": txt(d.transaction_id, 20), "gvkey": txt(d.gvkey),
        "match_rule": txt(d.match_rule, 24), "matched_name": txt(d.matched_name, 200),
        "name_used": txt(d.name_used, 8), "confidence": txt(d.confidence, 6),
    })


# Where each tier's panel lives, most-preferred first. The master moved on
# 2026-11-15: the high build IS data/firm_year_panel.csv now, and the retired
# high+medium build lives in data/archive/. Candidate lists rather than single
# paths, so a freshly rebuilt staging file is picked up if one is present.
PANEL_TIERS = {
    "high": ["firm_year_panel.csv",                       # the master
             "panel/firm_year_panel_high.csv"],           # a staging rebuild
    "high_medium": ["panel/firm_year_panel_high_medium.csv",   # if rebuilt
                    "archive/firm_year_panel_high_medium_reproducible.csv"],
}


def load_firm_year_panel():
    """Both panel builds, keyed by match_tier, plus the next-year targets.

    The panel itself is what build_panel.py produced: the 'high_medium' rows
    must come back byte-equal to data/firm_year_panel.csv, which is what
    validate_db.py's panel comparison checks. The two *_next columns are added
    here, as a lead of the panel's own columns, so the CSVs the team works from
    keep their shape.
    """
    frames = []
    for tier, candidates in PANEL_TIERS.items():
        path = next((DATA / c for c in candidates if (DATA / c).exists()), None)
        if path is None:
            print(f"   skipped {tier}: none of {candidates} found -- "
                  f"run build_panel.py --tier {tier}")
            continue
        print(f"   {tier}: reading {path.relative_to(ROOT)}")
        # dtype=str for EVERY column, as the other loaders do. Reading the
        # panel back with only gvkey as text lets pandas infer the
        # numeric-looking text columns as floats, so sich 3089 returns as
        # "3089.0" and overflows CHAR(4) -- and gsector 20 would become "20.0",
        # gind 201030 "201030.0", naics2 "31.0". The per-column transforms below
        # do the typing instead.
        d = pd.read_csv(path, dtype=str, low_memory=False)
        d.insert(0, "match_tier", tier)
        frames.append(d)
        print(f"   {tier}: {len(d):,} rows x {d.shape[1]} columns")
    if not frames:
        return pd.DataFrame(columns=["match_tier", "gvkey", "year"])
    p = pd.concat(frames, ignore_index=True)

    # next-year targets: the FOLLOWING year's values, and only when that year is
    # actually present for the firm. A firm-year whose successor is missing gets
    # NULL, not 0: we do not know it was violation-free, we just cannot see it.
    yr = pd.to_numeric(p["year"], errors="coerce")
    p = p.assign(_yr=yr).sort_values(["match_tier", "gvkey", "_yr"])
    grp = p.groupby(["match_tier", "gvkey"])
    contiguous = grp["_yr"].shift(-1).eq(p["_yr"] + 1)
    for src, dst in [("any_violation", "any_violation_next"),
                     ("n_violations", "n_violations_next")]:
        lead = pd.to_numeric(grp[src].shift(-1), errors="coerce")
        p[dst] = lead.where(contiguous)
    p = p.drop(columns="_yr")
    filled = int(p["any_violation_next"].notna().sum())
    print(f"   next-year targets set on {filled:,} of {len(p):,} rows "
          f"({len(p) - filled:,} NULL: last observed year or a gap in coverage)")

    text_cols = {"tic", "conm", "cik", "sich", "naicsh", "sp_index_current", "gsector",
                 "gind", "naics", "naics2", "state", "ceo_name", "pe_ciq_status",
                 "pe_firm_names", "pe_deal_ids_fiscalyear", "pe_growth_ids_fiscalyear"}
    date_cols = {"datadate", "ipodate", "pe_window_start"}
    cols = {"match_tier": txt(p.match_tier, 12), "gvkey": txt(p.gvkey),
            "year": year_of(p.year)}
    for c in p.columns:
        if c in cols:
            continue
        cols[c] = (date(p[c], WIDE) if c in date_cols
                   else txt(p[c]) if c in text_cols else num(p[c]))
    # built in one shot: assigning 100+ columns one at a time fragments the frame
    return pd.concat(cols, axis=1)


def load_osha_inspection(sample):
    keep = ["activity_nr", "reporting_id", "estab_name", "site_address", "site_city",
            "site_state", "site_zip", "owner_type", "owner_code", "adv_notice", "safety_hlth",
            "sic_code", "naics_code", "insp_type", "insp_scope", "why_no_insp", "union_status",
            "safety_manuf", "safety_const", "safety_marit", "health_manuf", "health_const",
            "health_marit", "migrant", "mail_street", "mail_city", "mail_state", "mail_zip",
            "host_est_key", "nr_in_estab", "open_date", "open_year", "case_mod_date",
            "close_conf_date", "close_case_date"]
    for ch in pd.read_csv(OSHA / "osha_inspections.csv", dtype=str, usecols=keep,
                          chunksize=200_000):
        ch = sample.keep(ch, "activity_nr", "activity_nr")
        if ch.empty:
            continue
        out = pd.DataFrame({"activity_nr": integer(ch.activity_nr)})
        for c in ["reporting_id", "estab_name", "site_address", "site_city", "site_state",
                  "site_zip", "owner_type", "owner_code", "adv_notice", "safety_hlth",
                  "sic_code", "naics_code", "insp_type", "insp_scope", "why_no_insp",
                  "union_status", "safety_manuf", "safety_const", "safety_marit",
                  "health_manuf", "health_const", "health_marit", "migrant", "mail_street",
                  "mail_city", "mail_state", "mail_zip", "host_est_key"]:
            out[c] = txt(ch[c])
        out["naics2"] = first2(ch.naics_code)
        out["nr_in_estab"] = integer(ch.nr_in_estab)
        out["open_date"] = date(ch.open_date, DOL_EVENT)
        for c in ["case_mod_date", "close_conf_date", "close_case_date"]:
            out[c] = date(ch[c], DOL_AFTER)
        out["open_year"] = year_of(ch.open_year, DOL_EVENT)
        yield out


def load_osha_violation(sample):
    keep = ["activity_nr", "citation_id", "delete_flag", "standard", "viol_type",
            "issuance_date", "abate_date", "abate_complete", "current_penalty",
            "initial_penalty", "contest_date", "final_order_date", "nr_instances",
            "nr_exposed", "rec", "gravity", "fta_penalty", "hazsub1", "hazsub2"]
    for ch in pd.read_csv(OSHA / "osha_violations.csv", dtype=str, usecols=keep,
                          chunksize=200_000):
        ch = sample.keep(ch, "activity_nr", "activity_nr")
        if ch.empty:
            continue
        # citation_id stays TEXT: 2,842,946 of 2,844,172 have a leading zero and
        # 748,010 are not numeric at all.
        out = pd.DataFrame({
            "activity_nr": integer(ch.activity_nr), "citation_id": txt(ch.citation_id, 7),
            "delete_flag": txt(ch.delete_flag, 1), "standard": txt(ch.standard, 33),
            "viol_type": txt(ch.viol_type, 1),
            "issuance_date": date(ch.issuance_date, DOL_EVENT),   # nulls the 1996 row
            "abate_date": date(ch.abate_date, DOL_AFTER),
            "abate_complete": txt(ch.abate_complete, 1),
            "current_penalty": num(ch.current_penalty), "initial_penalty": num(ch.initial_penalty),
            "contest_date": date(ch.contest_date, DOL_AFTER),
            "final_order_date": date(ch.final_order_date, DOL_AFTER),
            "nr_instances": integer(ch.nr_instances), "nr_exposed": integer(ch.nr_exposed),
            "rec": txt(ch.rec, 7), "gravity": integer(ch.gravity),
            "fta_penalty": num(ch.fta_penalty), "hazsub1": txt(ch.hazsub1, 4),
            "hazsub2": txt(ch.hazsub2, 4),
        })
        yield out


def load_osha_accident(sample):
    a = pd.read_csv(OSHA / "osha_accidents.csv", dtype=str, low_memory=False)
    a = sample.keep(a, "summary_nr", "summary_nr")
    return pd.DataFrame({
        "summary_nr": integer(a.summary_nr), "report_id": txt(a.report_id, 7),
        "event_date": date(a.event_date, DOL_EVENT), "event_desc": txt(a.event_desc, 60),
        "event_keyword": txt(a.event_keyword, 700), "const_end_use": txt(a.const_end_use, 1),
        "build_stories": integer(a.build_stories), "nonbuild_ht": integer(a.nonbuild_ht),
        "project_cost": txt(a.project_cost, 1), "project_type": txt(a.project_type, 1),
        "sic_list": txt(a.sic_list, 20), "fatality": txt(a.fatality, 1),
    })


def load_osha_injury(sample):
    i = pd.read_csv(OSHA / "osha_accident_injuries.csv", dtype=str, low_memory=False)
    i = sample.keep(i, "summary_nr", "summary_nr")
    # A sampled database must still be referentially clean. 1,086 accidents are
    # linked to more than one inspection, so selecting injuries by summary_nr
    # alone drags in rows whose own activity_nr was never sampled -- 475 of
    # them, which is exactly what made the osha_injury -> osha_inspection
    # foreign key fail. activity_nr IS NULL is kept: those 33 rows are
    # legitimately parentless and the column is nullable for that reason.
    if sample.on:
        keep = i["activity_nr"].isna() | i["activity_nr"].isin(sample.activity_nr)
        dropped = int((~keep).sum())
        if dropped:
            print(f"   dropped {dropped:,} injury rows whose inspection is outside the sample")
        i = i[keep]
    out = pd.DataFrame({
        "summary_nr": integer(i.summary_nr), "rel_insp_nr": integer(i.rel_insp_nr),
        "injury_line_nr": integer(i.injury_line_nr), "activity_nr": integer(i.activity_nr),
        "age": integer(i.age), "sex": txt(i.sex, 1),
    })
    for c in ["nature_of_inj", "part_of_body", "src_of_injury", "event_type", "evn_factor",
              "hum_factor", "occ_code", "degree_of_inj", "task_assigned", "hazsub",
              "const_op", "const_op_cause", "fat_cause"]:
        out[c] = txt(i[c])
    out["degree_label"] = txt(i.degree_label, 16)
    out["fall_distance"] = integer(i.fall_distance)
    out["fall_ht"] = integer(i.fall_ht)
    out["event_date"] = date(i.event_date, DOL_EVENT)
    out["event_year"] = year_of(i.event_date.str.slice(0, 4), DOL_EVENT)
    return out


WHD_CORE = ["case_id", "trade_nm", "legal_name", "street_addr_1_txt", "cty_nm", "st_cd",
            "zip_cd", "naic_cd", "naics_code_description", "case_violtn_cnt", "cmp_assd",
            "ee_violtd_cnt", "bw_atp_amt", "ee_atp_cnt", "findings_start_date",
            "findings_end_date"]
WHD_BLOCKS = ["flsa_violtn_cnt", "flsa_repeat_violator", "flsa_bw_atp_amt", "flsa_ee_atp_cnt",
              "flsa_mw_bw_atp_amt", "flsa_ot_bw_atp_amt", "flsa_15a3_bw_atp_amt",
              "flsa_cmp_assd_amt", "flsa_cl_violtn_cnt", "flsa_cl_minor_cnt",
              "flsa_cl_cmp_assd_amt", "fmla_violtn_cnt", "fmla_bw_atp_amt", "fmla_ee_atp_cnt",
              "fmla_cmp_assd_amt", "dbra_violtn_cnt", "dbra_bw_atp_amt", "dbra_ee_atp_cnt",
              "mspa_violtn_cnt", "mspa_bw_atp_amt", "mspa_ee_atp_cnt", "mspa_cmp_assd_amt",
              "sca_violtn_cnt", "sca_bw_atp_amt", "sca_ee_atp_cnt", "cwhssa_violtn_cnt",
              "cwhssa_bw_amt", "cwhssa_ee_cnt"]
WHD_TEXT = {"flsa_repeat_violator"}
WHD_MONEY = {c for c in WHD_BLOCKS if c.endswith(("_amt", "_assd"))} | {"cmp_assd", "bw_atp_amt"}


def load_whd_case(sample):
    w = pd.read_csv(OSHA / "whd_enforcement.csv", dtype=str,
                    usecols=WHD_CORE + WHD_BLOCKS, low_memory=False)
    w = sample.keep(w, "case_id", "case_id")
    out = pd.DataFrame({
        "case_id": txt(w.case_id, 7), "trade_nm": txt(w.trade_nm, 70),
        "legal_name": txt(w.legal_name, 130), "street_addr_1_txt": txt(w.street_addr_1_txt, 70),
        "cty_nm": txt(w.cty_nm, 30), "st_cd": txt(w.st_cd, 2), "zip_cd": txt(w.zip_cd, 5),
        "naic_cd": txt(w.naic_cd, 6), "naics2": first2(w.naic_cd),
        "naics_code_description": txt(w.naics_code_description, 120),
        "case_violtn_cnt": integer(w.case_violtn_cnt), "cmp_assd": num(w.cmp_assd),
        "ee_violtd_cnt": integer(w.ee_violtd_cnt), "bw_atp_amt": num(w.bw_atp_amt),
        "ee_atp_cnt": integer(w.ee_atp_cnt),
        # WIDE on purpose: 13,952 cases start before 2009 and end in 2010+
        "findings_start_date": date(w.findings_start_date, WIDE),
        "findings_end_date": date(w.findings_end_date, DOL_EVENT),   # nulls year 3021
        "case_year": year_of(w.findings_end_date.str.slice(0, 4), DOL_EVENT),
    })
    for c in WHD_BLOCKS:
        out[c] = txt(w[c], 2) if c in WHD_TEXT else (num(w[c]) if c in WHD_MONEY else integer(w[c]))
    return out


def load_inspection_match(sample):
    m = pd.read_csv(MATCHED / "osha_inspections_matched.csv", dtype=str, low_memory=False)
    m = sample.keep(m, "activity_nr", "activity_nr")
    return pd.DataFrame({
        "activity_nr": integer(m.activity_nr), "gvkey": txt(m.gvkey),
        "confidence": txt(m.confidence, 6), "match_rule": txt(m.match_rule, 24),
        "name_used": txt(m.name_used, 8), "matched_name": txt(m.matched_name, 120),
        "open_year": year_of(m.open_year, DOL_EVENT),
    })


def load_whd_match(sample):
    m = pd.read_csv(MATCHED / "whd_cases_matched.csv", dtype=str, low_memory=False,
                    usecols=["case_id", "gvkey", "confidence", "match_rule", "name_used",
                             "matched_name", "case_year"])
    m = sample.keep(m, "case_id", "case_id")
    return pd.DataFrame({
        "case_id": txt(m.case_id, 7), "gvkey": txt(m.gvkey),
        "confidence": txt(m.confidence, 6), "match_rule": txt(m.match_rule, 24),
        "name_used": txt(m.name_used, 8), "matched_name": txt(m.matched_name, 120),
        "case_year": year_of(m.case_year, DOL_EVENT),
    })


def load_match_check():
    """The 400 answered rows from docs/match_handcheck.xlsx.

    NOTE: the 400-row sample itself cannot be redrawn -- no script in the
    project draws it (see README). This loads the workbook as it stands.
    """
    xl = DOCS / "match_handcheck.xlsx"
    frames = []
    for sheet in ["1-100", "101-200", "201-300", "301-400"]:
        d = pd.read_excel(xl, sheet_name=sheet, dtype=str)
        d = d[d.iloc[:, 0].notna()].copy()
        d.columns = ["row_no", "estab_name", "site_city", "site_state", "naics_code",
                     "firm_name", "matched_name", "n_inspections", "search", "answer",
                     "note", "confidence", "match_rule"][:len(d.columns)]
        d["checker_sheet"] = sheet
        frames.append(d)
    d = pd.concat(frames, ignore_index=True)
    return pd.DataFrame({
        "checker_sheet": txt(d.checker_sheet, 12), "row_no": integer(d.row_no),
        "estab_name": txt(d.estab_name, 213), "site_city": txt(d.site_city, 30),
        "site_state": txt(d.site_state, 2), "naics_code": txt(d.naics_code, 6),
        "firm_name": txt(d.firm_name, 60), "matched_name": txt(d.matched_name, 213),
        "n_inspections": integer(d.n_inspections), "answer": txt(d.answer, 8),
        "note": txt(d.note, 500), "confidence": txt(d.confidence, 6),
        "match_rule": txt(d.match_rule, 24),
    })


# ---------------------------------------------------------------------------
# table registry: load order respects the foreign keys
# ---------------------------------------------------------------------------
def registry(sample):
    return [
        ("firm", lambda: load_firm()),
        ("financials", lambda: load_financials()),
        ("ceo_year", lambda: load_ceo_year()),
        ("pay_ratio", lambda: load_pay_ratio()),
        ("esg_score", lambda: load_esg_score()),
        ("board_year", lambda: load_board_year()),
        ("pe_snapshot", lambda: load_pe_snapshot()),
        ("pe_deal", lambda: load_pe_deal()),
        ("pe_deal_firm", lambda: load_pe_deal_firm()),
        ("osha_inspection", lambda: load_osha_inspection(sample)),
        ("osha_violation", lambda: load_osha_violation(sample)),
        ("osha_accident", lambda: load_osha_accident(sample)),
        ("osha_injury", lambda: load_osha_injury(sample)),
        ("whd_case", lambda: load_whd_case(sample)),
        ("inspection_match", lambda: load_inspection_match(sample)),
        ("whd_match", lambda: load_whd_match(sample)),
        ("match_check", lambda: load_match_check()),
        ("firm_year_panel", lambda: load_firm_year_panel()),
    ]
    # Not loaded here: pay_ratio_check, the team's override table, which starts
    # empty by design.


# ---------------------------------------------------------------------------
# database side
# ---------------------------------------------------------------------------
DROP_ORDER = ["firm_year_panel", "pe_deal_firm", "whd_match", "inspection_match",
              "match_check", "osha_injury", "osha_accident", "osha_violation",
              "osha_inspection", "whd_case", "pe_deal", "pe_snapshot", "board_year",
              "esg_score", "pay_ratio_check", "pay_ratio", "ceo_year", "financials", "firm"]
VIEWS = ["v_firm_profile", "v_benchmark", "v_match_accuracy",
         "v_osha_firm_year_high_medium", "v_osha_firm_year_high", "v_osha_firm_year"]


def recreate(conn, engine, no_fk):
    sql = SCHEMA.read_text()
    stmts = dbconfig.statements(sql)
    with conn.cursor() as cur:
        print("dropping existing objects")
        for v in VIEWS:
            cur.execute(f"DROP VIEW IF EXISTS {v}")
        cur.execute("SET FOREIGN_KEY_CHECKS = 0")
        for t in DROP_ORDER:
            cur.execute(f"DROP TABLE IF EXISTS {t}")
        cur.execute("SET FOREIGN_KEY_CHECKS = 1")
        made = {"CREATE TABLE": 0, "CREATE OR REPLACE VIEW": 0}
        for st in stmts:
            head = st.split("(")[0].strip().upper()
            if head.startswith("ALTER TABLE"):
                continue            # foreign keys come after the data
            cur.execute(st)
            for k in made:
                if st.upper().startswith(k):
                    made[k] += 1
        print(f"created {made['CREATE TABLE']} tables, "
              f"{made['CREATE OR REPLACE VIEW']} views")
    conn.commit()
    return [s for s in stmts if s.upper().startswith("ALTER TABLE")]


def add_foreign_keys(conn, alters, engine):
    ok = failed = 0
    with conn.cursor() as cur:
        for st in alters:
            try:
                cur.execute(st)
                ok += 1
            except Exception as e:
                failed += 1
                name = re.search(r"CONSTRAINT (\w+)", st)
                print(f"   FK skipped ({name.group(1) if name else '?'}): "
                      f"{str(e).splitlines()[0][:120]}")
    conn.commit()
    print(f"foreign keys: {ok} applied, {failed} skipped")
    if failed:
        print("   validate_db.py checks orphans by anti-join regardless")


def create_team_user(conn, env, database):
    """Create the read-only account the team connects with.

    Maya, Lynda and Tommy get SELECT and SHOW VIEW on this one database and
    nothing else -- no INSERT, UPDATE, DELETE, DDL, and no access to any other
    schema. The admin credentials stay with Sam. validate_db.py --check-ro
    proves the account really cannot write.

    On TiDB Cloud Starter, SQL user names carry the cluster prefix
    ('<prefix>.team_ro'); set DB_RO_USER to whatever form your cluster wants and
    this uses it verbatim.
    """
    user = env.get("DB_RO_USER", "").strip()
    pw = env.get("DB_RO_PASSWORD", "").strip()
    if not user or not pw:
        raise SystemExit("--create-team-user needs DB_RO_USER and DB_RO_PASSWORD in .env")
    with conn.cursor() as cur:
        cur.execute("CREATE USER IF NOT EXISTS %s@'%%' IDENTIFIED BY %s", (user, pw))
        # the grant is scoped to this database only, and is read-only
        cur.execute(f"GRANT SELECT, SHOW VIEW ON `{database}`.* TO %s@'%%'", (user,))
        try:
            cur.execute("FLUSH PRIVILEGES")
        except Exception:
            pass          # not required on TiDB; harmless where unsupported
        cur.execute("SHOW GRANTS FOR %s@'%%'", (user,))
        grants = [r[0] for r in cur.fetchall()]
    conn.commit()
    print(f"read-only user `{user}` ready on `{database}`:")
    for g in grants:
        print(f"   {g}")
    risky = [g for g in grants
             if re.search(r"\b(INSERT|UPDATE|DELETE|CREATE|DROP|ALTER|ALL PRIVILEGES)\b", g, re.I)
             and "USAGE" not in g.upper()]
    if risky:
        print("   !! this account has write privileges -- investigate before sharing it")
    return grants


def insert(link, table, df, cols, batch, progress_every=250_000):
    """Insert one DataFrame, COMMITTING EACH BATCH through a reconnecting link.

    One transaction per batch, not one per table. Accumulating a whole table
    into a single transaction died on the real load: TiDB caps a transaction at
    roughly 100 MiB and killed the 1,373,371-row osha_inspection commit with
    error 8176, "exceeding the allowed memory limit for the tidb-server
    instance". A 5,000-row batch is about 1 MiB, comfortably inside it.

    Batches go through dbconfig.Reconnecting, which is what restore_db.py uses:
    TiDB Serverless drops a long-running socket now and then -- it killed a
    restore at 705,000 rows of osha_inspection -- and a 30-minute load should
    not die because one batch lost its connection. The link retries the batch
    after reconnecting, replays any session setting, and treats a duplicate-key
    error on a retry as proof the batch had already landed before the socket
    went. It never swallows the original error: after the last attempt the real
    exception is raised.

    The cost of per-batch commits is that a mid-table failure leaves the table
    partly filled, so a run that fails for any other reason has to be restarted
    with --recreate rather than resumed. That is the right trade: the
    alternative does not complete at all.

    build_db sets no session variable that has to survive a reconnect. Foreign
    keys do not exist during the load -- recreate() skips the ALTER statements
    and add_foreign_keys() runs afterwards -- so there is nothing to replay and
    link.on_reconnect stays None.
    """
    use = [c for c in cols if c in df.columns]
    placeholders = ", ".join(["%s"] * len(use))
    sql = f"INSERT INTO {table} ({', '.join(use)}) VALUES ({placeholders})"
    rows = [tuple(None if (v is pd.NA or v is None or
                           (isinstance(v, float) and v != v)) else v for v in r)
            for r in df[use].itertuples(index=False, name=None)]
    n = last = 0
    for i in range(0, len(rows), batch):
        chunk = rows[i:i + batch]
        n += link.batch(sql, chunk, label=f"{table} near row {n:,}")
        if n - last >= progress_every:
            last = n
            print(f"      {n:,} rows", flush=True)
    return n


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", help="name in .env: test, cloud, local, ...")
    ap.add_argument("--dry-run", action="store_true",
                    help="run every extract and transform, touch no database")
    ap.add_argument("--sample", type=int, metavar="N",
                    help="keep all matched records plus N unmatched inspections/cases")
    ap.add_argument("--recreate", action="store_true", help="drop and recreate every object")
    ap.add_argument("--no-fk", action="store_true", help="skip the foreign keys")
    ap.add_argument("--batch", type=int, default=5000, help="rows per INSERT (default 5000)")
    ap.add_argument("--only", help="comma-separated list of tables to load")
    ap.add_argument("--create-team-user", action="store_true",
                    help="create the read-only team_ro account from DB_RO_* in .env")
    args = ap.parse_args()

    if not args.dry_run and not args.target:
        ap.error("give --target NAME, or --dry-run to test the ETL with no database")

    schema_text = SCHEMA.read_text()
    cols_by_table = schema_columns(schema_text)
    keys_by_table = schema_keys(schema_text)
    print(f"schema.sql: {len(cols_by_table)} tables\n")

    sample = Sample(args.sample)
    if sample.on:
        print("preparing the sample")
        ma = set(pd.read_csv(MATCHED / "osha_inspections_matched.csv", dtype=str,
                             usecols=["activity_nr"])["activity_nr"])
        mc = set(pd.read_csv(MATCHED / "whd_cases_matched.csv", dtype=str,
                             usecols=["case_id"])["case_id"])
        sample.prepare(ma, mc)
        print()

    conn = engine = alters = link = None
    if not args.dry_run:
        env = dbconfig.load_env()
        link = dbconfig.Reconnecting(args.target, env)
        conn, engine = link.conn, link.engine
        print()
        if args.create_team_user:
            create_team_user(conn, env, dbconfig.settings(args.target, env)["database"])
            print()
        if args.recreate:
            alters = recreate(conn, engine, args.no_fk)
            print()
        else:
            alters = []

    wanted = set(args.only.split(",")) if args.only else None
    t0 = time.time()
    summary = []
    for name, loader in registry(sample):
        if wanted and name not in wanted:
            continue
        cols = cols_by_table[name]
        start = time.time()
        print(f"[{name}]")
        total = 0
        produced = set()
        # dry run only: during a real load the database enforces the key itself
        pk = keys_by_table.get(name, []) if args.dry_run else []
        seen_keys = set() if pk else None
        dup_keys = null_keys = 0
        nulls = {} if args.dry_run else None
        result = loader()
        chunks = result if hasattr(result, "__next__") else [result]
        for df in chunks:
            if df.isna().all(axis=1).any():
                raise SystemExit(f"{name}: all-NULL row(s) produced -- index alignment bug")
            produced |= set(df.columns)
            if nulls is not None:
                for c in df.columns:
                    nn, tot = nulls.get(c, (0, 0))
                    nulls[c] = (nn + int(df[c].isna().sum()), tot + len(df))
            unknown = produced - set(cols)
            if unknown:
                raise SystemExit(f"{name}: columns not in schema.sql: {sorted(unknown)}")
            # Check offline exactly what the database will enforce: the primary
            # key must be present and unique. A duplicate or a NULL here would
            # otherwise surface as a failed INSERT part-way through a load.
            if pk and all(c in df.columns for c in pk):
                kv = df[pk]
                null_keys += int(kv.isna().any(axis=1).sum())
                for row in kv.itertuples(index=False, name=None):
                    if row in seen_keys:
                        dup_keys += 1
                    seen_keys.add(row)
            total += len(df) if args.dry_run else insert(link, name, df, cols, args.batch)
        unfilled = [c for c in cols if c not in produced]
        print(f"   {total:,} rows, {len(produced)}/{len(cols)} columns filled"
              + (f", left NULL: {', '.join(unfilled)}" if unfilled else "")
              + f"   [{time.time() - start:.0f}s]")
        # A column that is 100% NULL is almost always a transform that silently
        # failed, not real data. An all-NaT date column once emptied every
        # PE-by-year flag without changing a single row count.
        if args.dry_run and nulls:
            dead = [c for c, (nn, tot) in nulls.items() if tot and nn == tot]
            thin = [(c, nn / tot) for c, (nn, tot) in nulls.items()
                    if tot and 0 < (tot - nn) / tot < 0.02 and c not in dead]
            if dead:
                print(f"   !! 100% NULL, check the transform: {', '.join(sorted(dead))}")
            for c, _ in sorted(thin):
                print(f"   .  {c} is {100 * (1 - nulls[c][0] / nulls[c][1]):.1f}% filled")
        if pk:
            if dup_keys or null_keys:
                raise SystemExit(
                    f"   {name}: PRIMARY KEY ({', '.join(pk)}) would be rejected -- "
                    f"{dup_keys:,} duplicate, {null_keys:,} NULL. Fix before loading.")
            print(f"   key ok: {', '.join(pk)} unique and non-null across {total:,} rows")
        summary.append((name, total))

    if not args.dry_run and alters and not args.no_fk:
        print()
        # link.conn, not the handle captured before the load: a reconnect
        # mid-load replaces the underlying connection and the old one is dead.
        add_foreign_keys(link.conn, alters, engine)

    print("\n" + "=" * 52)
    print(f"{'table':24s} {'rows':>14s}")
    print("-" * 52)
    for name, n in summary:
        print(f"{name:24s} {n:>14,}")
    print("-" * 52)
    print(f"{'TOTAL':24s} {sum(n for _, n in summary):>14,}")
    print("=" * 52)
    mode = "DRY RUN (no database written)" if args.dry_run else f"--target {args.target}"
    print(f"{mode}   {time.time() - t0:.0f}s")
    if link:
        link.close()


if __name__ == "__main__":
    main()
