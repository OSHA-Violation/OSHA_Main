"""
DS Capstone: prove the database reproduces the CSVs

RUN
    .venv/bin/python db/validate_db.py --target test
    .venv/bin/python db/validate_db.py --target cloud
    .venv/bin/python db/validate_db.py --target cloud --panel-csv data/firm_year_panel.csv

Every check has an expected value fixed from the CSVs on 2026-11-06 and
re-verified by reading them. The script exits non-zero if any check fails, so
it can gate a load.

SAMPLED DATABASES
    A database built with build_db.py --sample holds every matched record but
    only a slice of the unmatched ones. Checks that depend on the full DOL
    extract are marked scope=full and are skipped (reported as "n/a (sampled)")
    when --sample-size is given. Everything that matters for the analysis --
    the firm tables, the match tiers, the 87,935 citations, the 16,773
    firm-years, the hand-check accuracy -- is checked either way.

THE ONE CHECK THAT MUST NEVER BE RELAXED
    high+medium citations = 87,935. If a view or a panel count forgets
    "delete_flag IS NULL" this number jumps to 102,149, because 15,597
    withdrawn citations sit at matched firms. That is check V06.

JUNK DATES
    V08d and V11b confirm the two known junk dates (a 1996 violation, a WHD
    year 3021) arrive as NULL. V11c is the counterweight: 13,950 wage cases
    legitimately START before 2009 and must NOT be nulled. A date filter wide
    enough to be safe for IPO and PE deal dates, and tight enough to catch the
    junk, cannot be one window -- see the windows in build_db.py.
"""
import argparse
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dbconfig

ROOT = dbconfig.ROOT

PASS, FAIL, SKIP, INFO = "PASS", "FAIL", "n/a", "INFO"

# The master panel, switched over on 2026-11-15: the high build.
MASTER_CSV = "data/firm_year_panel.csv"
MASTER_TIER = "high"
MASTER_COLS = 115
MASTER_MD5 = "298a78f9a60c3b456d7ce3c0a1e05ea2"


class Checks:
    def __init__(self, conn, sampled):
        self.conn = conn
        self.sampled = sampled
        self.rows = []

    def q(self, sql):
        with self.conn.cursor() as cur:
            cur.execute(sql)
            r = cur.fetchone()
        return r[0] if r else None

    def add(self, cid, what, expected, sql, scope="any", tol=0, info=False):
        """info=True reports the row but never fails the run: it records engine
        behaviour, not a data problem, so it must not swallow the exit code."""
        if scope == "full" and self.sampled:
            self.rows.append((cid, what, expected, "-", SKIP, "sampled database"))
            return
        try:
            got = self.q(sql)
        except Exception as e:
            self.rows.append((cid, what, expected, "ERROR", FAIL, str(e).splitlines()[0][:70]))
            return
        if isinstance(expected, float) or tol:
            ok = got is not None and abs(float(got) - float(expected)) <= (tol or 1e-9)
        else:
            ok = got == expected
        if info:
            self.rows.append((cid, what, expected, got, INFO,
                              "as expected on TiDB" if not ok else "engine now agrees"))
            return
        self.rows.append((cid, what, expected, got, PASS if ok else FAIL, ""))

    def report(self):
        w = (5, 46, 14, 14, 6)
        line = "-" * (sum(w) + 8)
        print(line)
        print(f"{'id':<{w[0]}} {'check':<{w[1]}} {'expected':>{w[2]}} {'actual':>{w[3]}} {'':<{w[4]}}")
        print(line)
        for cid, what, exp, got, status, note in self.rows:
            e = f"{exp:,}" if isinstance(exp, int) else str(exp)
            g = f"{got:,}" if isinstance(got, int) else str(got)
            mark = {PASS: "ok", FAIL: "FAIL", SKIP: "--", INFO: "note"}[status]
            print(f"{cid:<{w[0]}} {what:<{w[1]}} {e:>{w[2]}} {g:>{w[3]}} {mark:<{w[4]}}"
                  + (f"  {note}" if note else ""))
        print(line)
        n_pass = sum(1 for r in self.rows if r[4] == PASS)
        n_fail = sum(1 for r in self.rows if r[4] == FAIL)
        n_skip = sum(1 for r in self.rows if r[4] == SKIP)
        n_info = sum(1 for r in self.rows if r[4] == INFO)
        print(f"{n_pass} passed, {n_fail} failed, {n_skip} skipped, {n_info} informational"
              + (" (sampled database)" if self.sampled else ""))
        return n_fail


