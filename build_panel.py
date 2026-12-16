"""
DS Capstone: build ONE firm-year dataset for statistics and modeling

One row per firm (gvkey) per fiscal year, 2010 onward, starting from Compustat.
Everything else is attached to that backbone.

RUN (from the DS_Capstone folder)
    .venv/bin/python build_panel.py

READS
    data/wrds/compustat_funda.csv, compustat_company.csv, sp1500_universe.csv
    data/wrds/execucomp_anncomp.csv
    data/wrds/esg_scores.csv
    data/wrds/boardex_link.csv, boardex_org_summary.csv
    data/matched/osha_inspections_matched.csv, osha_violations_matched.csv,
      osha_injuries_matched.csv, whd_cases_matched.csv   (aggregated at --tier)
    CEO_Pay_Ratio_CAM-*.zip                 (Tommy's file, read without unzipping)
    data/SPGlobal_Export_*.xlsx             (Capital IQ ownership export)

READS ALSO (high build only)
    docs/pe_flag_inputs.csv                 which PE deals set the by-year flags

WRITES
    data/firm_year_panel.csv     THE MASTER -- only with --write-team-csv, and
                                 only for the high tier
    data/panel/panel_codebook.csv   every column: source, meaning, share filled
    data/panel/panel_coverage.csv   share filled in, by year, key variables
  a plain run instead stages the panel at
    data/panel/firm_year_panel_high.csv
  and --tier high_medium (the retired basis) writes suffixed files only

YEAR
    `year` is the Compustat fiscal year (fyear). OSHA and wage cases are counted
    by the calendar year the inspection opened and attached to the same number.
    For the 77% of firms whose fiscal year ends in December these are identical.
    `fye_december` = 0 marks the rest, so results can be checked without them.

PE (private equity)
    Capital IQ gives CURRENT ownership only, no deal dates, so every PE column is
    a firm-level flag repeated in each year. Only firms in the index today are in
    the export: PE columns are blank (not 0) for everyone else.
    "Sponsor-backed" in Capital IQ includes ordinary asset managers, so the main
    flag instead requires a known buyout / growth firm (PE_FIRMS below; edit it
    after talking to Prof. Carter).
"""

import re
import sys
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

# ---------------------------------------------------------------------------
# Command line
#   .venv/bin/python build_panel.py                       HIGH, to a staging copy
#   .venv/bin/python build_panel.py --write-team-csv      HIGH, to the master
#   .venv/bin/python build_panel.py --tier high_medium    the retired basis
#
# A bare path argument still sets the project folder, as before.
#
# THE MASTER PANEL is data/firm_year_panel.csv: the HIGH build, 115 columns,
# switched over on 2026-11-15. High is the default tier everywhere now, because
# it is the only tier that clears the 90% accuracy bar in the 400-row
# hand-check (90.6%, against 65.6% for medium).
#
# SAFETY, unchanged in spirit: a plain run does NOT write the master. It lands
# in data/panel/firm_year_panel_high.csv so the result can be diffed first.
# --write-team-csv is the only way to write data/firm_year_panel.csv, and it is
# refused for any tier but `high` -- the retired high+medium basis is still
# buildable, but it can never again be installed as the master.
# ---------------------------------------------------------------------------
TIERS = {"high": ["high"], "high_medium": ["high", "medium"]}
MASTER_TIER = "high"

_argv = sys.argv[1:]
TIER = MASTER_TIER
if "--tier" in _argv:
    _i = _argv.index("--tier")
    if _i + 1 >= len(_argv):
        raise SystemExit("--tier needs a value: " + ", ".join(TIERS))
    TIER = _argv[_i + 1]
    del _argv[_i:_i + 2]
if TIER not in TIERS:
    raise SystemExit(f"--tier must be one of {', '.join(TIERS)}, got {TIER!r}")
KEEP = TIERS[TIER]

WRITE_TEAM_CSV = "--write-team-csv" in _argv
if WRITE_TEAM_CSV:
    _argv.remove("--write-team-csv")
    if TIER != MASTER_TIER:
        raise SystemExit(f"--write-team-csv is only allowed with --tier {MASTER_TIER}: "
                         f"data/firm_year_panel.csv is the {MASTER_TIER} build. The "
                         f"high+medium basis was retired on 2026-11-15 and lives in "
                         f"data/archive/.")

_path = [a for a in _argv if not a.startswith("-")]
HERE = Path(_path[0]).resolve() if _path else Path(__file__).resolve().parent
DATA = HERE / "data"
WRDS = DATA / "wrds"
MATCHED = DATA / "matched"
OUT = DATA / "panel"
TEAM_CSV = DATA / "firm_year_panel.csv"             # the master
if TIER == MASTER_TIER:
    # the master tier's codebook and coverage carry no suffix: they describe the
    # master, and there is only one of each
    PANEL_CSV = TEAM_CSV if WRITE_TEAM_CSV else OUT / f"firm_year_panel_{TIER}.csv"
    CODEBOOK = OUT / "panel_codebook.csv"
    COVERAGE = OUT / "panel_coverage.csv"
else:
    PANEL_CSV = OUT / f"firm_year_panel_{TIER}.csv"
    CODEBOOK = OUT / f"panel_codebook_{TIER}.csv"
    COVERAGE = OUT / f"panel_coverage_{TIER}.csv"
START_YEAR = 2010

