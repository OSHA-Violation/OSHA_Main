"""Import saved research outputs without executing or modifying the notebooks.

Run from the project folder with paths to the four supplied .ipynb files.
The saved results retain their printed precision and source cell numbers.
"""

import argparse
import base64
import csv
import hashlib
import json
import re
import shutil
import statistics
from datetime import datetime, timezone
from pathlib import Path


SOURCES = {
    "regression_full": {
        "filename": "ProgressReport1Statistical_Modeling.ipynb",
        "title": "Firm characteristics · original panel",
        "input_label": "Original firm-year panel",
        "kind": "regression",
    },
    "regression_high": {
        "filename": "High_Confidence_Only_ProgressReport1Statistical_Modeling.ipynb",
        "title": "Firm characteristics · high-confidence panel",
        "input_label": "High-confidence firm-year panel",
        "kind": "regression",
    },
    "pe_all": {
        "filename": "Copy_of_Progress_Report_2.ipynb",
        "title": "Private equity · all company-years",
        "input_label": "High-confidence firm-year panel",
        "kind": "private_equity",
    },
    "pe_cited": {
        "filename": "Has_Violations_Split_Progress_Report_2.ipynb",
        "title": "Private equity · company-years with citations",
        "input_label": "High-confidence panel restricted to positive citation counts",
        "kind": "private_equity",
    },
}


def output_text(cell):
    pieces = []
    for output in cell.get("outputs", []):
        text = output.get("text", []) or output.get("data", {}).get("text/plain", [])
        pieces.append("".join(text) if isinstance(text, list) else text)
    return "\n".join(pieces)


def find_cell(cells, snippet):
    found = [(i, cell) for i, cell in enumerate(cells) if snippet in "".join(cell.get("source", []))]
    if len(found) != 1:
        raise ValueError(f"Expected one cell containing {snippet!r}, found {len(found)}")
    return found[0]


def parse_missing(cells):
    cell_index, cell = find_cell(cells, ".isna().sum().astype(str)")
    entries = re.findall(r"^([a-z0-9_]+)\s+(\d+) / (\d+)$", output_text(cell), re.MULTILINE)
    if not entries:
        raise ValueError("No saved missing-value counts")
    return [dict(variable=name, missing=int(missing), rows=int(rows), source_cell=cell_index + 1)
            for name, missing, rows in entries]


def parse_regression(cells):
    cell_index, cell = find_cell(cells, "print(mixed_model.summary())")
    text = output_text(cell)
    coefficients = []
    row_pattern = r"^([a-z_]+)\s+(-?\d+\.\d+)\s+(\d+\.\d+)\s+(-?\d+\.\d+)\s+(\d+\.\d+)\s+(-?\d+\.\d+)\s+(-?\d+\.\d+)\s*$"
    for row in re.findall(row_pattern, text, flags=re.MULTILINE | re.IGNORECASE):
        variable, coefficient, se, z, p, lower, upper = row
        coefficients.append(dict(variable=variable, coefficient=float(coefficient), coefficient_printed=coefficient,
                                 standard_error=float(se), z=float(z), p_printed=p,
                                 lower=float(lower), upper=float(upper), source_cell=cell_index + 1))
    if len(coefficients) != 6:
        raise ValueError(f"Expected six regression coefficient rows, found {len(coefficients)}")
    correlation_cell, correlation = find_cell(cells, "print(outcome_corr2)")
    pairwise = [dict(variable=variable, correlation=float(value), source_cell=correlation_cell + 1)
                for variable, value in re.findall(r"^([a-z_]+)\s+(-?\d+\.\d+)\s*$",
                                                 output_text(correlation), flags=re.MULTILINE)]
    if len(pairwise) != 5:
        raise ValueError("Expected five outcome correlations")
    mean_cell, mean = find_cell(cells, "df['violations_per_1k_emp'].mean()")
    saved_mean = re.search(r"(?:np.float64\()?([0-9]+\.[0-9]+)", output_text(mean))
    return dict(
        observations=int(re.search(r"No. Observations:\s+(\d+)", text).group(1)),
        companies=int(re.search(r"No. Groups:\s+(\d+)", text).group(1)),
        converged=re.search(r"Converged:\s+(\w+)", text).group(1),
        optimizer_retry="Retrying MixedLM" in text,
        outcome_mean=float(saved_mean.group(1)),
        outcome_mean_source_cell=mean_cell + 1,
        outcome_median=float(output_text(find_cell(cells, "df['violations_per_1k_emp'].median()")[1]).strip()),
        coefficients=coefficients,
        correlations=pairwise,
        missingness=parse_missing(cells),
    )


