"""
DS Capstone: match OSHA and wage-hour records to S&P 1500 firms

OSHA records carry a workplace name but no company ID. This script standardizes
names on both sides and links each private-sector workplace to a firm (gvkey).

RUN (from the DS_Capstone folder, after wrds_pull.py and osha_filter.py)
    .venv/bin/python osha_match.py

HOW A WORKPLACE GETS MATCHED (first rule that hits wins)
    1 exact_parent       cleaned name equals the firm's own name
    2 exact_subsidiary   cleaned name equals one of the firm's subsidiaries
                         (SEC Exhibit 21), in a year the firm listed it if possible
    3 prefix_parent      cleaned name starts with the firm's name
                         ("WALMART SUPERCENTER 1234" -> WALMART)

CONFIDENCE
    high     exact parent name; multi-word subsidiary name in a year the firm
             listed it; multi-word starts-with match in an industry the firm is
             known to operate in
    medium   one-word starts-with match in a known industry; subsidiary match
             that is one word or outside the years the firm listed it (not both)
    low      starts-with match in an unrelated industry; one-word subsidiary
             name outside its listing years; or any match made only on a trade
             name ("ABC LLC DBA MCDONALDS"), since that is usually a franchisee
The firm-year file uses high + medium only.

OUTPUT (data/matched/)
    osha_inspections_matched.csv   matched inspections with gvkey + confidence
    osha_violations_matched.csv    their citations (withdrawn citations dropped)
    osha_injuries_matched.csv      injured workers at matched firms
    whd_cases_matched.csv          matched wage and hour cases
    osha_firm_year.csv             one row per firm per year: counts and penalties
    match_summary.csv              how many records each rule matched
    match_review_sample.csv        random sample to check by hand
    unmatched_top_names.csv        biggest unmatched names, to spot misses
"""

import re
import time
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
WRDS = HERE / "data" / "wrds"
OSHA = HERE / "data" / "osha" / "filtered"
OUT = HERE / "data" / "matched"
REVIEW_PER_RULE = 60        # rows per rule in the hand-check sample
KEEP = ["high", "medium"]   # confidence levels used in the firm-year file

# ----------------------------------------------------------------------------
# Name cleaning
# ----------------------------------------------------------------------------
ABBREV = {
    "INTL": "INTERNATIONAL", "MFG": "MANUFACTURING", "HLDGS": "HOLDINGS", "HLDG": "HOLDINGS",
    "COS": "COMPANIES", "INDS": "INDUSTRIES", "SVCS": "SERVICES", "SVC": "SERVICES",
    "FINL": "FINANCIAL", "NATL": "NATIONAL", "AMER": "AMERICAN", "PPTYS": "PROPERTIES",
    "PRODS": "PRODUCTS", "SYS": "SYSTEMS", "ASSOC": "ASSOCIATES", "BK": "BANK",
    "RLTY": "REALTY", "GRP": "GROUP", "CTR": "CENTER", "MGMT": "MANAGEMENT",
    "ENTMT": "ENTERTAINMENT", "PHARMACEUTCLS": "PHARMACEUTICALS", "ELEC": "ELECTRIC",
    "COMMUNICATNS": "COMMUNICATIONS", "TRANSN": "TRANSPORTATION", "STRS": "STORES",
    "TECHNOLOGIES": "TECH", "TECHNOLOGY": "TECH", "LABORATORIES": "LABS",
    "INCORPORATED": "INC", "CORPORATION": "CORP", "COMPANY": "CO", "LIMITED": "LTD",
    "WAL MART": "WALMART",
}
DROP_WORDS = {"INC", "CORP", "CO", "COMPANIES", "LLC", "LP", "LLP", "LTD", "PLC",
              "HOLDINGS", "GROUP", "THE", "COM"}