# Known buyout / growth equity firms. Activists (Elliott, Starboard) and credit
# shops are left out on purpose. Matching is on the investor names in Capital IQ.
PE_FIRMS = [
    "Blackstone", "KKR", "Kohlberg Kravis", "Carlyle", "Apollo Global", "Apollo Management",
    "TPG", "Bain Capital", "Warburg Pincus", "Advent International", "Hellman & Friedman",
    "Silver Lake", "Thoma Bravo", "Vista Equity", "Leonard Green", "Clayton, Dubilier",
    "CD&R", "Cerberus", "Sycamore Partners", "Platinum Equity", "Onex", "Ares Management",
    "EQT", "CVC", "Permira", "Apax", "Providence Equity", "Madison Dearborn", "GTCR",
    "Berkshire Partners", "Thomas H. Lee", "THL", "Golden Gate Capital", "Francisco Partners",
    "Insight Partners", "Insight Venture", "General Atlantic", "Summit Partners",
    "TA Associates", "Vestar", "American Securities", "Lone Star Funds", "Sun Capital",
    "Welsh, Carson", "Freeman Spogli", "Kelso", "Riverstone", "EnCap", "First Reserve",
    "Quantum Energy", "NGP", "Veritas Capital", "Stone Point", "Genstar", "AEA Investors",
    "Charlesbank", "Audax", "Partners Group", "Cinven", "BC Partners", "Searchlight",
    "Littlejohn", "Wind Point", "Kohlberg & Company", "HGGC", "SunTx", "EagleTree",
]
PE_RE = re.compile(r"\b(" + "|".join(re.escape(f) for f in PE_FIRMS) + r")\b")

codebook = []   # (column, source, meaning)


def note(source, cols):
    for c, meaning in cols.items():
        codebook.append({"column": c, "source": source, "meaning": meaning})


def fyear_of(dates):
    """Compustat rule: fiscal years ending Jan-May belong to the prior year."""
    d = pd.to_datetime(dates, errors="coerce")
    return (d.dt.year - (d.dt.month <= 5).astype(int)).astype("Int64")


# ----------------------------------------------------------------------------
# 1. Backbone: Compustat firm-years
# ----------------------------------------------------------------------------
print("[1] Compustat backbone")
f = pd.read_csv(WRDS / "compustat_funda.csv", dtype={"gvkey": str, "cik": str, "sich": str, "naicsh": str})
f = f[f["fyear"].notna() & (f["fyear"] >= START_YEAR)].copy()
f["year"] = f["fyear"].astype(int)
f = (f.sort_values(["gvkey", "year", "datadate"])
      .drop_duplicates(["gvkey", "year"], keep="last")
      .drop(columns="fyear"))
f["fye_month"] = pd.to_datetime(f["datadate"]).dt.month
f["fye_december"] = (f["fye_month"] == 12).astype(int)

u = pd.read_csv(WRDS / "sp1500_universe.csv", dtype=str)
c = pd.read_csv(WRDS / "compustat_company.csv", dtype=str)
firm = (u[["gvkey", "sp_index_current", "in_sp1500_current", "ciq_companyid"]]
        .merge(c[["gvkey", "gsector", "gind", "naics", "state", "ipodate"]], on="gvkey", how="left"))
firm["in_sp1500_current"] = pd.to_numeric(firm["in_sp1500_current"]).fillna(0).astype(int)
firm["naics2"] = firm["naics"].str[:2]
p = f.merge(firm, on="gvkey", how="left")
p["cik_int"] = pd.to_numeric(p["cik"], errors="coerce").astype("Int64")
print(f"   {len(p):,} firm-years, {p.gvkey.nunique():,} firms, {p.year.min()}-{p.year.max()}")

note("Compustat", {
    "gvkey": "Compustat firm ID (the key for everything)", "year": "fiscal year (Compustat fyear)",
    "datadate": "fiscal year end date", "fye_month": "month the fiscal year ends",
    "fye_december": "1 if fiscal year ends in December (OSHA years line up exactly)",
    "tic": "ticker", "conm": "company name", "cik": "SEC ID", "sich": "historical SIC", "naicsh": "historical NAICS",
    "at": "total assets ($M)", "sale": "sales ($M)", "revt": "revenue ($M)", "ni": "net income ($M)",
    "ib": "income before extraordinary items ($M)", "oibdp": "operating income before depreciation ($M)",
    "oiadp": "operating income after depreciation ($M)", "capx": "capital expenditures ($M)",
    "ppent": "net property, plant & equipment ($M)", "xsga": "SG&A expense ($M)", "xrd": "R&D expense ($M)",
    "xlr": "labor and related expense ($M, often blank)", "emp": "employees (thousands)",
    "ceq": "common equity ($M)", "lt": "total liabilities ($M)", "dltt": "long-term debt ($M)",
    "dlc": "debt in current liabilities ($M)", "che": "cash ($M)", "act": "current assets ($M)",
    "lct": "current liabilities ($M)", "prcc_f": "share price at year end", "csho": "shares outstanding (M)",
    "roa": "net income / assets", "capx_to_assets": "capex / assets", "leverage": "total liabilities / assets",
    "sp_index_current": "S&P index today (500/400/600), blank if not in it now",
    "in_sp1500_current": "1 if in the S&P 1500 today", "ciq_companyid": "Capital IQ company ID",
    "gsector": "GICS sector", "gind": "GICS industry", "naics": "NAICS (current)", "naics2": "NAICS 2-digit sector",
    "state": "HQ state", "ipodate": "IPO date",
})

# ----------------------------------------------------------------------------
# 2. OSHA + wage & hour (already matched to gvkey and summed by year)
# ----------------------------------------------------------------------------
print(f"[2] OSHA / wage & hour  (tier: {' + '.join(KEEP)})")