def run(conn, sampled, panel_csv, tier=MASTER_TIER):
    c = Checks(conn, sampled)

    # ---- firm reference -----------------------------------------------------
    c.add("V01", "firm rows", 2874, "SELECT COUNT(*) FROM firm")
    c.add("V02", "financials rows (dup firm-year dropped)", 36697,
          "SELECT COUNT(*) FROM financials")
    c.add("V02b", "financials unique (gvkey, year)", 36697,
          "SELECT COUNT(*) FROM (SELECT gvkey, year FROM financials GROUP BY 1,2) t")
    c.add("V02c", "financials earliest year (2009 kept for lags)", 2009,
          "SELECT MIN(year) FROM financials")
    c.add("V03", "ceo_year rows (both CEOs in a handover year)", 33154,
          "SELECT COUNT(*) FROM ceo_year")
    c.add("V03b", "ceo_year firm-years flagged is_panel_ceo", 33017,
          "SELECT COUNT(*) FROM ceo_year WHERE is_panel_ceo = 1")
    c.add("V04", "esg_score rows (Raw and Modeled both kept)", 242676,
          "SELECT COUNT(*) FROM esg_score")
    c.add("V04b", "esg_score distinct (gvkey, year, aspect)", 121212,
          "SELECT COUNT(*) FROM (SELECT gvkey, year, aspect FROM esg_score GROUP BY 1,2,3) t")
    c.add("V04c", "esg_score unique on its full key (nothing dropped)", 242676,
          """SELECT COUNT(*) FROM (SELECT gvkey, year, aspect, score_type, score_date
                                   FROM esg_score GROUP BY 1,2,3,4,5) t""")
    c.add("V05", "pay_ratio rows", 19604, "SELECT COUNT(*) FROM pay_ratio")

    # ---- the delete_flag discipline ----------------------------------------
    c.add("V06", "high+medium citations (delete_flag IS NULL)", 87935,
          """SELECT COUNT(*) FROM osha_violation v
             JOIN inspection_match im ON im.activity_nr = v.activity_nr
             WHERE v.delete_flag IS NULL AND im.confidence IN ('high','medium')""")
    c.add("V06b", "withdrawn citations at matched firms (must exist, else the "
                  "filter is untested)", 15597,
          """SELECT COUNT(*) FROM osha_violation v
             JOIN inspection_match im ON im.activity_nr = v.activity_nr
             WHERE v.delete_flag = 'X'""")
    c.add("V06c", "high+medium current penalties, $M", 276.1,
          """SELECT ROUND(SUM(v.current_penalty)/1e6, 1) FROM osha_violation v
             JOIN inspection_match im ON im.activity_nr = v.activity_nr
             WHERE v.delete_flag IS NULL AND im.confidence IN ('high','medium')""",
          tol=0.15)

    # ---- DOL extracts -------------------------------------------------------
    c.add("V07", "osha_inspection rows", 1373371,
          "SELECT COUNT(*) FROM osha_inspection", scope="full")
    c.add("V07b", "osha_inspection distinct activity_nr", 1373371,
          "SELECT COUNT(DISTINCT activity_nr) FROM osha_inspection", scope="full")
    c.add("V07c", "osha_inspection private-sector rows (owner_type A)", 1256490,
          "SELECT COUNT(*) FROM osha_inspection WHERE owner_type = 'A'", scope="full")
    c.add("V08", "osha_violation rows", 2844172,
          "SELECT COUNT(*) FROM osha_violation", scope="full")
    c.add("V08b", "osha_violation delete_flag = 'X'", 140062,
          "SELECT COUNT(*) FROM osha_violation WHERE delete_flag = 'X'", scope="full")
    c.add("V08c", "citation_id values with a leading zero (text key intact)", 2842946,
          "SELECT COUNT(*) FROM osha_violation WHERE citation_id LIKE '0%'", scope="full")
    c.add("V09", "osha_accident rows", 69394,
          "SELECT COUNT(*) FROM osha_accident", scope="full")
    c.add("V10", "osha_injury rows", 75248,
          "SELECT COUNT(*) FROM osha_injury", scope="full")
    c.add("V10b", "osha_injury rows with no inspection (FK must allow NULL)", 33,
          "SELECT COUNT(*) FROM osha_injury WHERE activity_nr IS NULL", scope="full")
    c.add("V11", "whd_case rows", 259046,
          "SELECT COUNT(*) FROM whd_case", scope="full")
    c.add("V11b", "whd_case junk year 3021 loaded as NULL", 1,
          "SELECT COUNT(*) FROM whd_case WHERE findings_end_date IS NULL", scope="full")
    c.add("V11c", "whd_case findings_start_date before 2009 KEPT (real data, "
                  "not junk)", 13950,
          """SELECT COUNT(*) FROM whd_case
             WHERE findings_start_date IS NOT NULL AND YEAR(findings_start_date) < 2009""",
          scope="full")
    c.add("V11d", "whd_case findings_start_date nulled (impossible years only)", 3,
          "SELECT COUNT(*) FROM whd_case WHERE findings_start_date IS NULL", scope="full")
    c.add("V08d", "osha_violation junk 1996 date loaded as NULL", 1,
          "SELECT COUNT(*) FROM osha_violation WHERE issuance_date IS NULL", scope="full")

    # ---- matching -----------------------------------------------------------
    # 53,126 / 18,991 before the CMS Energy ordinal-prefix fix of 2026-11-06,
    # which promoted 96 inspections from medium to high. The high+medium union
    # is unchanged, which is why V06 still reads 87,935.
    c.add("V12", "inspection_match high", 53222,
          "SELECT COUNT(*) FROM inspection_match WHERE confidence = 'high'")
    c.add("V12b", "inspection_match medium", 18895,
          "SELECT COUNT(*) FROM inspection_match WHERE confidence = 'medium'")
    c.add("V12d", "inspection_match high+medium (must survive the CMS fix)", 72117,
          """SELECT COUNT(*) FROM inspection_match
             WHERE confidence IN ('high','medium')""")
    c.add("V12c", "inspection_match low", 11382,
          "SELECT COUNT(*) FROM inspection_match WHERE confidence = 'low'")
    c.add("V13", "high+medium injured workers", 7376,
          """SELECT COUNT(*) FROM osha_injury i
             JOIN inspection_match im ON im.activity_nr = i.activity_nr
             WHERE im.confidence IN ('high','medium')""")
    c.add("V13b", "high+medium fatalities", 2119,
          """SELECT COUNT(*) FROM osha_injury i
             JOIN inspection_match im ON im.activity_nr = i.activity_nr
             WHERE im.confidence IN ('high','medium') AND i.degree_label = 'fatality'""")
    c.add("V14", "high+medium wage cases", 9329,
          "SELECT COUNT(*) FROM whd_match WHERE confidence IN ('high','medium')")
    c.add("V14b", "firms with a high+medium wage case", 1339,
          """SELECT COUNT(DISTINCT gvkey) FROM whd_match
             WHERE confidence IN ('high','medium')""")

    # ---- views --------------------------------------------------------------
    c.add("V15", "v_osha_firm_year_high_medium rows", 16773,
          "SELECT COUNT(*) FROM v_osha_firm_year_high_medium")
    c.add("V15b", "v_osha_firm_year_high_medium citation total", 87935,
          "SELECT SUM(n_violations) FROM v_osha_firm_year_high_medium")
    c.add("V15c", "v_osha_firm_year_high rows <= high+medium rows", 1,
          """SELECT (SELECT COUNT(*) FROM v_osha_firm_year_high)
                    <= (SELECT COUNT(*) FROM v_osha_firm_year_high_medium)""")
    c.add("V16", "match_check rows", 400, "SELECT COUNT(*) FROM match_check")
    c.add("V16a", "match_check answered rows (no blanks)", 400,
          "SELECT COUNT(*) FROM match_check WHERE answer IN ('Yes','No','Unsure')")
    c.add("V16f", "match_check tier split 160/160/80: high", 160,
          "SELECT COUNT(*) FROM match_check WHERE confidence = 'high'")
    c.add("V16g", "match_check tier split: medium", 160,
          "SELECT COUNT(*) FROM match_check WHERE confidence = 'medium'")
    c.add("V16h", "match_check tier split: low", 80,
          "SELECT COUNT(*) FROM match_check WHERE confidence = 'low'")
    c.add("V16b", "v_match_accuracy: high accuracy", 0.9057,
          """SELECT ROUND(accuracy, 4) FROM v_match_accuracy
             WHERE confidence = 'high' AND match_rule IS NULL""", tol=0.0002)
    c.add("V16c", "v_match_accuracy: high accuracy weighted by inspections", 0.9806,
          """SELECT ROUND(accuracy_weighted, 4) FROM v_match_accuracy
             WHERE confidence = 'high' AND match_rule IS NULL""", tol=0.0002)
    c.add("V16d", "v_match_accuracy: medium accuracy", 0.6563,
          """SELECT ROUND(accuracy, 4) FROM v_match_accuracy
             WHERE confidence = 'medium' AND match_rule IS NULL""", tol=0.0002)
    c.add("V16e", "v_match_accuracy: low accuracy", 0.1875,
          """SELECT ROUND(accuracy, 4) FROM v_match_accuracy
             WHERE confidence = 'low' AND match_rule IS NULL""", tol=0.0002)
    c.add("V17", "v_benchmark inspection total = private sector only", 1256490,
          "SELECT SUM(insp_all) FROM v_benchmark", scope="full")
    c.add("V17b", "v_benchmark S&P subset <= all employers", 0,
          "SELECT COUNT(*) FROM v_benchmark WHERE insp_sp > insp_all")

    # ---- private equity -----------------------------------------------------
    c.add("V18", "pe_deal rows", 62585, "SELECT COUNT(*) FROM pe_deal")
    c.add("V18b", "pe_deal distinct transaction_id", 62585,
          "SELECT COUNT(DISTINCT transaction_id) FROM pe_deal")
    c.add("V18c", "pe_deal with a usable announced date", 62585,
          "SELECT COUNT(*) FROM pe_deal WHERE announced_date IS NOT NULL")
    c.add("V19", "pe_snapshot rows", 1499, "SELECT COUNT(*) FROM pe_snapshot")
    c.add("V19b", "pe_snapshot rows linked to a gvkey", 1496,
          "SELECT COUNT(*) FROM pe_snapshot WHERE gvkey IS NOT NULL")
    c.add("V19c", "pe_deal_firm rows (buyer-side matches)", 1189,
          "SELECT COUNT(*) FROM pe_deal_firm")
    c.add("V19d", "pe_deal_firm: deals where the target IS the firm", 513,
          """SELECT COUNT(*) FROM pe_deal_firm
             WHERE match_rule IN ('exact_parent','prefix_parent')""")
    c.add("V19e", "pe_deal_firm: deals for a unit of the firm", 676,
          "SELECT COUNT(*) FROM pe_deal_firm WHERE match_rule = 'exact_subsidiary'")
    c.add("V33", "high-only citations (after the CMS fix)", 60096,
          """SELECT COUNT(*) FROM osha_violation v
             JOIN inspection_match im ON im.activity_nr = v.activity_nr
             WHERE v.delete_flag IS NULL AND im.confidence = 'high'""")

    # ---- referential integrity, checked by anti-join, not by the engine -----
    orphans = [
        ("V20", "financials.gvkey", "financials", "gvkey", "firm", "gvkey"),
        ("V21", "ceo_year.gvkey", "ceo_year", "gvkey", "firm", "gvkey"),
        ("V22", "esg_score.gvkey", "esg_score", "gvkey", "firm", "gvkey"),
        ("V23", "board_year.gvkey", "board_year", "gvkey", "firm", "gvkey"),
        ("V24", "inspection_match.gvkey", "inspection_match", "gvkey", "firm", "gvkey"),
        ("V25", "inspection_match.activity_nr", "inspection_match", "activity_nr",
         "osha_inspection", "activity_nr"),
        ("V26", "whd_match.gvkey", "whd_match", "gvkey", "firm", "gvkey"),
        ("V27", "whd_match.case_id", "whd_match", "case_id", "whd_case", "case_id"),
        ("V28", "osha_violation.activity_nr", "osha_violation", "activity_nr",
         "osha_inspection", "activity_nr"),
        ("V29", "osha_injury.summary_nr", "osha_injury", "summary_nr",
         "osha_accident", "summary_nr"),
        ("V30", "pe_snapshot.gvkey", "pe_snapshot", "gvkey", "firm", "gvkey"),
        ("V31", "pe_deal_firm.gvkey", "pe_deal_firm", "gvkey", "firm", "gvkey"),
        ("V32", "pe_deal_firm.transaction_id", "pe_deal_firm", "transaction_id",
         "pe_deal", "transaction_id"),
    ]
    # NOT EXISTS, not LEFT JOIN ... IS NULL. See V34: on TiDB v8.5.3 the
    # LEFT JOIN form gives a WRONG answer against the UNION ALL + GROUP BY
    # views. It agrees with NOT EXISTS against base tables, which is all these
    # checks touch, but there is no reason to use the fragile form.
    for cid, label, t, col, rt, rcol in orphans:
        c.add(cid, f"orphans: {label}", 0,
              f"""SELECT COUNT(*) FROM {t} x
                  WHERE x.{col} IS NOT NULL
                    AND NOT EXISTS (SELECT 1 FROM {rt} y WHERE y.{rcol} = x.{col})""")

    # ---- the panel agrees with the database's own re-derivation -------------
    c.add("V35", "panel firm-years whose OSHA counts the view disagrees with", 0,
          """SELECT COUNT(*) FROM firm_year_panel p
             JOIN v_osha_firm_year_high_medium v ON v.gvkey=p.gvkey AND v.year=p.year
             WHERE p.match_tier='high_medium'
               AND (p.n_inspections <> v.n_inspections
                 OR p.n_violations  <> v.n_violations
                 OR p.n_wage_cases  <> v.n_wage_cases
                 OR p.n_injured_workers <> v.n_injured_workers
                 OR p.n_fatalities  <> v.n_fatalities
                 OR ABS(p.current_penalty - v.current_penalty) > 0.5
                 OR ABS(p.back_wages      - v.back_wages)      > 0.5)""")
    c.add("V35b", "panel firm-years with events but no view row", 0,
          """SELECT COUNT(*) FROM firm_year_panel p
             WHERE p.match_tier='high_medium'
               AND (p.n_inspections>0 OR p.n_violations>0 OR p.n_wage_cases>0
                    OR p.n_injured_workers>0)
               AND NOT EXISTS (SELECT 1 FROM v_osha_firm_year_high_medium v
                               WHERE v.gvkey=p.gvkey AND v.year=p.year)""")
    # build_panel.py prints "OSHA rows with no Compustat year (dropped): 2,644"
    c.add("V35c", "view rows the panel drops (no Compustat firm-year)", 2644,
          """SELECT COUNT(*) FROM v_osha_firm_year_high_medium v
             WHERE NOT EXISTS (SELECT 1 FROM firm_year_panel p
                               WHERE p.match_tier='high_medium'
                                 AND p.gvkey=v.gvkey AND p.year=v.year)""")
    c.add("V36", "firm_year_panel rows (both tiers)", 68788,
          "SELECT COUNT(*) FROM firm_year_panel")
    c.add("V36b", "firm_year_panel high_medium rows", 34394,
          "SELECT COUNT(*) FROM firm_year_panel WHERE match_tier='high_medium'")
    c.add("V36c", "firm_year_panel high rows", 34394,
          "SELECT COUNT(*) FROM firm_year_panel WHERE match_tier='high'")
    c.add("V36d", "next-year target set where the following year exists", 63092,
          "SELECT COUNT(*) FROM firm_year_panel WHERE any_violation_next IS NOT NULL")
    c.add("V37", "PE flags set only in the high build", 0,
          """SELECT COUNT(*) FROM firm_year_panel
             WHERE match_tier='high_medium'
               AND (pe_backed_to_date IS NOT NULL OR pe_deal_past_5y IS NOT NULL
                    OR pe_growth_to_date IS NOT NULL)""")
    c.add("V37b", "pe_backed_to_date firm-years (high build)", 2331,
          """SELECT COUNT(*) FROM firm_year_panel
             WHERE match_tier='high' AND pe_backed_to_date=1""")
    c.add("V37c", "pe_deal_past_5y firm-years (high build)", 567,
          "SELECT COUNT(*) FROM firm_year_panel WHERE match_tier='high' AND pe_deal_past_5y=1")
    c.add("V37d", "pe_growth_to_date firm-years (high build)", 342,
          "SELECT COUNT(*) FROM firm_year_panel WHERE match_tier='high' AND pe_growth_to_date=1")
    # --- the fiscal-year columns (window logic ported from Tommy's build) ----
    c.add("V38", "pe_deal_n_fiscalyear > 0 firm-years", 114,
          """SELECT COUNT(*) FROM firm_year_panel
             WHERE match_tier='high' AND pe_deal_n_fiscalyear > 0""")
    c.add("V38b", "firms with a checked buyout deal in a fiscal year", 107,
          """SELECT COUNT(DISTINCT gvkey) FROM firm_year_panel
             WHERE match_tier='high' AND pe_deal_n_fiscalyear > 0""")
    c.add("V38c", "pe_deal_value_fiscalyear total, $B", 228.9,
          """SELECT ROUND(SUM(pe_deal_value_fiscalyear_usdm)/1000, 1) FROM firm_year_panel
             WHERE match_tier='high'""", tol=0.15)
    c.add("V38d", "pe_growth_n_fiscalyear > 0 firm-years", 8,
          """SELECT COUNT(*) FROM firm_year_panel
             WHERE match_tier='high' AND pe_growth_n_fiscalyear > 0""")
    c.add("V38e", "every fiscal-year count has its deal ids recorded", 0,
          """SELECT COUNT(*) FROM firm_year_panel
             WHERE match_tier='high'
               AND ((pe_deal_n_fiscalyear > 0) <> (pe_deal_ids_fiscalyear IS NOT NULL))""")
    c.add("V38f", "fiscal window present on every high-build row", 34394,
          """SELECT COUNT(*) FROM firm_year_panel
             WHERE match_tier='high' AND pe_window_start IS NOT NULL
               AND pe_window_days IS NOT NULL""")
    c.add("V38g", "fiscal windows are sane (30-550 days)", 0,
          """SELECT COUNT(*) FROM firm_year_panel
             WHERE match_tier='high' AND (pe_window_days < 30 OR pe_window_days > 550)""")
    # --- the acquirer / investor CONTROLS ----------------------------------
    c.add("V39", "acquirer_n_fiscalyear > 0 firm-years (a control, not PE)", 3088,
          """SELECT COUNT(*) FROM firm_year_panel
             WHERE match_tier='high' AND acquirer_n_fiscalyear > 0""")
    c.add("V39b", "investor_n_fiscalyear > 0 firm-years (a control, not PE)", 860,
          """SELECT COUNT(*) FROM firm_year_panel
             WHERE match_tier='high' AND investor_n_fiscalyear > 0""")
    c.add("V39c", "the controls are far commoner than PE backing -- which is why "
                  "they must not be read as PE", 1,
          """SELECT (SELECT COUNT(DISTINCT gvkey) FROM firm_year_panel
                     WHERE match_tier='high' AND acquirer_n_fiscalyear > 0)
                  > 5 * (SELECT COUNT(DISTINCT gvkey) FROM firm_year_panel
                         WHERE match_tier='high' AND pe_deal_n_fiscalyear > 0)""")
    # the Kinetic Concepts reassignment: the deal must now sit on Acelity
    # (014555) and not on 3M (007435)
    c.add("V41", "Kinetic Concepts 2011 attributed to Acelity, not 3M", 1,
          """SELECT COUNT(*) FROM firm_year_panel
             WHERE match_tier='high' AND gvkey='014555' AND year=2011
               AND pe_deal_n_fiscalyear=1
               AND pe_deal_ids_fiscalyear='SPTRD390910'""")
    c.add("V41b", "3M never carries that deal in its fiscal-year columns", 0,
          """SELECT COUNT(*) FROM firm_year_panel
             WHERE match_tier='high' AND gvkey='007435'
               AND pe_deal_ids_fiscalyear LIKE '%SPTRD390910%'""")
    c.add("V40", "the new columns are NULL in the high_medium build", 0,
          """SELECT COUNT(*) FROM firm_year_panel
             WHERE match_tier='high_medium'
               AND (pe_window_start IS NOT NULL OR pe_deal_n_fiscalyear IS NOT NULL
                    OR acquirer_n_fiscalyear IS NOT NULL
                    OR investor_n_fiscalyear IS NOT NULL)""")

    # ---- engine canary -----------------------------------------------------
    # TiDB v8.5.3 answers an anti-join against these views WRONGLY when it is
    # written as LEFT JOIN ... WHERE v.key IS NULL: it over-reported by 2,454 on
    # a set where NOT EXISTS, NOT IN and (total - inner join) all agreed. This
    # check makes the discrepancy visible instead of silent. If it fails, the
    # engine has changed behaviour -- which is good news, but the team should be
    # told the LEFT JOIN form is safe again.
    c.add("V34", "LEFT JOIN vs NOT EXISTS gap on the views (engine note)", 0, info=True, sql=
          """SELECT ABS(
                 (SELECT COUNT(*) FROM firm_year_panel p
                  LEFT JOIN v_osha_firm_year_high_medium v
                         ON v.gvkey=p.gvkey AND v.year=p.year
                  WHERE p.match_tier='high_medium' AND v.gvkey IS NULL)
               - (SELECT COUNT(*) FROM firm_year_panel p
                  WHERE p.match_tier='high_medium'
                    AND NOT EXISTS (SELECT 1 FROM v_osha_firm_year_high_medium v
                                    WHERE v.gvkey=p.gvkey AND v.year=p.year)))""")


    n_fail = c.report()

    # ---- the panel comparison, done in pandas against the CSV ---------------
    if panel_csv:
        n_fail += compare_panel(conn, panel_csv, tier)
    return n_fail


