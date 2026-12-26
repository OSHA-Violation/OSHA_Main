# OSHA citations at U.S. public companies

**Boston College Data Science Capstone** &nbsp; · &nbsp; [Open the dashboard ↗](https://tommybi.shinyapps.io/DSCapstone/) &nbsp; · &nbsp; [Statistical analysis](Statistical%20Analysis/) &nbsp; · &nbsp; [Prediction models](models/) &nbsp; · &nbsp; [Run locally](dashboard/#run-locally)

Which company characteristics are associated with recorded OSHA citations? Can we predict which companies will have a recorded citation the next year? We linked workplace inspections to public companies and compared our predictions with what OSHA recorded.

| Public companies | Company-years | Study period |
| :---: | :---: | :---: |
| **2,848** | **34,394** | **2010–2025** |

## Explore the dashboard

Try searching for **Apple** and selecting **2025**. Compare its citation count with its penalties, then open **Predictions** to see how close the model came. Click a screenshot to enlarge it.

| Company overview | Industry trends | Historical predictions |
| :---: | :---: | :---: |
| ![Company details, citations and penalties](dashboard/outputs/dashboard/paper_figures/company-overview.jpg) | ![Yearly citations for two industries](dashboard/outputs/dashboard/paper_figures/industry-trends.jpg) | ![Predicted and recorded citations side by side](dashboard/outputs/dashboard/paper_figures/historical-predictions.jpg) |

## What we found

- **CEO pay and citation rates.** Among 13,559 company-years with complete data, a higher log CEO-to-worker pay ratio was associated with a slightly lower citation rate per 1,000 employees. The [regression](Statistical%20Analysis/High%20Confidence%20Only%20ProgressReport1Statistical%20Modeling.ipynb) cannot establish causation.
- **Predicting citations.** In 2024–2025, the random forest flagged **547 of 802** company-years with a recorded citation (68.2% recall). Of the **1,035** company-years it flagged, **52.9%** had a recorded citation. [View the historical predictions](dashboard/modeling/dashboard_predictions.json).
- **Industry differences.** The random forest explained about 74% of the variation in citation counts in transportation and warehousing. In finance and insurance, the historical industry average performed better. [Compare industry results](dashboard/modeling/model3_industry_test_results.csv).

> [!NOTE]
> A zero means we found no matching citation in the records. A workplace may have gone uninspected, or its name may not have matched the parent company. Industry charts include high- and medium-confidence matches. The main regression and company predictions use high-confidence matches only.

## Find the code

| If you want to… | Start here |
| --- | --- |
| Explore the data without installing anything | [Hosted dashboard](https://tommybi.shinyapps.io/DSCapstone/) |
| Run the R Shiny app or see which data are public | [Dashboard setup](dashboard/) · [R source](dashboard/OSHA_dashboard.R) |
| Compare firm characteristics and private equity ownership | [Statistical notebooks](Statistical%20Analysis/) |
| Predict citations or study subsequent financial outcomes | [Research models](models/) · [Dashboard models](dashboard/modeling/) |
| Understand how workplaces map to public companies | [Matching rules](osha_match.py) · [Company-year panel](build_panel.py) |

## How we linked the data

OSHA records identify workplaces by name. Financial records identify companies by a unique code called `gvkey`. A worksite may use the name of a subsidiary, so joining on the parent name alone would miss valid matches.

1. **Prepare the sources.** [Pull company data](wrds_pull.py) from WRDS, including Compustat, ExecuComp, BoardEx, ESG scores and SEC subsidiary lists. [Filter Department of Labor records](osha_filter.py) from 2010 onward and link injuries to inspections.
2. **Match workplaces to companies.** [Standardize names](osha_match.py), check parent and subsidiary names, and assign each match a confidence level.
3. **Identify private equity deals.** [Match Capital IQ targets](database/pe_match.py), then [classify buyouts and growth investments](database/pe_classify.py) and apply manual corrections.
4. **Build the panel.** [Combine the sources](build_panel.py) with CEO pay ratios and ownership information to produce one row per company and fiscal year. Citation counts use the year an inspection opened.

The public repository includes code, selected OSHA data and saved model outputs. Rebuilding the full panel requires separate access to WRDS, Capital IQ and the other source files listed in [the panel script](build_panel.py).

<details>
<summary><strong>Database setup, validation and backups</strong></summary>

| Task | Scripts |
| --- | --- |
| Read local connection settings and retry interrupted batches | [dbconfig.py](database/dbconfig.py) · [test_reconnect.py](database/test_reconnect.py) |
| Load a full or test MySQL-compatible database and compare it with the source files | [build_db.py](database/build_db.py) · [validate_db.py](database/validate_db.py) |
| Export compressed CSVs and verify their checksums before restoring | [backup_db.py](database/backup_db.py) · [restore_db.py](database/restore_db.py) |

</details>

## Team

[Maya Kareer](mailto:kareer@bc.edu) · [Sam Pergola](mailto:pergolsa@bc.edu) · [Tommy Bi](mailto:bisc@bc.edu) · [Lynda Vasquez](mailto:vasquely@bc.edu)

**Faculty mentor** &nbsp; [Professor Mary Ellen Carter](mailto:maryellen.carter@bc.edu)