def osha_firm_year(keep):
    """Counts and penalties per firm-year at the given confidence tiers.

    This is the aggregation osha_match.py performs for data/matched/
    osha_firm_year.csv, lifted here so the tier is a parameter instead of a
    constant. Verified: with keep = ['high','medium'] it reproduces
    osha_firm_year.csv exactly -- 16,773 rows, all 18 columns identical.

    Counts follow osha_match.py: inspections and their citations by the
    inspection's open_year, injured workers by event_year, wage cases by
    case_year. Withdrawn citations (delete_flag = 'X') were already dropped
    when the matched files were written.
    """
    ins = pd.read_csv(MATCHED / "osha_inspections_matched.csv", dtype=str, low_memory=False)
    use = ins[ins["confidence"].isin(keep)]
    fy = (use.groupby(["gvkey", "open_year"]).size().rename("n_inspections")
             .reset_index().rename(columns={"open_year": "year"}))

    viol = pd.read_csv(MATCHED / "osha_violations_matched.csv", dtype=str, low_memory=False)
    v = viol[viol["confidence"].isin(keep)].copy()
    v["year"] = v["open_year"]
    for c in ["current_penalty", "initial_penalty"]:
        v[c] = pd.to_numeric(v[c], errors="coerce")
    vt = v.groupby(["gvkey", "year"]).agg(n_violations=("citation_id", "size"),
                                          initial_penalty=("initial_penalty", "sum"),
                                          current_penalty=("current_penalty", "sum")).reset_index()
    by_type = (v.assign(t="viol_type_" + v["viol_type"].fillna("NA"))
                .pivot_table(index=["gvkey", "year"], columns="t", values="citation_id",
                             aggfunc="size", fill_value=0).reset_index())
    fy = fy.merge(vt, how="outer").merge(by_type, how="left")

    inj = pd.read_csv(MATCHED / "osha_injuries_matched.csv", dtype=str, low_memory=False)
    i = inj[inj["confidence"].isin(keep)]
    it = i.groupby(["gvkey", "event_year"]).agg(
        n_injured_workers=("summary_nr", "size"),
        n_fatalities=("degree_label", lambda s: (s == "fatality").sum())
    ).reset_index().rename(columns={"event_year": "year"})
    fy = fy.merge(it, how="outer")

    wm = pd.read_csv(MATCHED / "whd_cases_matched.csv", dtype=str, low_memory=False)
    w = wm[wm["confidence"].isin(keep)].copy()
    for c in ["bw_atp_amt", "cmp_assd", "case_violtn_cnt"]:
        w[c] = pd.to_numeric(w[c], errors="coerce")
    wt = w.groupby(["gvkey", "case_year"]).agg(n_wage_cases=("case_id", "size"),
                                               wage_violations=("case_violtn_cnt", "sum"),
                                               back_wages=("bw_atp_amt", "sum"),
                                               wage_penalties=("cmp_assd", "sum")
                                               ).reset_index().rename(columns={"case_year": "year"})
    fy = fy.merge(wt, how="outer")
    num = [c for c in fy.columns if c not in ("gvkey", "year")]
    fy[num] = fy[num].fillna(0)
    return fy.sort_values(["gvkey", "year"]).reset_index(drop=True)


o = osha_firm_year(KEEP)
o["year"] = o["year"].astype(int)
print(f"   {len(o):,} firm-years with a record, {o.gvkey.nunique():,} firms")
osha_cols = [x for x in o.columns if x not in ("gvkey", "year")]
p = p.merge(o, on=["gvkey", "year"], how="left")
p["osha_matched_firm"] = p["gvkey"].isin(o["gvkey"]).astype(int)
p[osha_cols] = p[osha_cols].fillna(0)
p["any_inspection"] = (p["n_inspections"] > 0).astype(int)
p["any_violation"] = (p["n_violations"] > 0).astype(int)
p["any_wage_case"] = (p["n_wage_cases"] > 0).astype(int)
p["violations_per_1k_emp"] = p["n_violations"] / p["emp"].where(p["emp"] > 0)
lost = len(o) - o.merge(p[["gvkey", "year"]], on=["gvkey", "year"]).shape[0]
print(f"   firm-years with an inspection: {p.any_inspection.mean():.1%}   "
      f"OSHA rows with no Compustat year (dropped): {lost:,}")
note(f"OSHA / WHD (osha_match.py, {' + '.join(KEEP)} matches; 0 = none found)", {
    "n_inspections": "OSHA inspections opened in the year", "n_violations": "OSHA citations",
    "initial_penalty": "penalties as first proposed ($)", "current_penalty": "penalties after settlement ($)",
    "viol_type_S": "serious citations", "viol_type_W": "willful citations", "viol_type_R": "repeat citations",
    "viol_type_O": "other-than-serious citations", "viol_type_U": "unclassified citations",
    "viol_type_P": "posting / paperwork citations",
    "n_injured_workers": "workers injured in accidents OSHA investigated", "n_fatalities": "of which killed",
    "n_wage_cases": "Wage & Hour cases closed", "wage_violations": "wage violations found",
    "back_wages": "back wages owed ($)", "wage_penalties": "civil money penalties ($)",
    "osha_matched_firm": "1 if the firm matched to OSHA/WHD in any year (0 = never seen, zeros less informative)",
    "any_inspection": "1 if any OSHA inspection", "any_violation": "1 if any OSHA citation",
    "any_wage_case": "1 if any Wage & Hour case", "violations_per_1k_emp": "citations per 1,000 employees",
})

# ----------------------------------------------------------------------------
# 3. CEO pay ratio (Wang & Wang, SEC proxies, 2017+), joined on CIK
# ----------------------------------------------------------------------------
print("[3] CEO pay ratio")
zips = sorted(HERE.glob("CEO_Pay_Ratio_CAM*.zip"))
with zipfile.ZipFile(zips[-1]) as z:
    member = next(m for m in z.namelist() if m.endswith("ceo_pay_ratio_data_final.csv"))
    pr = pd.read_csv(z.open(member))
