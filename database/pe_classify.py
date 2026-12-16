"""
DS Capstone: PROPOSAL -- split PE_FIRMS, and decide which deals feed the flags

RUN
    .venv/bin/python db/pe_classify.py

This writes review artifacts only. It does NOT build the panel flags and does
NOT modify pe_deal_firm. Nothing is final until Sam approves the split and
returns docs/pe_match_handcheck.xlsx.

WRITES
    docs/pe_firms_split.csv     the buyout / growth split, for approval
    docs/pe_pre2009_review.csv  every pre-2009 deal, kept or dropped, with why
    docs/pe_flag_inputs.csv     the deals that would feed each flag

------------------------------------------------------------------------------
WHY THE SPLIT NEEDS TWO LEVELS
    Matching on the house name alone misclassifies growth and venture money as
    buyout money, because the big buyout houses run growth arms whose names
    contain the parent's: 109 matched deals come in through "Bain Capital
    Ventures" (36), "TPG Growth" (24), "Carlyle Venture Partners" (6),
    "Warburg Pincus Ventures" (7), "EQT Ventures", "KKR Next Generation
    Technology Growth Fund", "CVC Capital Growth Investors". So:
      1. a firm-level list separates growth houses from buyout houses, and
      2. an entity-level override reclassifies any buyer vehicle whose own name
         says Venture or Growth, whichever house it belongs to.
    A deal with both kinds of buyer counts as a buyout: the control acquirer is
    what the flag is about.

WHY THE PRE-2009 TEST IS TWO-SIDED
    My first attempt kept only deals announced shortly BEFORE a firm's IPO.
    That was wrong and would have dropped the largest genuine buyouts in the
    data, because a public-to-private LBO has its IPO date BEFORE the deal by
    construction: First Data 2007 (IPO 1992, $26.3B), Hertz 2005 (IPO 1997),
    CDW 2007 (IPO 1993), Avaya 2007 (IPO 2000), Getty Images 2008 (IPO 1996).
    The real question is not "how recent" but "did this deal belong to THIS
    company, or to a predecessor whose name Capital IQ has back-stamped with
    the modern successor's name". That is what puts the 1988 RJR Nabisco LBO
    under today's Reynolds American. So the test is directional:
      announced >= ipo                 -> KEEP, a deal of an already-listed firm
      0 < ipo - announced <= 10        -> KEEP, bought private then listed
      ipo - announced > 10             -> DROP, predates the listing by over a
                                          decade, so almost certainly a
                                          predecessor entity
    RJR Nabisco 1988 against Reynolds American's 1999 listing is an 11-year
    gap, so it drops. Laureate 2007/2017 (10) and Boise Cascade 2004/2013 (9)
    survive, which is correct -- both are real buyout-then-IPO cycles.
    49 pre-2009 deals have no ipodate, so no test can run; they are KEPT and
    flagged review_no_ipodate for Sam to read.
------------------------------------------------------------------------------
"""
import re
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DATA = ROOT / "data"
DOCS = ROOT / "docs"

# Growth-equity and venture houses. Everything else in PE_FIRMS is treated as a
# buyout house. These five raise growth funds as their main business rather than
# control buyout funds.
GROWTH_FIRMS = ["Insight Partners", "Insight Venture", "General Atlantic",
                "Summit Partners", "TA Associates"]

# Houses that raise both buyout and non-buyout capital, ruled BUYOUT by Sam on
# 2026-11-06. Their growth and venture vehicles are still reclassified by the
# entity-level override below, so "Warburg Pincus Ventures L.P." counts as
# growth while "Warburg Pincus LLC" counts as buyout.
BUYOUT_BY_RULING = {
    "Warburg Pincus": "hybrid growth/buyout house; ruled buyout",
    "Partners Group": "secondaries and fund-of-funds as well as buyout; ruled buyout",
    "Ares Management": "credit-heavy as well as buyout; ruled buyout",
}

