# Statistical analysis

[Project overview](../) · [Dashboard](https://tommybi.shinyapps.io/DSCapstone/) · [Saved estimates and tests](../dashboard/outputs/dashboard/statistical_results/notebook_results.json)

## Which company characteristics are associated with citations?

Start with the [high-confidence regression](High%20Confidence%20Only%20ProgressReport1Statistical%20Modeling.ipynb). The outcome is recorded citation items per 1,000 employees. The model accounts for repeated observations by allowing each company to have its own baseline rate.

| Sample | Company-years | Companies |
| --- | ---: | ---: |
| Full high-confidence panel | 34,394 | 2,848 |
| Observations with all six model variables | 13,559 | 2,072 |

The estimated coefficient on the log CEO-to-worker pay ratio was **−0.040** (95% confidence interval −0.072 to −0.009, *p* = 0.013). The model also includes employee count, return on assets, board independence and leverage. The [original panel notebook](ProgressReport1Statistical%20Modeling.ipynb) provides a comparison using a broader set of matches.

## How do outcomes differ by private equity ownership?

Both notebooks compare injuries, fatalities, citation counts and initial and current penalties. They answer different questions.

| Notebook | Which observations enter the comparison? |
| --- | --- |
| [All company-years](Progress%20Report%202.ipynb) | Includes years with zero recorded citations. |
| [Company-years with citations](Has%20Violations%20Split%20Progress%20Report%202.ipynb) | Includes only years with at least one recorded citation. This comparison cannot tell us which group is more likely to receive a citation. |

## Running the notebooks

The notebooks use Google Colab paths. To rerun them, point the input cells to an authorized local or Drive copy of `firm_year_panel_high_confidence.csv`. The original comparison uses `firm_year_panel_11_9.csv`. Neither panel is included in this repository. You can read the saved outputs without running the code.