pr = (pr.rename(columns={"Fiscal_Year": "year", "Pay_Ratio": "pay_ratio", "PEO_Total": "pr_ceo_total_pay",
                         "Median_Pay": "pr_median_worker_pay", "Is_Close": "pay_ratio_checks_out"})
        .assign(cik_int=lambda d: d["CIK"].astype("Int64"))
        .sort_values("Fdate").drop_duplicates(["cik_int", "year"], keep="last"))
pr["pay_ratio_checks_out"] = pr["pay_ratio_checks_out"].astype(str).str.lower().eq("true").astype(int)
p = p.merge(pr[["cik_int", "year", "pay_ratio", "pr_ceo_total_pay", "pr_median_worker_pay", "pay_ratio_checks_out"]],
            on=["cik_int", "year"], how="left")
p["log_pay_ratio"] = np.log(p["pay_ratio"].where(p["pay_ratio"] > 0))
print(f"   filled for {p.loc[p.year >= 2017, 'pay_ratio'].notna().mean():.1%} of 2017+ firm-years")
note("CEO pay ratio (Wang & Wang 2026, from SEC proxies; starts 2017)", {
    "pay_ratio": "CEO pay / median worker pay, as disclosed", "log_pay_ratio": "natural log of pay_ratio",
    "pr_ceo_total_pay": "CEO total pay used for the ratio ($)", "pr_median_worker_pay": "median worker pay ($)",
    "pay_ratio_checks_out": "1 if the disclosed ratio matches CEO pay / median pay (extraction check)",
})

# ----------------------------------------------------------------------------
# 4. ExecuComp: the CEO
# ----------------------------------------------------------------------------
print("[4] ExecuComp CEO")
ex_cols = ["gvkey", "year", "ceoann", "exec_fullname", "tdc1", "salary", "bonus", "stock_awards",
           "option_awards", "age", "gender", "shrown_tot_pct", "becameceo"]
ex = pd.read_csv(WRDS / "execucomp_anncomp.csv", dtype={"gvkey": str}, usecols=ex_cols)
ex = ex[ex["ceoann"] == "CEO"].dropna(subset=["year"])
ex["year"] = ex["year"].astype(int)
ex = ex.sort_values("tdc1").drop_duplicates(["gvkey", "year"], keep="last")   # 2 CEOs: keep higher paid
ex["ceo_tenure"] = ex["year"] - pd.to_datetime(ex["becameceo"], errors="coerce").dt.year
ex["ceo_female"] = (ex["gender"] == "FEMALE").astype(int)
ex = ex.rename(columns={"exec_fullname": "ceo_name", "tdc1": "ceo_total_pay", "salary": "ceo_salary",
                        "bonus": "ceo_bonus", "stock_awards": "ceo_stock_awards",
                        "option_awards": "ceo_option_awards", "age": "ceo_age", "shrown_tot_pct": "ceo_own_pct"})
keep = ["ceo_name", "ceo_total_pay", "ceo_salary", "ceo_bonus", "ceo_stock_awards", "ceo_option_awards",
        "ceo_age", "ceo_female", "ceo_tenure", "ceo_own_pct"]
p = p.merge(ex[["gvkey", "year"] + keep], on=["gvkey", "year"], how="left")
print(f"   filled for {p.ceo_total_pay.notna().mean():.1%} of firm-years")
note("ExecuComp", {
    "ceo_name": "CEO name", "ceo_total_pay": "CEO total pay, TDC1 ($000)", "ceo_salary": "salary ($000)",
    "ceo_bonus": "bonus ($000)", "ceo_stock_awards": "stock awards ($000)", "ceo_option_awards": "option awards ($000)",
    "ceo_age": "CEO age", "ceo_female": "1 if CEO is female", "ceo_tenure": "years as CEO",
    "ceo_own_pct": "% of shares the CEO owns",
})

# ----------------------------------------------------------------------------
# 5. S&P Global ESG scores (latest version of each score; company-reported
#    "Raw" preferred, S&P "Modeled" estimate otherwise)
# ----------------------------------------------------------------------------
print("[5] ESG")
ASPECT = {"S&P Global ESG Score": "esg_total", "Environmental Dimension": "esg_environmental",
          "Social Dimension": "esg_social", "Economic Governance Dimension": "esg_governance",
          "Corporate Governance": "esg_corp_governance", "Occupational Health & Safety": "esg_health_safety",
          "Human Rights": "esg_human_rights", "Living Wage": "esg_living_wage"}
e = pd.read_csv(WRDS / "esg_scores.csv", dtype={"gvkey": str})
e = e[(e["mostrecentsequence"] == 1) & e["aspectname"].isin(ASPECT) & e["gvkey"].notna()].copy()
e["raw"] = (e["csascoretypename"] == "Raw").astype(int)
# WHICH SCORE WINS, when one (gvkey, year, aspect) has more than one:
#   1. company-reported "Raw" beats S&P's "Modeled" estimate
#   2. then the latest scoredate
# 196 (gvkey, year, aspect, score_type) keys hold more than one row -- 6 gvkeys
# map to several S&P institutionids (separate assessed entities rolled into one
# Compustat firm), and some entities were reassessed on a second date. The
# previous rule sorted on "raw" alone with pandas' default quicksort, which is
# NOT stable, so the winner among tied rows was arbitrary: rebuilding the panel
# could change esg_total by as much as 41 -> 9. Sorting on scoredate as well,
# with a stable kind, makes the choice reproducible.
e = (e.sort_values(["raw", "scoredate"], kind="mergesort")
      .drop_duplicates(["gvkey", "assessmentyear", "aspectname"], keep="last"))