# one-word names too common to trust in a starts-with match
GENERIC = {"AMERICAN", "NATIONAL", "GENERAL", "UNITED", "FIRST", "SOUTHERN", "WESTERN",
           "EASTERN", "NORTHERN", "CENTRAL", "PACIFIC", "ATLANTIC", "INTERNATIONAL",
           "GLOBAL", "SERVICES", "MANAGEMENT", "CONSTRUCTION", "ENTERPRISES", "INDUSTRIES",
           "PROPERTIES", "CITY", "STATE", "COUNTY", "PREMIER", "ALLIED", "QUALITY",
           "SUPERIOR", "STANDARD", "UNIVERSAL", "ADVANCED", "MODERN", "CUSTOM", "TOTAL",
           "PRECISION", "INTEGRATED", "PROGRESSIVE", "PIONEER", "LIBERTY", "SUMMIT",
           "CROWN", "EAGLE", "PATRIOT", "HERITAGE", "FRONTIER", "MERIDIAN", "ENTERPRISE",
           "DIAMOND", "TARGET", "APPLE", "ORANGE", "DELTA", "CENTURY", "REPUBLIC",
           "ALLIANCE", "COLUMBIA", "KEY", "BALL", "GAP", "BLOCK", "SQUARE", "CHASE",
           "MATSON", "MARCUS", "GRAHAM", "BRADY", "TERRA", "UNION", "SELECT", "RANGE",
           "REGIONS", "PRINCIPAL", "DOVER", "LINCOLN", "FRANKLIN", "HUNT", "MOSAIC",
           "ALL AMERICAN", "EL PASO", "FIRST AMERICAN", "NORTH AMERICAN", "GREAT LAKES",
           "NEW YORK", "UNITED STATES", "BEST BUY IMPORTS", "EXPRESS", "JONES", "COOPER"}

# Short forms OSHA inspectors use that no rule can derive. Add more as you find them
# in unmatched_top_names.csv: short form on the left, the firm's Compustat name on the right.
ALIASES = {
    "UPS": "UNITED PARCEL SERVICE INC",
    "AEP": "AMERICAN ELECTRIC POWER CO",
    "FEDEX GROUND": "FEDEX CORP",
    "FEDEX EXPRESS": "FEDEX CORP",
}

_abbrev_re = re.compile(r"\b(" + "|".join(sorted(map(re.escape, ABBREV), key=len, reverse=True)) + r")\b")


def clean(names, compustat=False):
    """Standardize a Series of company or workplace names into a comparison key."""
    s = names.fillna("").astype(str).str.upper()
    if compustat:  # Compustat tags like "TYSON FOODS INC  -CL A" or "XYZ CORP/DE"
        s = s.str.replace(r"\s+-\s*(CL\s+[A-Z]|OLD|REDH|ADR|SPN|CONSOLIDATED|PRE FASB).*$", "", regex=True)
        s = s.str.replace(r"/[A-Z]{2,4}/?$", "", regex=True)
    s = s.str.replace(r"#\s*\d+", " ", regex=True)
    s = s.str.replace("&", " AND ", regex=False).str.replace("'", "", regex=False)
    s = s.str.replace(r"\.(?=[A-Z]\b)|(?<=\b[A-Z])\.", "", regex=True)       # U.S. -> US
    s = s.str.replace(r"[^A-Z0-9 ]", " ", regex=True).str.replace(r"\s+", " ", regex=True)
    s = s.str.replace(_abbrev_re, lambda m: ABBREV[m.group(1)], regex=True)
    s = s.str.replace(r"\b(STORE|NO|NUMBER|UNIT|PLANT|FACILITY|LOCATION|SITE|DC|SHOP)\s*\d+\b", " ", regex=True)
    s = s.str.replace(r"\b(" + "|".join(DROP_WORDS) + r")\b", " ", regex=True)
    s = s.str.replace(r"\s+\d+$", "", regex=True)
    return s.str.replace(r"\s+", " ", regex=True).str.strip()


def split_dba(names):
    """'ABC LLC DBA WALMART' -> ('ABC LLC', 'WALMART'). Second part is empty if no DBA."""
    parts = names.fillna("").astype(str).str.upper().str.split(r"\s+(?:D\s?/?\s?B\s?/?\s?A)\s+", n=1, regex=True)
    return parts.str[0], parts.str[1].fillna("")


def naics2(series):
    return series.fillna("").astype(str).str.slice(0, 2)