def compare_panel(conn, panel_csv, tier=MASTER_TIER):
    """Compare firm_year_panel at one tier to a panel CSV on disk.

    This is the proof that the database holds what the team is working from. It
    reads the CSV; it never writes it. When the CSV is the master it also checks
    the master's own fingerprint -- width and md5 -- so a quietly edited or
    half-copied master is caught here rather than in somebody's regression.
    """
    import hashlib

    print("\npanel comparison")
    path = Path(panel_csv)
    if not path.exists():
        print(f"  skipped: {path} not found")
        return 0
    fails = 0
    if path.resolve() == (ROOT / MASTER_CSV).resolve():
        md5 = hashlib.md5(path.read_bytes()).hexdigest()
        ncol = len(pd.read_csv(path, nrows=0).columns)
        ok_md5, ok_col = md5 == MASTER_MD5, ncol == MASTER_COLS
        print(f"  master fingerprint: {ncol} columns ({'ok' if ok_col else 'EXPECTED ' + str(MASTER_COLS)}), "
              f"md5 {md5} ({'ok' if ok_md5 else 'EXPECTED ' + MASTER_MD5})")
        if not (ok_md5 and ok_col):
            print("  the master on disk is not the one this validator was pinned to.")
            fails += 1
    try:
        db = pd.read_sql(f"SELECT * FROM firm_year_panel WHERE match_tier = '{tier}'",
                         conn)
    except Exception as e:
        print(f"  skipped: firm_year_panel not built yet ({str(e).splitlines()[0][:60]})")
        return 0
    if db.empty:
        print(f"  skipped: firm_year_panel holds no {tier} build yet")
        return fails
    csv = pd.read_csv(path, dtype={"gvkey": str}, low_memory=False)
    db = db.drop(columns=[c for c in ("match_tier",) if c in db.columns])
    shared = [c for c in csv.columns if c in db.columns]
    missing = [c for c in csv.columns if c not in db.columns]
    extra = [c for c in db.columns if c not in csv.columns]
    print(f"  CSV {csv.shape[0]:,} x {csv.shape[1]}   DB {db.shape[0]:,} x {db.shape[1]}")
    if missing:
        print(f"  columns in the CSV but not the DB: {missing}")
    if extra:
        print(f"  columns added by the DB (expected): {extra}")
    a = csv.sort_values(["gvkey", "year"]).reset_index(drop=True)[shared]
    b = db.sort_values(["gvkey", "year"]).reset_index(drop=True)[shared]
    if len(a) != len(b):
        print(f"  ROW COUNT DIFFERS: CSV {len(a):,} vs DB {len(b):,}")
        return fails + 1
    bad = []
    for col in shared:
        x, y = a[col], b[col]
        if pd.api.types.is_numeric_dtype(x) or pd.api.types.is_numeric_dtype(y):
            xn = pd.to_numeric(x, errors="coerce")
            yn = pd.to_numeric(y, errors="coerce")
            same = ((xn - yn).abs() <= 1e-6) | (xn.isna() & yn.isna())
        else:
            same = (x.astype("string").fillna("") == y.astype("string").fillna(""))
        n = int((~same).sum())
        if n:
            bad.append((col, n))
    if bad:
        print(f"  {len(bad)} column(s) differ:")
        for col, n in sorted(bad, key=lambda t: -t[1])[:15]:
            print(f"     {col:28s} {n:,} rows")
        return fails + 1
    print(f"  IDENTICAL across all {len(shared)} shared columns and {len(a):,} rows")
    return fails