wide = e.pivot_table(index=["gvkey", "assessmentyear"], columns="aspectname", values="scorevalue", aggfunc="mean")
wide = wide.rename(columns=ASPECT).reset_index().rename(columns={"assessmentyear": "year"})
modeled = (e[e["aspectname"] == "S&P Global ESG Score"].assign(esg_modeled=lambda d: 1 - d["raw"])
           [["gvkey", "assessmentyear", "esg_modeled"]].rename(columns={"assessmentyear": "year"}))
wide = wide.merge(modeled, on=["gvkey", "year"], how="left")
p = p.merge(wide, on=["gvkey", "year"], how="left")
print(f"   filled for {p.esg_total.notna().mean():.1%} of firm-years "
      f"({p.loc[p.year >= 2019, 'esg_total'].notna().mean():.1%} of 2019+)")
note("S&P Global ESG (0-100, assessment year = year)", {
    v: f"{k} score" for k, v in ASPECT.items()} | {
    "esg_modeled": "1 if the total score is S&P's estimate rather than company-reported"})

# ----------------------------------------------------------------------------
# 6. BoardEx: board composition (board year from annual report date, same
#    fiscal-year rule as Compustat)
# ----------------------------------------------------------------------------
print("[6] BoardEx")
bl = pd.read_csv(WRDS / "boardex_link.csv", dtype={"gvkey": str})
bl = (bl[bl["preferred"] == 1][["gvkey", "companyid", "score"]]
      .rename(columns={"score": "link_score"}).drop_duplicates())
b = pd.read_csv(WRDS / "boardex_org_summary.csv",
                usecols=["rowtype", "ned", "annualreportdate", "companyid", "directorid", "numberdirectors",
                         "genderratio", "nationalitymix", "succession", "attrition", "networksize"])
b = b[b["rowtype"] == "Board Member"].copy()
b["year"] = fyear_of(b["annualreportdate"])
b = b[b["annualreportdate"] == b.groupby(["companyid", "year"])["annualreportdate"].transform("max")]
board = b.groupby(["companyid", "year"]).agg(
    annualreportdate=("annualreportdate", "max"),
    board_size=("directorid", "nunique"), board_independent_share=("ned", lambda s: (s == "Yes").mean()),
    board_male_share=("genderratio", "first"), board_nationality_mix=("nationalitymix", "first"),
    board_attrition=("attrition", "first"), board_network_size=("networksize", "first")).reset_index()
# WHICH BOARDEX RECORD WINS, when one (gvkey, year) has more than one:
#   1. the largest board_size, as before
#   2. then the better boardex_link score
#   3. then the latest annual report date
#   4. then the lowest companyid, so the result never depends on row order
# 78 firm-years are served by two companyids and 14 of those tie on board_size.
# sort_values("board_size") alone is quicksort, so those 14 were decided
# arbitrarily -- board_network_size could swing 140 -> 3,135 between builds.
board = board.merge(bl, on="companyid")
board = (board.sort_values(["board_size", "link_score", "annualreportdate", "companyid"],
                           ascending=[True, True, True, False], kind="mergesort")
              .drop_duplicates(["gvkey", "year"], keep="last")
              .drop(columns=["companyid", "link_score"]))
board["year"] = board["year"].astype(int)
board = board.drop(columns="annualreportdate")
p = p.merge(board, on=["gvkey", "year"], how="left")
print(f"   filled for {p.board_size.notna().mean():.1%} of firm-years")
note("BoardEx (latest annual report in the fiscal year)", {
    "board_size": "directors on the board", "board_independent_share": "share of non-executive directors",
    "board_male_share": "share of directors who are men", "board_nationality_mix": "share of non-US directors",
    "board_attrition": "director turnover rate", "board_network_size": "board's connections to other boards",
})

# ----------------------------------------------------------------------------
# 7. Private equity (Capital IQ export, current ownership, firm-level)
# ----------------------------------------------------------------------------
print("[7] Private equity")
xl = sorted(DATA.glob("SPGlobal_Export_*.xlsx"))[-1]
pe = pd.read_excel(xl, header=2, dtype=str).iloc[3:]
pe.columns = ["entity_name", "entity_id", "ownership_status", "current_investors", "prior_investors",
              "stake_type", "stake_pct", "spciq_id", "exch_ticker", "cusip"]
pe = pe[pe["entity_name"].notna()].copy()
pe["ciq"] = pd.to_numeric(pe["spciq_id"].str.replace("IQ", "", regex=False), errors="coerce")
ids = firm[["gvkey", "ciq_companyid"]].assign(ciq=lambda d: pd.to_numeric(d["ciq_companyid"], errors="coerce"))
pe = pe.merge(ids[["gvkey", "ciq"]].dropna(), on="ciq", how="left")
# the few without a Capital IQ link: match on today's ticker
tick = f.sort_values("year").drop_duplicates("gvkey", keep="last")[["gvkey", "tic"]]
pe["tic"] = pe["exch_ticker"].str.split(":").str[-1]
fill = pe.loc[pe["gvkey"].isna(), ["tic"]].merge(tick, on="tic", how="left")["gvkey"].values
pe.loc[pe["gvkey"].isna(), "gvkey"] = fill
print(f"   export firms linked to gvkey: {pe.gvkey.notna().sum():,} of {len(pe):,}")


def investors(text, majority=False):
    out = []
    for item in str(text).split(";") if pd.notna(text) else []:
        name = item.split("(")[0].strip()
        if PE_RE.search(name) and (not majority or "Majority" in item):
            out.append(name)
    return out