def parse_pe(cells):
    cell_index, cell = find_cell(cells, "# Welch's 2 Sample T-test")
    text = output_text(cell)
    pattern = (
        r"Variable:\s+(\w+)\s+Non-PE mean:\s+([-\d.]+)\s+PE mean:\s+([-\d.]+)"
        r"\s+Welch's t-test -> t-stat:\s+([-\d.]+) \| p-value:\s+([\d.]+)"
        r"\s+Mann-Whitney U -> p-value:\s+([\d.]+)"
    )
    tests = []
    for block in re.split(r"GROUPED BY:\s*", text)[1:]:
        group = block.split()[0]
        for variable, non_pe, pe, t, welch, mann in re.findall(pattern, block):
            tests.append(dict(group=group, variable=variable, non_pe_mean=float(non_pe), pe_mean=float(pe),
                              t=float(t), welch_printed=welch, mann_printed=mann, source_cell=cell_index + 1))
    d_cell_index, d_cell = find_cell(cells, "# Cohen's d")
    d_values = {}
    for block in re.split(r"COHEN'S D GROUPED BY:\s*", output_text(d_cell))[1:]:
        group = block.split()[0]
        for variable, d in re.findall(r"(\w+) -> Cohen's d:\s+([-\d.]+)", block):
            d_values[(group, variable)] = float(d)
    for test in tests:
        test["cohens_d"] = d_values[(test["group"], test["variable"])]
        test["d_source_cell"] = d_cell_index + 1
    if len(tests) != 10:
        raise ValueError("Expected ten PE comparison rows")

    firm_index, firm_cell = find_cell(cells, "firm_df =")
    firm_text = output_text(firm_cell)
    firm_pattern = (
        r"^(\w+)\s+Non-PE mean:\s+([-\d.]+) \| PE mean:\s+([-\d.]+)"
        r"\s+Welch p:\s+([\d.]+) \| Mann-Whitney p:\s+([\d.]+)"
    )
    firm_tests = [dict(variable=variable, non_pe_mean=float(non_pe), pe_mean=float(pe),
                       welch_printed=welch, mann_printed=mann, source_cell=firm_index + 1)
                  for variable, non_pe, pe, welch, mann in re.findall(firm_pattern, firm_text, re.MULTILINE)]
    if len(firm_tests) != 5:
        raise ValueError("Expected five firm-level sensitivity checks")
    missingness = parse_missing(cells)
    _, missing_cell = find_cell(cells, 'print("Rows missing gvkey:",')
    excluded = re.findall(r"Companies always excluded \(all rows null\):\s+(\d+)", output_text(missing_cell))
    firm_counts = re.search(r"Non-PE firms:\s+(\d+) \| PE-ever firms:\s+(\d+)", firm_text)
    result = dict(
        rows=missingness[0]["rows"],
        pe_observed_rows=missingness[0]["rows"] - missingness[0]["missing"],
        excluded_companies=int(excluded[0]),
        missingness=missingness,
        tests=tests,
        firm_tests=firm_tests,
        firm_count=int(re.search(r"Total unique firms:\s+(\d+)", firm_text).group(1)),
        firm_non_pe=int(firm_counts.group(1)),
        firm_pe=int(firm_counts.group(2)),
        firm_counts_source_cell=firm_index + 1,
    )
    sector_cells = [(index, cell) for index, cell in enumerate(cells)
                    if "print(sector_summary)" in "".join(cell.get("source", []))]
    if sector_cells:
        index, cell = sector_cells[0]
        result["sector_summary"] = [
            dict(sector=str(int(float(code))), observed_rows=int(rows), pe_history_rows=int(float(ever)),
                 pe_current_rows=int(float(current)), pe_history_percent=float(percent), source_cell=index + 1)
            for code, rows, ever, current, percent in re.findall(
                r"^\s*(\d+\.\d+)\s+(\d+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s*$",
                output_text(cell), re.MULTILINE)
        ]
        if len(result["sector_summary"]) != 11:
            raise ValueError("Expected eleven GICS sector summary rows")
    return result


def extract_figures(cells, output_dir, key):
    figures = []
    for cell_index, cell in enumerate(cells):
        source = "".join(cell.get("source", []))
        if "Correlation Matrix" in source:
            label = "Correlation heatmap · complete cases" if cell_index > 9 else "Correlation heatmap · mean-filled inputs"
        elif "# Annotated Color-Coded Heatmap" in source:
            label = "Correlation heatmap · complete cases with p-values"
        elif "# Coefficient Forest Plot" in source:
            label = "Regression coefficients · original figure"
        elif "showmeans=True" in source:
            label = "Distribution · mean and median annotated"
        else:
            continue
        image_outputs = [output["data"]["image/png"] for output in cell.get("outputs", [])
                         if "image/png" in output.get("data", {})]
        for image_index, image in enumerate(image_outputs):
            filename = f"{key}_cell_{cell_index + 1}_{image_index + 1}.png"
            value = "".join(image) if isinstance(image, list) else image
            (output_dir / "figures" / filename).write_bytes(base64.b64decode(value))
            item = dict(filename=filename, title=label, source_cell=cell_index + 1)
            if len(image_outputs) == 4:
                group, variable = [("pe_current", "n_violations"), ("pe_current", "current_penalty"),
                                   ("pe_ever", "n_violations"), ("pe_ever", "current_penalty")][image_index]
                item.update(group=group, variable=variable)
            figures.append(item)
    return figures