# ----------------------------------------------------------------------------
# Reference names: parents and subsidiaries
# ----------------------------------------------------------------------------
def build_reference():
    uni = pd.read_csv(WRDS / "sp1500_universe.csv", dtype=str)
    comp = pd.read_csv(WRDS / "compustat_company.csv", dtype=str)
    current = set(uni.loc[uni["in_sp1500_current"] == "1", "gvkey"])

    par = pd.concat([
        comp[["gvkey", "conm"]].rename(columns={"conm": "ref_name"}),
        comp[["gvkey", "conml"]].rename(columns={"conml": "ref_name"}),
    ]).dropna()
    par["key"] = clean(par["ref_name"], compustat=True)
    par = par[par["key"].str.len() >= 3].drop_duplicates(["key", "gvkey"])
    # a name used by two firms: keep the current S&P member if exactly one is, else drop
    par["cur"] = par["gvkey"].isin(current)
    n_firms = par.groupby("key")["gvkey"].transform("nunique")
    n_cur = par.groupby("key")["cur"].transform("sum")
    par = par[(n_firms == 1) | ((n_cur == 1) & par["cur"])].drop_duplicates("key")
    parent = par.set_index("key")[["gvkey", "ref_name"]]
    by_conm = comp.drop_duplicates("conm").set_index("conm")["gvkey"]
    for short, conm in ALIASES.items():
        if conm in by_conm.index:
            parent.loc[clean(pd.Series([short])).iloc[0]] = [by_conm[conm], conm]
        else:
            print(f"   note: alias target not in firm list: {conm}")

    sub = pd.read_csv(WRDS / "subsidiaries.csv", dtype=str)
    sub = sub[sub["country_code"].fillna("US") == "US"].copy()
    sub["key"] = clean(sub["subsidiary_clean"])

    # Exhibit 21 numbering sometimes leaks into the subsidiary name, so the same
    # subsidiary appears twice under one parent with its listing history split in
    # two: CMS Energy lists "Consumers Energy Co" for 1997-2001 and
    # "02 Consumers Energy Co" for 2022-2024, leaving a 2002-2021 hole. Every
    # Consumers Energy inspection then fails the year-window test and caps at
    # medium even though the match is right.
    #
    # Folding is deliberately conservative: a leading ordinal is stripped ONLY
    # when the stripped key is already a subsidiary of the SAME firm. That
    # cannot invent a subsidiary, and it leaves alone the 3,000-odd genuine
    # numeric company names ("2409772 Ontario Inc", "148548 Canada Inc").
    # Measured effect: 652 reference rows across 37 firms fold, and exactly 96
    # inspections change tier -- all of them CMS Energy's.
    # SCOPE: the fold is applied to INSPECTION matching only, and `sub_raw`
    # below keeps the unfolded reference for the wage-and-hour pass. Folding
    # widens listing windows, and a wider window can turn a previously
    # ambiguous name into a match: on the wage side it produced 3 new medium
    # matches on the weak key "ENTERTAINMENT" (Live Nation). New medium matches
    # would change the high+medium aggregation, and that build exists only to
    # reproduce the team's 20 October CSV, so it has to stay bit-identical.
    # Scoping the fix to inspections gives CMS Energy its 96 promotions while
    # leaving the wage matching untouched.
    ordinal = sub["key"].str.match(r"^\d{1,3}\s")
    stripped = sub["key"].str.replace(r"^\d{1,3}\s+", "", regex=True)
    own = set(zip(sub.loc[~ordinal, "gvkey"], sub.loc[~ordinal, "key"]))
    fold = ordinal & [(g, k) in own for g, k in zip(sub["gvkey"], stripped)]
    if fold.any():
        print(f"   folded {int(fold.sum()):,} ordinal-prefixed subsidiary rows into "
              f"their twin ({sub.loc[fold, 'gvkey'].nunique()} firms), inspections only")

    def shape(frame):
        f = frame[(frame["key"].str.len() >= 5) & ~frame["key"].isin(parent.index)
                  & ~frame["key"].isin(GENERIC)].copy()
        # ref_name is only a display label, but after folding the groupby's
        # "first" could pick the ordinal-prefixed spelling and show the artifact
        # back to the reader ("02 Consumers Energy Co"). Sort the clean spelling
        # first so the label stays readable.
        # Sort on the ordinal flag ONLY, with a stable kind, so within a key the
        # original row order is preserved. Sorting on the name as well changed
        # the label for 3,723 keys that have nothing to do with the fold.
        f["_ord"] = f["subsidiary_clean"].fillna("").str.match(r"^\d{1,3}\s").astype(int)
        f = f.sort_values("_ord", kind="mergesort")
        f["first"] = pd.to_numeric(f["first_year_listed"], errors="coerce")
        f["last"] = pd.to_numeric(f["last_year_listed"], errors="coerce")
        f = (f.groupby(["key", "gvkey"])
              .agg(first=("first", "min"), last=("last", "max"),
                   ref_name=("subsidiary_clean", "first")).reset_index())
        f.loc[f["last"] >= 2023, "last"] = 9999      # still listed when the data ends
        return f.drop(columns=[c for c in ("_ord",) if c in f.columns])

    sub_raw = shape(sub)                     # unfolded: wage and hour
    folded = sub.copy()
    folded.loc[fold, "key"] = stripped[fold]
    sub = shape(folded)                      # folded: inspections
    firm = comp.set_index("gvkey")[["conm", "naics"]]
    return parent, sub, sub_raw, firm