cur, pri = pe["current_investors"], pe["prior_investors"]
status = pe["ownership_status"].fillna("")
pe_cols = pd.DataFrame({
    "gvkey": pe["gvkey"],
    "pe_ciq_status": pe["ownership_status"],
    "pe_ciq_sponsor_ever": status.str.contains("Sponsor-Backed") & ~status.str.contains("Never Sponsor"),
    "pe_current": cur.apply(lambda t: len(investors(t)) > 0),
    "pe_prior": pri.apply(lambda t: len(investors(t)) > 0),
    "pe_majority_ever": cur.apply(lambda t: len(investors(t, True)) > 0) | pri.apply(lambda t: len(investors(t, True)) > 0),
    "pe_firm_names": ["; ".join(dict.fromkeys(investors(a) + investors(b))) for a, b in zip(cur, pri)],
})
pe_cols["pe_ever"] = pe_cols["pe_current"] | pe_cols["pe_prior"]
for col in ["pe_ciq_sponsor_ever", "pe_current", "pe_prior", "pe_majority_ever", "pe_ever"]:
    pe_cols[col] = pe_cols[col].astype(int)
pe_cols = pe_cols.dropna(subset=["gvkey"]).drop_duplicates("gvkey")
p = p.merge(pe_cols, on="gvkey", how="left")
p["pe_in_export"] = p["gvkey"].isin(pe_cols["gvkey"]).astype(int)
firms = pe_cols
print(f"   PE ever (known buyout/growth firm): {firms.pe_ever.sum():,} firms   "
      f"majority-owned by one at some point: {firms.pe_majority_ever.sum():,}   "
      f"Capital IQ 'sponsor-backed' label: {firms.pe_ciq_sponsor_ever.sum():,}")
note("Capital IQ ownership (current snapshot, no dates; blank if firm not in export)", {
    "pe_in_export": "1 if the firm is in the Capital IQ export (current S&P 1500 members)",
    "pe_ever": "MAIN FLAG: a known buyout/growth firm is a current or prior investor",
    "pe_current": "known buyout/growth firm is a current investor",
    "pe_prior": "known buyout/growth firm is a prior investor",
    "pe_majority_ever": "known buyout/growth firm held a majority stake (current or prior): stricter check",
    "pe_firm_names": "which PE firms",
    "pe_ciq_sponsor_ever": "Capital IQ's own sponsor-backed label (very broad: includes asset managers)",
    "pe_ciq_status": "Capital IQ ownership status text",
})

# ----------------------------------------------------------------------------
# 7b. Private equity BY YEAR (high build only)
#
# WHAT pe_backed_to_date MEANS
#     "this firm had received an equity investment from a buyout firm, minority
#     or control, by this year." It is NOT "the firm was PE-controlled" and NOT
#     "the firm was PE-owned in this year". A minority stake counts, and the
#     flag never switches back off once set.
#
# LIMITATION, and it is a real one
#     The Capital IQ export carries NO STAKE SIZE, so a 2% minority investment
#     and a 100% take-private are indistinguishable here. It also carries no
#     closing date, only the announced date, so every flag is dated by
#     announcement. Deals for a DIVISION of a firm are excluded entirely: a PE
#     firm buying a unit does not make the parent PE-backed.
#
# WHICH DEALS QUALIFY
#     db/pe_classify.py decides, and writes docs/pe_flag_inputs.csv. A deal has
#     to be completed, matched to the firm itself at high confidence, pass the
#     pre-2009 plausibility test, and have a buyout (or growth) firm on the
#     buyer side. The 50 largest matched deals were hand-checked and five of
#     those verdicts override the rules.
#
#     These columns exist only in the high build. The high_medium build stays at
#     103 columns so it still reproduces the team's 20 October CSV.
# ----------------------------------------------------------------------------
PE_WINDOW = 5      # years counted by pe_deal_past_5y, inclusive of `year`