def verify_panel(path, model, pe_sources=()):
    with path.open(newline="", encoding="utf-8-sig") as stream:
        rows = list(csv.DictReader(stream))
    keys = {(r["gvkey"].lstrip("0"), r["year"]) for r in rows}
    if len(keys) != len(rows):
        raise ValueError(f"Duplicate company-year keys in {path.name}")
    features = [entry["variable"] for entry in model["missingness"]]
    complete = [row for row in rows if all(row.get(column) not in ("", "NA", "NaN", None) for column in features)]
    if len(complete) != model["observations"] or len({r["gvkey"] for r in complete}) != model["companies"]:
        raise ValueError(f"Model sample sizes differ from the supplied panel: {path.name}")
    mean = statistics.mean(float(r["violations_per_1k_emp"]) for r in rows if r["violations_per_1k_emp"])
    if abs(mean - model["outcome_mean"]) > 1e-9:
        raise ValueError(f"Outcome mean differs from the saved notebook: {path.name}")
    for missing in model["missingness"]:
        observed_missing = sum(row[missing["variable"]] in ("", "NA", "NaN") for row in rows)
        if observed_missing != missing["missing"]:
            raise ValueError(f"Missingness differs for {missing['variable']}: {path.name}")
    for source in pe_sources:
        sample = [r for r in rows if source["rows"] == len(rows) or float(r["n_violations"]) > 0]
        if len(sample) != source["rows"]:
            raise ValueError("PE subset row count differs from notebook")
        source["group_counts"] = []
        for group in ("pe_ever", "pe_current"):
            for flag in (0, 1):
                grouped = [r for r in sample if r[group] and float(r[group]) == flag]
                source["group_counts"].append(dict(group=group, flag=flag, rows=len(grouped),
                                                    companies=len({r["gvkey"] for r in grouped})))
        for result in source["tests"]:
            for flag, target in ((0, "non_pe_mean"), (1, "pe_mean")):
                values = [float(row[result["variable"]]) for row in sample
                          if row[result["group"]] and float(row[result["group"]]) == flag]
                if abs(statistics.mean(values) - result[target]) > 0.0050001:
                    raise ValueError(f"PE mean differs for {result['variable']}: {path.name}")
    return dict(filename=path.name, sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                rows=len(rows), companies=len({r["gvkey"] for r in rows}),
                first_year=min(int(r["year"]) for r in rows), last_year=max(int(r["year"]) for r in rows),
                checks="Unique company-year keys, model sample size, missingness, outcome mean, and available PE group means")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("notebooks", nargs=4, type=Path)
    parser.add_argument("--high-confidence-data", type=Path)
    parser.add_argument("--panel", type=Path, default=Path("firm_year_panel_11_9.csv"))
    args = parser.parse_args()
    output_dir = Path(__file__).resolve().parent / "statistical_results"
    (output_dir / "notebooks").mkdir(parents=True, exist_ok=True)
    (output_dir / "figures").mkdir(exist_ok=True)
    provided = {path.name: path for path in args.notebooks}
    bundle = dict(schema_version=1, imported_at=datetime.now(timezone.utc).isoformat(),
                  precision_note="Values and p-values retain the rounding in saved notebook output.", sources={})
    for key, source_info in SOURCES.items():
        original = provided[source_info["filename"]]
        data = original.read_bytes()
        document = json.loads(data)
        cells = document["cells"]
        record = dict(source_info, sha256=hashlib.sha256(data).hexdigest())
        record.update(parse_regression(cells) if source_info["kind"] == "regression" else parse_pe(cells))
        record["figures"] = extract_figures(cells, output_dir, key)
        shutil.copy2(original, output_dir / "notebooks" / original.name)
        input_cell = find_cell(cells, "filepath =")[1]
        record["input_filename"] = re.search(r"([^/']+\.csv)", "".join(input_cell["source"])).group(1)
        bundle["sources"][key] = record
    bundle["data_verification"] = []
    if args.panel.is_file():
        bundle["data_verification"].append(verify_panel(args.panel, bundle["sources"]["regression_full"]))
    if args.high_confidence_data:
        verified = verify_panel(args.high_confidence_data, bundle["sources"]["regression_high"],
                                (bundle["sources"]["pe_all"], bundle["sources"]["pe_cited"]))
        (output_dir / "data").mkdir(exist_ok=True)
        shutil.copy2(args.high_confidence_data, output_dir / "data" / "firm_year_panel_high_confidence.csv")
        bundle["data_verification"].append(verified)
    # Write only after all four notebooks were parsed and validated successfully.
    target = output_dir / "notebook_results.json"
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(bundle, indent=2, allow_nan=False) + "\n")
    temp.replace(target)
    print(f"Imported {len(bundle['sources'])} notebooks and {sum(len(s['figures']) for s in bundle['sources'].values())} figures")
    print(target)


if __name__ == "__main__":
    main()
