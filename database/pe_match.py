"""
DS Capstone: match Capital IQ PE deal targets to gvkey  ->  pe_deal_firm

RUN
    .venv/bin/python db/pe_match.py

The Capital IQ export names deal targets in free text with no company ID, so
the targets have to be matched by name the same way OSHA workplaces were. This
script imports the cleaner, the reference names and the rules straight out of
osha_match.py rather than copying them, so "high" means the same thing here as
it does for OSHA and a fix to the cleaner reaches both.

WHICH DEALS QUALIFY
    A deal counts only if a PE_FIRMS buyout/growth firm appears in the BUYERS
    column (SPTR 324281). In this export:
        buyers    = the acquirer. For a take-private the PE firm sits here.
                    First Data 2007 -> Kohlberg Kravis Roberts.
        investors = the pre-deal or selling side. For an exit the PE firm sits
                    here instead: First Data 2019 -> buyer Fiserv, investor KKR.
    Restricting to buyers therefore captures PE going IN, which is what
    pe_backed_to_date is meant to measure. Investor-side-only deals are counted
    and reported but NOT written as matches -- they mostly mark PE going OUT.
    PE_FIRMS is read from build_panel.py so there is one copy of that list.

WHAT A MATCH MEANS -- read before using this
    The rules inherited from osha_match.py match a name against parent company
    names AND subsidiary names, and those two mean very different things here:
        exact_parent / prefix_parent -> the target IS the S&P 1500 firm.
            "Blackstone bought Firm X."           -> the firm became PE-backed
        exact_subsidiary             -> the target is a UNIT of the firm.
            "Blackstone bought a division of X."  -> the firm did NOT
    Only the first kind supports "this firm was PE-backed in year Y". The
    `semantics` column separates them and the summary counts them apart.

WRITES
    data/matched/pe_deals_matched.csv   every qualifying deal with its match
    data/matched/pe_deal_firm.csv       the pe_deal_firm table rows
    docs/pe_match_handcheck.xlsx        the 50 largest matched deals to check

READS ONLY from data/. Nothing existing is modified.
"""
import argparse
import re
import sys
from pathlib import Path
from urllib.parse import quote_plus

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import osha_match as om          # cleaner, reference names, matching rules

DATA = ROOT / "data"
OUT = DATA / "matched"
DOCS = ROOT / "docs"


def pe_firm_regex():
    """The buyout / growth-equity list from build_panel.py, read from the script
    so the two can never disagree. Non-capturing so str.contains stays quiet."""
    body = (ROOT / "build_panel.py").read_text().split("PE_FIRMS = [", 1)[1].split("]", 1)[0]
    names = re.findall(r'"([^"]+)"', body)
    return names, re.compile(r"\b(?:" + "|".join(re.escape(n) for n in names) + r")\b")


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

def matched_firms(text, rx):
    out = []
    for item in str(text).split(";") if pd.notna(text) else []:
        name = item.split("(")[0].strip()
        if rx.search(name):
            out.append(name)
    return list(dict.fromkeys(out))