# Any buyer vehicle whose own name says Venture or Growth is growth money even
# when its parent is a buyout house.
GROWTH_ENTITY = re.compile(r"\b(?:Ventures?|Growth)\b", re.I)

# A prefix_parent match whose target name reads like a division is a unit of the
# firm, not the firm. exact_parent cannot have this problem: the cleaned name
# equals the firm's own name.
DIVISION = re.compile(r"\b(?:division|divisions|business(?:es)?|unit|operations|assets|"
                      r"segment|portfolio|subsidiar\w*|certain|facility|facilities|"
                      r"product line)\b", re.I)

MAX_PRE_IPO_GAP = 10     # years a firm may sit in PE hands before listing

# A few deals were matched to the WRONG FIRM, not merely mis-tiered, so the
# gvkey has to be corrected before the verdict below can mean anything: an
# "include" on its own would feed the wrong firm straight into the flags.
# Keyed on transaction_id -> the right gvkey.
REASSIGN = {
    # Apax took Kinetic Concepts private in 2011 and it became Acelity Holdings
    # (gvkey 014555, Compustat 2009-2014). Our matcher landed on 3M (007435)
    # because 3M lists "Kinetic Concepts Inc" as a subsidiary for 2020-2024,
    # having bought Acelity in 2019 -- the deal is eight years earlier. The year
    # window had correctly held that match at medium; this says which firm the
    # deal actually belongs to. Found by reconciling against Tommy's build.
    "SPTRD390910": ("014555", "Kinetic Concepts was renamed Acelity after the 2011 "
                              "Apax buyout; 3M only bought it in 2019"),
}

# Hand-check overrides, from docs/pe_match_handcheck.xlsx (50 largest matched
# deals, completed 2026-11-06). Keyed on transaction_id, which is stable.
# The automatic filter scored precision 37/40 and recall 37/39 on those rows;
# these five are where it was wrong, and the verdict here wins.
HANDCHECK = {
    # --- the filter wrongly included these -----------------------------------
    "SPTRD574008": ("exclude", "1988 KKR buyout of RJR Nabisco; Reynolds American "
                               "was formed in 2004, so this is a predecessor entity"),
    "SPTRO4579204": ("exclude", "Apollo's nonvoting minority went into the subsidiary "
                                "ONEOK Holdings LLC, not into ONEOK Inc"),
    "SPTRD126324": ("exclude", "Cerberus bought 51% of GM's finance arm GMAC; "
                               "GM itself was not PE-backed"),
    # --- the filter wrongly excluded these: renames the rules cannot see -----
    "SPTRD127962": ("include", "same company: Clear Channel was renamed iHeartMedia, "
                               "so the 2006 Bain/THL buyout is of the firm itself"),
    "SPTRD1892768": ("include", "same company: Stamps.com was renamed Auctane after "
                                "the 2021 Thoma Bravo buyout"),
    "SPTRD390910": ("include", "same company: Kinetic Concepts was renamed Acelity "
                               "after the 2011 Apax buyout (gvkey corrected above)"),
}

# Hand-check row 26 (Uber 2017) was initially overridden to growth-only and that
# override was removed on Sam's instruction: under the approved definition of
# pe_backed_to_date -- an equity investment from a buyout firm, minority or
# control -- TPG Capital, L.P. in that round makes it a buyout-firm investment.
# It is now treated by the ordinary rule, like the other mixed-buyer deals where
# a buyout vehicle invests alongside a growth house.


def pe_firms():
    body = (ROOT / "build_panel.py").read_text().split("PE_FIRMS = [", 1)[1].split("]", 1)[0]
    return re.findall(r'"([^"]+)"', body)