if TIER == "high":
    print("[7b] Private equity by year")
    flag_src = HERE / "docs" / "pe_flag_inputs.csv"
    if not flag_src.exists():
        raise SystemExit(f"missing {flag_src} -- run: .venv/bin/python db/pe_classify.py")
    fi = pd.read_csv(flag_src, dtype={"gvkey": str})
    fi["announced_year"] = pd.to_numeric(fi["announced_year"], errors="coerce")
    fi = fi[fi["announced_year"].notna()].copy()

    def by_year(feeds, to_date=True):
        """1 for each firm-year at or after a qualifying deal (to_date), or
        within PE_WINDOW years up to and including it."""
        deals = fi[fi["feeds"] == feeds][["gvkey", "announced_year"]]
        out = pd.Series(0, index=p.index, dtype=int)
        g = deals.groupby("gvkey")["announced_year"]
        first = g.min()
        hit = p["gvkey"].map(first)
        if to_date:
            return (p["year"] >= hit).fillna(False).astype(int)
        # any deal inside the window: check each firm's deal years
        years = g.agg(list)
        d_map = p["gvkey"].map(years)
        return pd.Series([
            0 if not isinstance(ds, list)
            else int(any(y - PE_WINDOW < dy <= y for dy in ds))
            for ds, y in zip(d_map, p["year"])], index=p.index, dtype=int)

    p["pe_backed_to_date"] = by_year("buyout_flags", to_date=True)
    p["pe_deal_past_5y"] = by_year("buyout_flags", to_date=False)
    p["pe_growth_to_date"] = by_year("growth_flag", to_date=True)
    print(f"   qualifying deals: {int((fi.feeds == 'buyout_flags').sum()):,} buyout, "
          f"{int((fi.feeds == 'growth_flag').sum()):,} growth")
    for c in ["pe_backed_to_date", "pe_deal_past_5y", "pe_growth_to_date"]:
        print(f"   {c:20s} set on {p[c].sum():>6,} firm-years, "
              f"{p.loc[p[c] == 1, 'gvkey'].nunique():>4} firms")
    note("Capital IQ PE deals, by year (announced date; see section 7b of this script)", {
        "pe_backed_to_date": "1 from the year a buyout firm first made an equity "
                             "investment in THIS firm (minority or control) onward; "
                             "excludes deals for a division; no stake size available",
        "pe_deal_past_5y": f"1 if a qualifying buyout-firm deal was announced in the "
                           f"{PE_WINDOW} years up to and including this year",
        "pe_growth_to_date": "same as pe_backed_to_date but for growth-equity firms "
                             "(Insight, General Atlantic, Summit, TA Associates)",
    })

    # ------------------------------------------------------------------------
    # 7c. The same checked deals placed in FISCAL years, not calendar years
    #
    # The windowing here is Tommy's, ported from his 2026-11-09 build
    # (data/firm_year_panel_11_9.csv, the pe_tx_* columns). It is better than
    # counting by calendar year: 23% of these firms do not close their books in
    # December, so a deal announced in, say, February 2015 belongs to a
    # different fiscal year for a June-year-end firm than for a December one.
    # His window runs from the firm's PREVIOUS fiscal year end to this one --
    # (prev_datadate, datadate] -- falling back to datadate minus one year when
    # there is no previous observation. Calendar and fiscal placement disagree
    # on about 110 firm-years, so it is a small correction, but it is free and
    # it is right.
    #
    # What is NOT Tommy's is the deal list. His columns count every deal in the
    # Capital IQ export whose target name matched an S&P firm, and only 7% of
    # those deals have a buyout or growth house buying: the rest are ordinary
    # strategic M&A (Time Warner Cable/Charter, Red Hat/IBM, Genzyme/Sanofi).
    # These columns are fed only by the checked list in docs/pe_flag_inputs.csv
    # -- completed, target is the firm itself, high confidence, past the
    # pre-2009 plausibility test, with the hand-check verdicts applied.
    # ------------------------------------------------------------------------
    print("[7c] PE deals by fiscal year (window logic: Tommy)")
    dd = pd.to_datetime(p["datadate"], errors="coerce")
    # The previous fiscal year end comes from the FULL Compustat history, not
    # just from the panel. The panel starts at 2010, so taking the previous row
    # within it would mis-date every firm's first year -- and for a firm that
    # changed its year end the gap is not 365 days. Tommy's build got this
    # right and mine did not until this was fixed: it disagreed with his on 12
    # of 34,394 rows, all of them 2010.
    hist = pd.read_csv(WRDS / "compustat_funda.csv", dtype={"gvkey": str},
                       usecols=["gvkey", "datadate"])
    hist["dd"] = pd.to_datetime(hist["datadate"], errors="coerce")
    hist = hist.dropna(subset=["dd"]).sort_values(["gvkey", "dd"])
    hist["prev"] = hist.groupby("gvkey")["dd"].shift(1)
    prev_of = {(g, d): pv for g, d, pv in zip(hist["gvkey"], hist["dd"], hist["prev"])}
    prev = pd.Series([prev_of.get((g, d), pd.NaT) for g, d in zip(p["gvkey"], dd)],
                     index=p.index)
    start = prev.where(prev.notna(), dd - pd.DateOffset(years=1))
    p["pe_window_start"] = start.dt.strftime("%Y-%m-%d")
    p["pe_window_days"] = (dd - start).dt.days

    fi["ann"] = pd.to_datetime(fi["announced_date"], errors="coerce")
    fi["val"] = pd.to_numeric(fi["value_musd"], errors="coerce").fillna(0.0)
    by_firm = {g: sub[["ann", "val", "feeds", "transaction_id"]].values.tolist()
               for g, sub in fi.groupby("gvkey")}

    n_b = np.zeros(len(p), int); v_b = np.zeros(len(p)); n_g = np.zeros(len(p), int)
    ids_b = [""] * len(p); ids_g = [""] * len(p)
    for i, (g, s, e) in enumerate(zip(p["gvkey"].values, start.values, dd.values)):
        rec = by_firm.get(g)
        if not rec or pd.isna(s) or pd.isna(e):
            continue
        hb, hg = [], []
        for ann, val, feeds, tid in rec:
            if pd.isna(ann) or not (s < np.datetime64(ann) <= e):
                continue
            if feeds == "buyout_flags":
                n_b[i] += 1; v_b[i] += val; hb.append(tid)
            else:
                n_g[i] += 1; hg.append(tid)
        ids_b[i] = "; ".join(hb); ids_g[i] = "; ".join(hg)
    p["pe_deal_n_fiscalyear"] = n_b
    p["pe_deal_value_fiscalyear_usdm"] = v_b
    p["pe_deal_ids_fiscalyear"] = pd.Series(ids_b).replace("", np.nan).values
    p["pe_growth_n_fiscalyear"] = n_g
    p["pe_growth_ids_fiscalyear"] = pd.Series(ids_g).replace("", np.nan).values
    print(f"   buyout deals placed in a fiscal year: {int((p.pe_deal_n_fiscalyear > 0).sum()):,} "
          f"firm-years, {p.loc[p.pe_deal_n_fiscalyear > 0, 'gvkey'].nunique()} firms, "
          f"${p.pe_deal_value_fiscalyear_usdm.sum() / 1000:,.1f}B")
    print(f"   growth deals placed in a fiscal year: {int((p.pe_growth_n_fiscalyear > 0).sum()):,} firm-years")
    note("Capital IQ checked PE deals, placed in FISCAL years (window logic ported "
         "from Tommy's 2026-11-09 build; deal list is our checked one)", {
        "pe_window_start": "first day after the previous fiscal year end; the window is "
                           "(pe_window_start, datadate]",
        "pe_window_days": "length of that window in days (365 for a normal year)",
        "pe_deal_n_fiscalyear": "checked buyout-firm deals announced inside this firm's "
                                "fiscal year",
        "pe_deal_value_fiscalyear_usdm": "their total transaction value ($M)",
        "pe_deal_ids_fiscalyear": "the Capital IQ transaction ids behind that count, so "
                                  "any number here can be traced to a deal",
        "pe_growth_n_fiscalyear": "the same for growth-equity firms",
        "pe_growth_ids_fiscalyear": "the transaction ids behind the growth count",
    })

    # ------------------------------------------------------------------------
    # 7d. The firm as ACQUIRER or INVESTOR -- CONTROLS, NOT PE OWNERSHIP
    #
    # Tommy's participant_f / participant_g columns are named after the
    # spreadsheet columns they come from: F is SPTR 324281, the buyers, and G is
    # 324283, the investors. They record the S&P firm on the BUYING side of a
    # deal, which is the opposite direction from being PE-backed. 1,491 firms
    # trip the F flag -- American Airlines, Abbott, AMD -- because that is just
    # ordinary corporate acquisition activity.
    #
    # They are renamed here to say what they measure. Do not use them as a PE
    # variable: a regression of violations on acquirer_n_fiscalyear measures
    # "this firm buys things", which tracks firm size, which tracks inspection
    # counts. They are useful as controls and nothing else.
    #
    # Our own re-derivation, not a copy of Tommy's numbers: every entity named
    # in the buyers and investors lists is cleaned with the same name cleaner
    # the OSHA matching uses and looked up against the same parent-name
    # reference, so these columns are reproducible from this script alone.
    # ------------------------------------------------------------------------
    print("[7d] the firm as acquirer / investor (controls)")
    import osha_match as om
    parent, _sub, _sub_raw, _firm = om.build_reference()
    pe_all = pd.read_excel(DATA / "PE_Capital_IQ.xlsx", header=4, dtype=str)
    pe_all.columns = ["target_name", "transaction_id", "ann_date", "status", "value",
                      "buyers", "investors", "target_entity", "geography",
                      "pe_involvement", "value2"][:len(pe_all.columns)]
    pe_all = pe_all[pe_all["transaction_id"].notna()].copy()
    pe_all["ann"] = pd.to_datetime(pe_all["ann_date"], errors="coerce")

    def role_pairs(column):
        """(gvkey, announced date) for every S&P firm named in that column."""
        out = []
        for ann, text in zip(pe_all["ann"], pe_all[column]):
            if pd.isna(ann) or pd.isna(text):
                continue
            ents = [x.split("(")[0].strip() for x in str(text).split(";")]
            keys = om.clean(pd.Series(ents))
            for k in keys:
                if k and k in parent.index:
                    out.append((parent.loc[k, "gvkey"], ann))
        return pd.DataFrame(out, columns=["gvkey", "ann"]).drop_duplicates()

    for column, col_out in [("buyers", "acquirer_n_fiscalyear"),
                            ("investors", "investor_n_fiscalyear")]:
        pairs = role_pairs(column)
        lookup = {g: sub["ann"].values for g, sub in pairs.groupby("gvkey")}
        cnt = np.zeros(len(p), int)
        for i, (g, s, e) in enumerate(zip(p["gvkey"].values, start.values, dd.values)):
            a = lookup.get(g)
            if a is None or pd.isna(s) or pd.isna(e):
                continue
            cnt[i] = int(((a > s) & (a <= e)).sum())
        p[col_out] = cnt
        print(f"   {col_out:24s} {int((p[col_out] > 0).sum()):>6,} firm-years, "
              f"{p.loc[p[col_out] > 0, 'gvkey'].nunique():>4} firms "
              f"({len(pairs):,} firm-deal pairs found in `{column}`)")
    note("Capital IQ deal participation -- CONTROLS, NOT private equity ownership", {
        "acquirer_n_fiscalyear": "deals in this fiscal year where the firm itself is "
                                 "named as a BUYER (export column F, SPTR 324281). "
                                 "Measures corporate acquisition activity, NOT being "
                                 "PE-backed. Tommy's participant_f, renamed.",
        "investor_n_fiscalyear": "deals in this fiscal year where the firm is named in "
                                 "the INVESTORS list (export column G, SPTR 324283). "
                                 "Also a control, not a PE-ownership measure. "
                                 "Tommy's participant_g, renamed.",
    })

