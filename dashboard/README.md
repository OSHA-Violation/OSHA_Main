# OSHA company dashboard

[Open the hosted dashboard](https://tommybi.shinyapps.io/DSCapstone/) to search companies, explore citation histories and compare historical predictions with recorded outcomes.

![Company overview](outputs/dashboard/paper_figures/company-overview.jpg)

## Run locally

From the `dashboard` folder, run these commands in R. Install the packages once.

```r
install.packages(c("shiny", "bslib", "bsicons", "jsonlite", "curl", "svglite"))
shiny::runApp("OSHA_dashboard.R")
```

The public files support industry trends, statistical findings and model performance. The two files in `Matched_to_company_data/` contain only the inspection and citation fields used to build the industry charts. Counts use the inspection opening year and include high- and medium-confidence matches. The statistical findings and company predictions use high-confidence matches.

### Company search and financial data

Team members with access to the research data can add these files locally and restart the app. Paths are relative to this folder.

| Local path | Purpose |
| --- | --- |
| `firm_year_panel_high_confidence.csv` | Company names, search, annual statistics and links to historical predictions |
| `outputs/dashboard/statistical_results/data/firm_year_panel_high_confidence.csv` | The same panel for the high-confidence data loader and Python prediction export |
| `WRDS/sp1500_universe.csv` | Optional listing and ticker checks for Yahoo Finance |

Keep the financial and ownership datasets outside version control. Yahoo Finance quotes require network access. The 2024 and 2025 predictions are historical tests.

## Analysis files

- `modeling/` contains the three prediction notebooks, industry results, the export script and saved company predictions. Prediction notebook outputs were cleared to omit raw company data previews.
- `outputs/dashboard/statistical_results/` contains the four statistical notebooks, their figures and the verified results used by the app. The app filters the results to the high-confidence panel.
- `outputs/dashboard/import_statistical_notebooks.py` reads saved notebook outputs. Each notebook expects its input panel in the working directory.
- The [industry view](outputs/dashboard/paper_figures/industry-trends.jpg) and [prediction view](outputs/dashboard/paper_figures/historical-predictions.jpg) show how to use the dashboard.

![Dashboard architecture](outputs/dashboard/paper_figures/dashboard-architecture.png)