def main():
    names = pe_firms()
    buyout = [n for n in names if n not in GROWTH_FIRMS]
    print(f"PE_FIRMS: {len(names)} names -> {len(buyout)} buyout, {len(GROWTH_FIRMS)} growth")

    d = pd.read_csv(DATA / "matched" / "pe_deals_matched.csv", dtype={"gvkey": str})
    comp = pd.read_csv(DATA / "wrds" / "compustat_company.csv",
                       dtype=str, usecols=["gvkey", "ipodate"])
    d = d.merge(comp, on="gvkey", how="left")
    d["ipo_year"] = pd.to_numeric(d.ipodate.str.slice(0, 4), errors="coerce")

    # ---- classify each deal's buyer side ----------------------------------
    def side(buyers):
        has_buyout = has_growth = False
        for item in str(buyers).split(";"):
            ent = item.split("(")[0].strip()
            for f in names:
                if re.search(r"\b" + re.escape(f) + r"\b", ent):
                    if f in GROWTH_FIRMS or GROWTH_ENTITY.search(ent):
                        has_growth = True
                    else:
                        has_buyout = True
        return "buyout" if has_buyout else ("growth" if has_growth else "none")

    d["buyer_side"] = d.buyers.apply(side)
    print("\nbuyer side of the 1,189 matched deals:")
    print(d.buyer_side.value_counts().to_string())

    # ---- semantics, corrected ---------------------------------------------
    d["is_division_name"] = (d.match_rule == "prefix_parent") & d.target_name.str.contains(
        DIVISION, na=False, regex=True)
    d["semantics_final"] = d.semantics.where(~d.is_division_name, "unit_of_firm")
    moved = int(d.is_division_name.sum())
    print(f"\nprefix_parent deals renamed unit_of_firm (target names a division): {moved}")

    # ---- plausibility -----------------------------------------------------
    def verdict(r):
        if r.announced_year >= 2009:
            return "keep", "announced 2009+, inside the panel era"
        if pd.isna(r.ipo_year):
            return "keep", "review_no_ipodate: no IPO date, no test possible"
        gap = r.ipo_year - r.announced_year
        if r.announced_year >= r.ipo_year:
            return "keep", f"deal of an already-listed firm (listed {r.ipo_year:.0f})"
        if gap <= MAX_PRE_IPO_GAP:
            return "keep", f"bought private then listed {gap:.0f}y later"
        return "drop", (f"predates the firm's {r.ipo_year:.0f} listing by {gap:.0f}y "
                        f"-- likely a predecessor entity")

    v = d.apply(verdict, axis=1, result_type="expand")
    d["plausible"], d["reason"] = v[0], v[1]

    # ---- what would feed each flag ----------------------------------------
    # correct the firm BEFORE anything is classified
    conm = pd.read_csv(DATA / "wrds" / "compustat_company.csv",
                       dtype=str, usecols=["gvkey", "conm"]).set_index("gvkey")["conm"]
    for tid, (gv, why) in REASSIGN.items():
        hit = d.transaction_id.eq(tid)
        if not hit.any():
            print(f"   note: reassign target {tid} is not in the matched deals")
            continue
        was = d.loc[hit, "gvkey"].iloc[0]
        d.loc[hit, "gvkey"] = gv
        d.loc[hit, "firm_name"] = conm.get(gv, "")
        d.loc[hit, "semantics"] = "firm_itself"
        d.loc[hit, "match_rule"] = "handcheck_reassign"
        print(f"   reassigned {tid}: gvkey {was} -> {gv} ({why})")

    d["handcheck"] = d.transaction_id.map(lambda t: HANDCHECK.get(t, ("", ""))[0])
    d["handcheck_why"] = d.transaction_id.map(lambda t: HANDCHECK.get(t, ("", ""))[1])
    auto = ((d.status == "Completed") & (d.semantics_final == "firm_itself")
            & (d.confidence == "high") & (d.plausible == "keep"))
    # the hand-check wins in both directions
    base = (auto | d.handcheck.eq("include")) & ~d.handcheck.eq("exclude")
    d["feeds"] = "none"
    d.loc[base & (d.buyer_side == "buyout"), "feeds"] = "buyout_flags"
    d.loc[base & (d.buyer_side == "growth"), "feeds"] = "growth_flag"
    print(f"\nhand-check overrides applied: "
          f"{int(d.handcheck.eq('exclude').sum())} excluded, "
          f"{int(d.handcheck.eq('include').sum())} included")

    print("\n" + "=" * 70)
    print("WHAT WOULD FEED EACH FLAG (completed, firm_itself, high tier, plausible)")
    print("=" * 70)
    for f, label in [("buyout_flags", "pe_backed_to_date + pe_deal_past_5y"),
                     ("growth_flag", "pe_growth_to_date")]:
        g = d[d.feeds == f]
        print(f"{label:38s} {len(g):>4} deals  {g.gvkey.nunique():>4} firms  "
              f"${g.value_musd.sum() / 1000:>7,.1f}B")
    print(f"{'excluded':38s} {int((d.feeds == 'none').sum()):>4} deals")

    # ---- the artifacts -----------------------------------------------------
    DOCS.mkdir(exist_ok=True)
    split = pd.DataFrame({"pe_firm": names})
    split["classification"] = ["growth" if n in GROWTH_FIRMS else "buyout" for n in names]
    split["note"] = [BUYOUT_BY_RULING.get(n, "") for n in names]
    counts = d.copy()
    per = []
    for n in names:
        hit = counts[counts.buyers.fillna("").str.contains(r"\b" + re.escape(n) + r"\b", regex=True)]
        per.append((len(hit), round(hit.value_musd.sum() / 1000, 1)))
    split["matched_deals"] = [p[0] for p in per]
    split["matched_value_busd"] = [p[1] for p in per]
    split = split.sort_values(["classification", "matched_deals"], ascending=[True, False])[
        ["pe_firm", "classification", "note", "matched_deals", "matched_value_busd"]]
    split.to_csv(DOCS / "pe_firms_split.csv", index=False)

    pre = d[d.announced_year < 2009].sort_values(
        ["plausible", "value_musd"], ascending=[True, False])
    # announced_date, not just the year: build_panel.py's fiscal-year windows
    # run from one fiscal year end to the next, so they need the actual date.
    cols = ["plausible", "reason", "target_name", "announced_date", "announced_year",
            "status", "value_musd",
            "pe_buyers", "buyer_side", "firm_name", "gvkey", "ipo_year", "match_rule",
            "semantics_final", "confidence", "handcheck", "handcheck_why", "feeds",
            "transaction_id"]
    pre[cols].to_csv(DOCS / "pe_pre2009_review.csv", index=False)
    d[d.feeds != "none"][cols].to_csv(DOCS / "pe_flag_inputs.csv", index=False)

    uber = d[(d.target_name.str.contains("Uber Technologies", na=False))
             & (d.announced_year == 2017)]
    if len(uber):
        print(f"\nUber 2017 (TPG Capital in a mixed-buyer round): "
              f"buyer_side={uber.buyer_side.iloc[0]}, feeds={uber.feeds.iloc[0]}")

    noipo = pre[(pre.plausible == "keep")
                & pre.reason.str.startswith("review_no_ipodate")
                & (pre.feeds == "buyout_flags")]
    noipo.sort_values("value_musd", ascending=False)[cols].to_csv(
        DOCS / "pe_pre2009_no_ipodate.csv", index=False)
    print(f"wrote {DOCS/'pe_pre2009_no_ipodate.csv'} ({len(noipo)} kept-and-flagged deals)")

    print(f"\npre-2009 deals: {len(pre)} total -> "
          f"{int((pre.plausible == 'keep').sum())} kept, "
          f"{int((pre.plausible == 'drop').sum())} dropped")
    print(f"   of the kept, {int((pre.reason.str.startswith('review_no_ipodate')).sum())} "
          f"could not be tested (no ipodate) and need your eye")
    print(f"\nwrote {DOCS/'pe_firms_split.csv'}")
    print(f"wrote {DOCS/'pe_pre2009_review.csv'}")
    print(f"wrote {DOCS/'pe_flag_inputs.csv'}")
    return d, pre


if __name__ == "__main__":
    main()