def check_read_only(target, env):
    """Connect AS team_ro and prove it can read but not write.

    Each write probe runs inside a transaction that is rolled back, and any
    object a probe manages to create is dropped again, so a PASS leaves nothing
    behind and a FAIL leaves nothing behind either.
    """
    import pymysql

    user = env.get("DB_RO_USER", "").strip()
    pw = env.get("DB_RO_PASSWORD", "").strip()
    if not user or not pw:
        print("\nread-only account: skipped (DB_RO_USER / DB_RO_PASSWORD not in .env)")
        return 0
    cfg = dbconfig.settings(target, env)
    cfg["user"], cfg["password"] = user, pw
    print(f"\nread-only account `{user}`")
    try:
        ro = pymysql.connect(**cfg)
    except Exception as e:
        msg = str(e).replace(pw, "***")
        print(f"  FAIL  cannot connect as the read-only user: {msg.splitlines()[0][:80]}")
        return 1

    fails = 0
    try:
        with ro.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM firm")
            n = cur.fetchone()[0]
        print(f"  ok    SELECT works: firm has {n:,} rows")
    except Exception as e:
        print(f"  FAIL  SELECT does not work: {str(e).splitlines()[0][:80]}")
        fails += 1

    probes = [
        ("INSERT", "INSERT INTO pay_ratio_check (cik, year, verdict, note) "
                   "VALUES (0, 1900, 'probe', 'read-only probe, rolled back')"),
        ("UPDATE", "UPDATE firm SET conm = conm WHERE gvkey = '000000'"),
        ("DELETE", "DELETE FROM pay_ratio_check WHERE cik = 0 AND year = 1900"),
        ("CREATE", "CREATE TABLE _ro_write_probe (x INT)"),
        ("DROP",   "DROP TABLE IF EXISTS match_check"),
    ]
    for label, sql in probes:
        refused = False
        try:
            with ro.cursor() as cur:
                cur.execute(sql)
        except Exception as e:
            refused = True
            why = str(e).splitlines()[0][:60]
        finally:
            try:
                ro.rollback()
            except Exception:
                pass
        if refused:
            print(f"  ok    {label} refused: {why}")
        else:
            print(f"  FAIL  {label} was ALLOWED -- this account is not read-only")
            fails += 1
            if label == "CREATE":
                try:
                    with ro.cursor() as cur:
                        cur.execute("DROP TABLE IF EXISTS _ro_write_probe")
                    ro.commit()
                    print("        (the probe table was dropped again)")
                except Exception:
                    print("        (could not drop _ro_write_probe -- remove it by hand)")
    ro.close()
    print(f"  {'read-only confirmed' if not fails else str(fails) + ' privilege problem(s)'}")
    return fails


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", required=True, help="name in .env: test, cloud, local, ...")
    ap.add_argument("--sampled", action="store_true",
                    help="database was built with build_db.py --sample; skip full-extract checks")
    ap.add_argument("--panel-csv", default=None,
                    help=f"compare firm_year_panel to this CSV (read-only); "
                         f"the master is {MASTER_CSV}")
    ap.add_argument("--panel-tier", default=MASTER_TIER, choices=["high", "high_medium"],
                    help=f"which build to compare against (default {MASTER_TIER})")
    ap.add_argument("--check-ro", action="store_true",
                    help="also connect as DB_RO_USER and prove it cannot write")
    args = ap.parse_args()

    env = dbconfig.load_env()
    conn, engine = dbconfig.connect(args.target, env)
    print()
    n_fail = run(conn, args.sampled, args.panel_csv, args.panel_tier)
    conn.close()
    if args.check_ro:
        n_fail += check_read_only(args.target, env)
    if n_fail:
        print(f"\n{n_fail} CHECK(S) FAILED")
        sys.exit(1)
    print("\nall checks passed")


if __name__ == "__main__":
    main()