def prefix_lookup(keys, parent):
    """Longest leading run of words in each key that is a parent name."""
    ok = {k for k in parent.index if k not in GENERIC and ((" " in k) or len(k) >= 5)}
    hits = {}
    for key in keys:
        toks = key.split(" ")
        for n in range(min(len(toks) - 1, 6), 0, -1):
            cand = " ".join(toks[:n])
            if cand in ok:
                hits[key] = cand
                break
    return hits


def match_names(df, name_col, year_col, naics_col, parent, sub, firm, trade_col=None):
    """Add gvkey, match_rule, matched_name, name_used, confidence to df (one row per record).

    The legal name is tried against every rule first. Only if it fails is the
    "doing business as" / trade name tried, and those matches are capped at low:
    a franchise or dealer trading under a brand is not the brand's own workplace.
    """
    df = df.copy()
    main_part, dba = split_dba(df[name_col])
    keys = {"legal": clean(main_part), "trade": clean(dba)}
    if trade_col:
        t = clean(df[trade_col])
        keys["trade"] = keys["trade"].where(keys["trade"] != "", t)
    yr = pd.to_numeric(df[year_col], errors="coerce")
    naics_ok = naics_col is not None
    n2 = naics2(df[naics_col]) if naics_ok else pd.Series("", index=df.index)
    own = naics2(firm["naics"]).to_dict()

    res = pd.DataFrame(index=df.index, dtype=object,
                       columns=["gvkey", "match_rule", "matched_name", "name_used", "confidence"])
    known = None

    for used, key in keys.items():
        # rule 1: exact parent
        todo = res["gvkey"].isna() & key.isin(parent.index)
        hit = parent.reindex(key[todo])
        res.loc[todo, ["gvkey", "matched_name"]] = hit[["gvkey", "ref_name"]].values
        res.loc[todo, ["match_rule", "name_used", "confidence"]] = ["exact_parent", used, "high"]

        if known is None:
            # industries each firm is known to operate in: its own code, plus any
            # industry where at least 2 records matched its own legal name exactly
            ex = pd.DataFrame({"gvkey": res["gvkey"], "n2": n2})
            ex = ex[ex["gvkey"].notna() & (ex["n2"] != "")]
            cnt = ex.groupby(["gvkey", "n2"]).size()
            known = cnt[cnt >= 2].reset_index().groupby("gvkey")["n2"].agg(set).to_dict()
            for g, code in own.items():
                if code:
                    known.setdefault(g, set()).add(code)

        # rule 2: exact subsidiary, preferring the firm that listed it in that year
        todo = res["gvkey"].isna() & (key != "")
        cand = (pd.DataFrame({"key": key[todo], "yr": yr[todo]}).reset_index()
                  .merge(sub, on="key", how="inner"))
        if not cand.empty:
            cand["in_window"] = (cand["yr"] >= cand["first"] - 1) & (cand["yr"] <= cand["last"] + 1)
            cand["n_in"] = cand.groupby("index")["in_window"].transform("sum")
            cand["n_all"] = cand.groupby("index")["gvkey"].transform("nunique")
            good = cand[(cand["in_window"] & (cand["n_in"] == 1)) | ((cand["n_in"] == 0) & (cand["n_all"] == 1))]
            good = good.drop_duplicates("index").set_index("index")
            level = good["in_window"].astype(int) + good["key"].str.contains(" ").astype(int)
            res.loc[good.index, "gvkey"] = good["gvkey"]
            res.loc[good.index, "matched_name"] = good["ref_name"]
            res.loc[good.index, "match_rule"] = "exact_subsidiary"
            res.loc[good.index, "name_used"] = used
            res.loc[good.index, "confidence"] = level.map({2: "high", 1: "medium", 0: "low"})

        # rule 3: starts with a parent name
        todo = res["gvkey"].isna() & (key != "")
        hits = prefix_lookup(key[todo].unique(), parent)
        pk = key[todo].map(hits).dropna()
        if not pk.empty:
            hit = parent.reindex(pk.values)
            g = pd.Series(hit["gvkey"].values, index=pk.index)
            multi = pk.str.contains(" ")
            n = n2[pk.index]
            if naics_ok:
                same_ind = pd.Series([c in known.get(gv, ()) for gv, c in zip(g, n)], index=pk.index)
                # construction is full of small firms named after people and places: trust a
                # one-word name there only if construction is the firm's own industry
                own_ind = pd.Series([own.get(gv, "") == c for gv, c in zip(g, n)], index=pk.index)
                same_ind = same_ind & ~((n == "23") & ~multi & ~own_ind)
            else:
                same_ind = multi & (pk.str.len() >= 12)     # no industry code: long names only
            score = same_ind.astype(int) * (1 + multi.astype(int))
            res.loc[pk.index, "gvkey"] = g
            res.loc[pk.index, "matched_name"] = hit["ref_name"].values
            res.loc[pk.index, "match_rule"] = "prefix_parent"
            res.loc[pk.index, "name_used"] = used
            res.loc[pk.index, "confidence"] = score.map({2: "high", 1: "medium", 0: "low"})

    res.loc[res["name_used"] == "trade", "confidence"] = "low"
    out = pd.concat([df, res], axis=1)
    out["firm_name"] = out["gvkey"].map(firm["conm"])
    return out