def main(refresh=False):
    names, rx = pe_firm_regex()
    print(f"PE_FIRMS: {len(names)} buyout/growth names from build_panel.py")

    d = pd.read_excel(DATA / "PE_Capital_IQ.xlsx", header=4, dtype=str)
    d.columns = ["target_name", "transaction_id", "ann_date", "status", "transaction_value",
                 "buyers", "investors", "target_entity", "geography", "pe_involvement",
                 "value2"][:len(d.columns)]
    d = d[d.target_name.notna() & d.transaction_id.notna()].copy()
    ann = announced(d.ann_date)
    d["announced_date"] = ann.dt.strftime("%Y-%m-%d")
    d["announced_year"] = ann.dt.year
    if d.announced_year.isna().all():
        raise SystemExit("every announced date failed to parse -- check the export layout")
    print(f"announced dates parsed: {d.announced_year.notna().sum():,} of {len(d):,}"
          f"  ({d.announced_year.min():.0f}-{d.announced_year.max():.0f})")
    d["value_musd"] = pd.to_numeric(d.transaction_value, errors="coerce")
    print(f"deals in the export: {len(d):,}")

    buyer_pe = d.buyers.fillna("").str.contains(rx)
    inv_pe = d.investors.fillna("").str.contains(rx)
    print(f"   a PE_FIRMS name in buyers    : {buyer_pe.sum():,}   <- used")
    print(f"   in investors only (PE exits) : {(inv_pe & ~buyer_pe).sum():,}   <- reported, not matched")

    q = d[buyer_pe].copy()
    q["pe_buyers"] = [", ".join(matched_firms(t, rx)) for t in q.buyers]
    print(f"qualifying deals: {len(q):,}  ({q.announced_year.min():.0f}-{q.announced_year.max():.0f})")

    parent, sub, firm = om.build_reference()
    print(f"reference: {len(parent):,} parent names, {len(sub):,} subsidiary names")

    # No NAICS on a deal row, so match_names falls back to its no-industry path:
    # a prefix match needs a multi-word name of 12+ characters to reach high.
    m = om.match_names(q, "target_name", "announced_year", None, parent, sub, firm)
    hit = m[m.gvkey.notna()].copy()
    hit["semantics"] = hit.match_rule.map(
        {"exact_parent": "firm_itself", "prefix_parent": "firm_itself",
         "exact_subsidiary": "unit_of_firm"})
    print(f"\nmatched {len(hit):,} of {len(q):,} qualifying deals "
          f"({len(hit)/len(q):.1%}) to {hit.gvkey.nunique():,} firms")

    print("\nby rule and confidence:")
    t = (hit.groupby(["semantics", "match_rule", "confidence"])
            .agg(deals=("transaction_id", "size"), firms=("gvkey", "nunique"),
                 value_busd=("value_musd", lambda s: round(s.sum() / 1000, 1))).reset_index())
    print(t.to_string(index=False))

    print("\nby semantics:")
    for sem, g in hit.groupby("semantics"):
        print(f"   {sem:14s} {len(g):>5,} deals  {g.gvkey.nunique():>4} firms  "
              f"${g.value_musd.sum()/1000:>7,.1f}B")

    # ---- timing context: the deal date against the firm's own Compustat window
    # This is the ownership-timing error class that cost the OSHA medium tier:
    # the name matches, but the deal belongs to a different era of that company.
    # The two directions read very differently:
    #   after_last_year is usually CORRECT. A firm taken private stops filing, so
    #     the buyout lands just after its last fiscal year (Walgreens 2025 / last
    #     2024, Ultimate Software 2019 / last 2018). A take-private signature.
    #   before_first_year is the dangerous one. Compustat starts at fiscal 2009
    #     here, so these are often a historical deal matched to a modern namesake
    #     (the 1988 RJR Nabisco buyout landing on today's Reynolds American).
    #     Left in, one such row sets pe_backed_to_date for every panel year.
    fund = pd.read_csv(ROOT / "data" / "wrds" / "compustat_funda.csv",
                       dtype={"gvkey": str}, usecols=["gvkey", "fyear"], low_memory=False)
    win = (fund.dropna(subset=["fyear"]).groupby("gvkey").fyear.agg(["min", "max"])
               .rename(columns={"min": "cs_first_year", "max": "cs_last_year"}).reset_index())
    hit = hit.merge(win, on="gvkey", how="left")
    hit["timing"] = "inside_compustat_window"
    hit.loc[hit.announced_year > hit.cs_last_year, "timing"] = "after_last_year"
    hit.loc[hit.announced_year < hit.cs_first_year, "timing"] = "before_first_year"

    print("\ntiming of the deal against the firm's own Compustat years:")
    print(pd.crosstab(hit.semantics, hit.timing).to_string())
    usable = hit[(hit.announced_year >= 2009) & (hit.semantics == "firm_itself")
                 & (hit.confidence == "high") & (hit.status == "Completed")]
    print(f"\ncompleted, 2009+, firm_itself, high tier -> {len(usable):,} deals, "
          f"{usable.gvkey.nunique():,} firms, ${usable.value_musd.sum() / 1000:,.1f}B")
    print("   that is the subset I would feed the panel flags -- confirm before I build them")

    keep = ["transaction_id", "target_name", "announced_date", "announced_year", "status",
            "value_musd", "pe_buyers", "buyers", "investors", "gvkey", "firm_name",
            "matched_name", "match_rule", "name_used", "confidence", "semantics",
            "cs_first_year", "cs_last_year", "timing"]
    OUT.mkdir(parents=True, exist_ok=True)
    hit[keep].sort_values("value_musd", ascending=False).to_csv(
        OUT / "pe_deals_matched.csv", index=False)

    # the pe_deal_firm table itself
    tbl = (hit[["transaction_id", "gvkey", "match_rule", "matched_name", "name_used",
                "confidence"]].drop_duplicates(["transaction_id", "gvkey"]))
    tbl.to_csv(OUT / "pe_deal_firm.csv", index=False)
    print(f"\nwrote {OUT/'pe_deals_matched.csv'} ({len(hit):,} rows)")
    print(f"wrote {OUT/'pe_deal_firm.csv'} ({len(tbl):,} rows)")

    # ---- hand-check sample: the 50 largest matched deals --------------------
    s = (hit.sort_values("value_musd", ascending=False).head(50).reset_index(drop=True))
    s.insert(0, "row_no", range(1, len(s) + 1))
    sheet = s[["row_no", "target_name", "announced_date", "value_musd", "pe_buyers",
               "firm_name", "matched_name", "cs_first_year", "cs_last_year", "timing",
               "match_rule", "semantics", "confidence"]].copy()
    sheet.columns = ["Row", "PE deal target", "Announced", "Deal value ($M)", "PE buyer(s)",
                     "Matched company", "Matched through this name",
                     "First Compustat year", "Last Compustat year", "timing",
                     "rule", "semantics", "tier"]
    # Build the whole URL in Python and percent-encode it here. The previous
    # version composed it in the cell with ENCODEURL(), which does not exist in
    # Excel for Mac -- every Search cell rendered #NAME?. A plain HYPERLINK to a
    # literal URL works in Excel for Mac, Excel for Windows and Google Sheets.
    # The doubled quotes are Excel's escape for a quote inside a formula string.
    sheet.insert(5, "Search", [
        '=HYPERLINK("https://www.google.com/search?q='
        + quote_plus(f"{t} {c}").replace('"', '""')
        + '","Search")'
        for t, c in zip(sheet["PE deal target"].astype(str),
                        sheet["Matched company"].astype(str))])
    sheet["Correct? (Yes/No/Unsure)"] = ""
    sheet["Is the TARGET the company itself, or a unit of it? (Company/Unit)"] = ""
    sheet["Note"] = ""
    DOCS.mkdir(parents=True, exist_ok=True)
    path = DOCS / "pe_match_handcheck.xlsx"
    # NEVER clobber a hand-check that has been filled in. The completed workbook
    # is the only copy of someone's judgement; regenerating it would erase 50
    # answered rows and cannot be undone. --refresh-handcheck is the deliberate
    # way to replace it, and it says so before doing it.
    if path.exists() and not refresh:
        print(f"\nkept the existing {path.name} -- NOT regenerated.")
        print("   It may hold completed answers. Pass --refresh-handcheck to replace it.")
        return hit
    if path.exists():
        print(f"\n--refresh-handcheck: REPLACING {path.name}, any answers in it are lost")
    with pd.ExcelWriter(path, engine="openpyxl") as xw:
        instr = pd.DataFrame({"PE deal match hand-check": [
            "", "Goal: check whether each PE deal target was matched to the right S&P 1500 company,",
            "and whether the deal was for the COMPANY ITSELF or just a unit of it.", "",
            "For each row answer two things:",
            "  Correct?  Yes = the matched company is the right company for this target name",
            "            No  = a different business that happens to share a name or a word",
            "            Unsure = cannot tell", "",
            "  Company/Unit?  Company = the PE firm bought (or invested in) the whole company",
            "                 Unit    = the PE firm bought a division, brand or subsidiary of it",
            "",
            "This second question matters more than it looks. Only 'Company' deals mean the firm",
            "itself became PE-backed. A 'Unit' deal says a PE firm bought a piece of the company,",
            "which is not the same thing and should not set pe_backed_to_date.", "",
            "The two Compustat year columns and 'timing' are there to help:",
            "  after_last_year   usually RIGHT. A firm taken private stops filing, so the deal",
            "                    lands just after its last fiscal year. A buyout signature.",
            "  before_first_year the one to distrust. Compustat starts at fiscal 2009 here, so",
            "                    these are often an old deal matched to a modern namesake.",
            "  inside_compustat_window  the firm was still filing, which fits a minority or",
            "                    growth investment better than a take-private.", "",
            "These are the 50 largest matched deals by transaction value, so they carry the most",
            "weight in any PE-by-year flag. The rule, semantics and tier columns are shown here",
            "on purpose -- this check is about meaning, not a blind accuracy test.", "",
            f"Deals checked: {len(sheet)} of {len(hit):,} matched, "
            f"${s.value_musd.sum()/1000:,.1f}B of ${hit.value_musd.sum()/1000:,.1f}B total value.",
        ]})
        instr.to_excel(xw, sheet_name="Instructions", index=False)
        sheet.to_excel(xw, sheet_name="50 largest", index=False)
        t.to_excel(xw, sheet_name="Summary", index=False)
    print(f"wrote {path} (50 largest deals, "
          f"${s.value_musd.sum()/1000:,.1f}B of ${hit.value_musd.sum()/1000:,.1f}B)")
    return hit


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--refresh-handcheck", action="store_true",
                    help="replace docs/pe_match_handcheck.xlsx, discarding any answers in it")
    main(refresh=ap.parse_args().refresh_handcheck)
