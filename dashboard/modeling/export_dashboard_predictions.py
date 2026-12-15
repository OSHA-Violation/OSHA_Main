"""Export historical dashboard scores using Models 1 and 2's notebook specifications.

Run from the project Python environment with pandas and scikit-learn installed.
The dashboard reads the export directly and does not run Python.
"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
import sklearn
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor
from sklearn.impute import SimpleImputer
from sklearn.metrics import f1_score, mean_absolute_error, r2_score, roc_auc_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler


MODELING = Path(__file__).resolve().parent
PANEL = MODELING.parent / "outputs/dashboard/statistical_results/data/firm_year_panel_high_confidence.csv"
OUTPUT = MODELING / "dashboard_predictions.json"
OCCURRENCE_FEATURES = ["roa", "leverage", "at", "emp", "board_size", "naics2"]
COUNT_FEATURES = ["n_violations", "year", "roa", "at", "emp", "leverage", "board_size", "naics2"]
INDUSTRY_SECTORS = {
    "Accommodation and Food Services": "72",
    "Finance and Insurance": "52",
    "Healthcare": "62",
    "Information": "51",
    "Manufacturing": "31-33",
    "Mining": "21",
    "Professional Services": "54",
    "Real Estate": "53",
    "Retail Trade": "44-45",
    "Transportation and Warehousing": "48-49",
    "Utilities": "22",
    "Wholesale Trade": "42",
}


def fit_forest(train, features, target, estimator):
    numeric = Pipeline([
        ("impute", SimpleImputer(strategy="median")),
        ("scale", StandardScaler()),
    ])
    industry = Pipeline([
        ("impute", SimpleImputer(strategy="most_frequent")),
        ("encode", OneHotEncoder(handle_unknown="ignore")),
    ])
    preprocessing = ColumnTransformer([
        ("numeric", numeric, [name for name in features if name != "naics2"]),
        ("industry", industry, ["naics2"]),
    ])
    model = Pipeline([("preprocess", preprocessing), ("forest", estimator)])
    return model.fit(train[features], train[target])


def export():
    targets = ["any_violation", "n_violations"]
    columns = set(COUNT_FEATURES + targets + ["gvkey"])
    panel = pd.read_csv(PANEL, usecols=sorted(columns)).sort_values(["gvkey", "year"])
    if panel[["gvkey", "year", *targets]].isna().any().any():
        raise ValueError("Company-year keys and recorded citation outcomes must be present.")

    following = panel[["gvkey", "year", *targets]].rename(
        columns={"any_violation": "next_any", "n_violations": "next_count"}
    )
    following["year"] -= 1
    paired = panel.merge(following, on=["gvkey", "year"], validate="one_to_one")
    if not paired["next_any"].eq(paired["next_count"].gt(0)).all():
        raise ValueError("The notebook's occurrence and count outcomes disagree.")
    train = paired.loc[paired["year"].le(2022)]
    recent_train = train.loc[train["year"].between(2017, 2022)]
    test = paired.loc[paired["year"].between(2023, 2024)]
    if set(test["year"]) != {2023, 2024} or recent_train.empty:
        raise ValueError("The expected training and holdout years are missing.")

    occurrence = fit_forest(
        train, OCCURRENCE_FEATURES, "next_any",
        RandomForestClassifier(n_estimators=200, class_weight="balanced", random_state=42, n_jobs=4),
    )
    probability = occurrence.predict_proba(test[OCCURRENCE_FEATURES])[:, 1]
    occurrence_f1 = f1_score(test["next_any"], occurrence.predict(test[OCCURRENCE_FEATURES]))
    count = fit_forest(
        recent_train, COUNT_FEATURES, "next_count",
        RandomForestRegressor(n_estimators=200, min_samples_leaf=2, random_state=42, n_jobs=4),
    )
    expected = count.predict(test[COUNT_FEATURES]).clip(min=0)
    actual = test["next_count"]
    count_mae = mean_absolute_error(actual, expected)

    # Model 3's industry holdout results are saved alongside its notebook.
    industries = pd.read_csv(MODELING / "model3_industry_test_results.csv").rename(columns={
        "Industry": "industry", "Best Model": "model", "R²": "r2", "MAE": "mae", "RMSE": "rmse"
    })
    industries["sector"] = industries["industry"].map(INDUSTRY_SECTORS)
    if industries["sector"].isna().any() or industries["sector"].duplicated().any():
        raise ValueError("Industry test results must map to distinct notebook sectors.")
    predictions = test[["gvkey", "year", "naics2"]].rename(columns={"year": "feature_year"}).copy()
    predictions["gvkey"] = predictions["gvkey"].astype(str)
    predictions["outcome_year"] = predictions["feature_year"] + 1
    predictions["citation_probability"] = probability
    predictions["expected_citations"] = expected
    predictions["recorded_citations"] = actual
    bundle = {
        "schema_version": 1,
        "source_panel": PANEL.name,
        "scikit_learn_version": sklearn.__version__,
        "occurrence": {
            "notebook": "pred_model_1.ipynb",
            "train_feature_years": [int(train["year"].min()), int(train["year"].max())],
            "f1": occurrence_f1,
            "roc_auc": roc_auc_score(test["next_any"], probability),
        },
        "count": {
            "notebook": "pred_model_2.ipynb",
            "experiment": "Model 1B",
            "train_feature_years": [int(recent_train["year"].min()), int(recent_train["year"].max())],
            "mae": count_mae,
            "r2": r2_score(actual, expected),
            "baseline_mae": mean_absolute_error(actual, [recent_train["next_count"].mean()] * len(actual)),
        },
        "industry": {
            "notebook": "pred_model_3.ipynb",
            "outcome_years": [2023, 2025],
            "results": industries.to_dict("records"),
        },
        "predictions": predictions.to_dict("records"),
    }
    with TemporaryDirectory(dir=MODELING) as directory:
        temporary = Path(directory) / OUTPUT.name
        temporary.write_text(json.dumps(bundle, allow_nan=False, separators=(",", ":")) + "\n", encoding="utf-8")
        temporary.replace(OUTPUT)

    print(f"Exported {len(predictions):,} historical predictions for {predictions['gvkey'].nunique():,} companies.")
    print(f"Occurrence F1 {occurrence_f1:.3f}. Count MAE {count_mae:.3f} citations.")


if __name__ == "__main__":
    export()