# ----------------------------------------------------------------------------
# 8. Save
# ----------------------------------------------------------------------------
p = p.drop(columns=["cik_int"]).sort_values(["gvkey", "year"])
assert not p.duplicated(["gvkey", "year"]).any(), "duplicate firm-years"
OUT.mkdir(parents=True, exist_ok=True)
p.to_csv(PANEL_CSV, index=False)

cb = pd.DataFrame(codebook).drop_duplicates("column")
cb = pd.DataFrame({"column": p.columns}).merge(cb, on="column", how="left")
cb["share_filled"] = [round(p[col].notna().mean(), 3) for col in cb["column"]]
cb.to_csv(CODEBOOK, index=False)

key = ["at", "emp", "n_inspections", "pay_ratio", "ceo_total_pay", "esg_total", "board_size", "pe_ever"]
p.groupby("year")[key].agg(lambda s: round(s.notna().mean(), 3)).assign(
    firms=p.groupby("year").size()).to_csv(COVERAGE)

print(f"\nDone: {len(p):,} rows x {p.shape[1]} columns, {p.gvkey.nunique():,} firms "
      f"(tier: {' + '.join(KEEP)}) -> {PANEL_CSV}")
print(f"      codebook {CODEBOOK}")
print(f"      coverage {COVERAGE}")
if WRITE_TEAM_CSV:
    print(f"\nthis IS the master panel: {TEAM_CSV}")
else:
    print(f"\nthe master was NOT touched ({TEAM_CSV}).")
    print(f"diff this run against it, then rerun with --write-team-csv to install it.")