# ----------------------------------------------------------------------------
def main(out=None):
    global OUT
    if out is not None:
        OUT = Path(out).resolve()
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    parent, sub, sub_raw, firm = build_reference()
    print(f"reference names: {len(parent):,} parent names, {len(sub):,} subsidiary names")

    # ---- inspections -------------------------------------------------------
    cols = ["activity_nr", "estab_name", "site_city", "site_state", "site_zip", "naics_code",
            "owner_type", "nr_in_estab", "insp_type", "union_status", "open_date", "open_year"]
    insp = pd.read_csv(OSHA / "osha_inspections.csv", dtype=str, usecols=cols)
    n_all = len(insp)
    insp = insp[insp["owner_type"] == "A"]
    print(f"inspections: {n_all:,} total, {len(insp):,} private sector")
    m = match_names(insp, "estab_name", "open_year", "naics_code", parent, sub, firm)
    matched = m[m["gvkey"].notna()].copy()
    matched.to_csv(OUT / "osha_inspections_matched.csv", index=False)
    print(f"   matched {len(matched):,} inspections to {matched['gvkey'].nunique():,} firms")

    summary = (matched.groupby(["match_rule", "name_used", "confidence"])
                      .agg(inspections=("activity_nr", "size"), firms=("gvkey", "nunique"),
                           distinct_names=("estab_name", "nunique")).reset_index())
    summary.insert(0, "dataset", "osha_inspections")

    # hand-check sample and biggest unmatched names
    distinct = matched.drop_duplicates("estab_name")
    sample = pd.concat([g.sample(min(len(g), REVIEW_PER_RULE), random_state=7)
                        for _, g in distinct.groupby(["match_rule", "name_used", "confidence"])])
    sample = sample[["estab_name", "site_city", "site_state", "naics_code", "firm_name",
                     "matched_name", "match_rule", "name_used", "confidence"]]
    sample["correct_Y_or_N"] = ""
    sample.to_csv(OUT / "match_review_sample.csv", index=False)
    (m[m["gvkey"].isna()].groupby("estab_name").size().sort_values(ascending=False)
       .head(500).rename("inspections").reset_index().to_csv(OUT / "unmatched_top_names.csv", index=False))

    use = matched[matched["confidence"].isin(KEEP)]
    link = use.set_index("activity_nr")[["gvkey", "open_year"]]

    # ---- violations --------------------------------------------------------
    pieces = []
    for ch in pd.read_csv(OSHA / "osha_violations.csv", dtype=str, chunksize=400_000):
        ch = ch[ch["activity_nr"].isin(matched["activity_nr"])]
        if "delete_flag" in ch.columns:
            ch = ch[ch["delete_flag"].fillna("") != "X"]
        pieces.append(ch)
    viol = pd.concat(pieces, ignore_index=True)
    viol = viol.merge(matched[["activity_nr", "gvkey", "firm_name", "confidence", "open_year"]], on="activity_nr")
    viol.to_csv(OUT / "osha_violations_matched.csv", index=False)
    print(f"   {len(viol):,} citations at matched firms")

    # ---- injuries ----------------------------------------------------------
    inj = None
    if (OSHA / "osha_accident_injuries.csv").exists():
        inj = pd.read_csv(OSHA / "osha_accident_injuries.csv", dtype=str)
        inj = inj.merge(matched[["activity_nr", "gvkey", "firm_name", "confidence"]], on="activity_nr")
        inj["event_year"] = inj["event_date"].str.slice(0, 4)
        inj.to_csv(OUT / "osha_injuries_matched.csv", index=False)
        print(f"   {len(inj):,} injured workers at matched firms")

    # ---- wage and hour -----------------------------------------------------
    whd = pd.read_csv(OSHA / "whd_enforcement.csv", dtype=str)
    whd["case_year"] = whd["findings_end_date"].str.slice(0, 4)
    # sub_raw, not sub: the wage matching uses the unfolded reference (see the
    # SCOPE note in build_reference)
    wm = match_names(whd, "legal_name", "case_year", "naic_cd", parent, sub_raw, firm,
                     trade_col="trade_nm")
    wm = wm[wm["gvkey"].notna()]
    wm.to_csv(OUT / "whd_cases_matched.csv", index=False)
    print(f"wage and hour: {len(whd):,} cases, matched {len(wm):,} to {wm['gvkey'].nunique():,} firms")
    ws = (wm.groupby(["match_rule", "name_used", "confidence"])
            .agg(inspections=("case_id", "size"), firms=("gvkey", "nunique"),
                 distinct_names=("legal_name", "nunique")).reset_index())
    ws.insert(0, "dataset", "wage_hour_cases")
    pd.concat([summary, ws]).rename(columns={"inspections": "records"}).to_csv(OUT / "match_summary.csv", index=False)

    # ---- firm-year file ----------------------------------------------------
    fy = use.groupby(["gvkey", "open_year"]).size().rename("n_inspections").reset_index().rename(columns={"open_year": "year"})
    v = viol[viol["confidence"].isin(KEEP)].copy()
    v["year"] = v["open_year"]
    for c in ["current_penalty", "initial_penalty"]:
        v[c] = pd.to_numeric(v[c], errors="coerce")
    vt = v.groupby(["gvkey", "year"]).agg(n_violations=("citation_id", "size"),
                                          initial_penalty=("initial_penalty", "sum"),
                                          current_penalty=("current_penalty", "sum")).reset_index()
    by_type = (v.assign(t="viol_type_" + v["viol_type"].fillna("NA"))
                .pivot_table(index=["gvkey", "year"], columns="t", values="citation_id", aggfunc="size", fill_value=0)
                .reset_index())
    fy = fy.merge(vt, how="outer").merge(by_type, how="left")
    if inj is not None:
        i = inj[inj["confidence"].isin(KEEP)]
        it = i.groupby(["gvkey", "event_year"]).agg(
            n_injured_workers=("summary_nr", "size"),
            n_fatalities=("degree_label", lambda s: (s == "fatality").sum())).reset_index().rename(columns={"event_year": "year"})
        fy = fy.merge(it, how="outer")
    w = wm[wm["confidence"].isin(KEEP)].copy()
    for c in ["bw_atp_amt", "cmp_assd", "case_violtn_cnt"]:
        w[c] = pd.to_numeric(w[c], errors="coerce")
    wt = w.groupby(["gvkey", "case_year"]).agg(n_wage_cases=("case_id", "size"),
                                               wage_violations=("case_violtn_cnt", "sum"),
                                               back_wages=("bw_atp_amt", "sum"),
                                               wage_penalties=("cmp_assd", "sum")).reset_index().rename(columns={"case_year": "year"})
    fy = fy.merge(wt, how="outer")
    num = [c for c in fy.columns if c not in ("gvkey", "year")]
    fy[num] = fy[num].fillna(0)
    fy.insert(1, "firm_name", fy["gvkey"].map(firm["conm"]))
    fy.sort_values(["gvkey", "year"]).to_csv(OUT / "osha_firm_year.csv", index=False)
    print(f"firm-year file: {len(fy):,} rows, {fy['gvkey'].nunique():,} firms (confidence: {', '.join(KEEP)})")

    print("\nmatch summary")
    print(pd.read_csv(OUT / "match_summary.csv").to_string(index=False))
    print(f"\nDone in {time.time() - t0:.0f}s. Files are in {OUT}")


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=None,
                    help="write the matched files here instead of data/matched "
                         "(use this to diff a change before it replaces the real files)")
    main(out=ap.parse_args().out)
