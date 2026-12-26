# Prediction models

[Project overview](../) · [Historical predictions](https://tommybi.shinyapps.io/DSCapstone/) · [Dashboard export code](../dashboard/modeling/export_dashboard_predictions.py)

## Choose a research question

| Question | Notebook | Approach |
| --- | --- | --- |
| Will a company have any recorded citations next year? | [Citation classification](pred_task1.ipynb) | Compare logistic regression, random forest and gradient boosting. |
| How many citations will a company have next year? | [Industry models](pred_task2.ipynb) | Fit separate models by industry and compare them with the training average. |
| Does citation history help predict next year's return on assets? | [Financial outcomes](pred_task3.ipynb) | Compare regression models against a mean baseline. This analysis is separate from the dashboard. |

Feature years identify the company information used to make a prediction. Outcome years identify the following year's recorded result. For example, the classifier tests 2023 and 2024 features against 2024 and 2025 outcomes. The panel assigns citations to the calendar year the inspection opened.

## How the dashboard models differ

The [dashboard notebooks](../dashboard/modeling/) use their own numbering. Follow the prediction target to find the corresponding code.

| Dashboard target | Notebook | Test outcomes |
| --- | --- | --- |
| At least one citation | [Classification](../dashboard/modeling/pred_model_1.ipynb) | 2024–2025 |
| Company citation count | [Count regression](../dashboard/modeling/pred_model_2.ipynb) | 2024–2025 |
| Citation count by industry | [Industry regression](../dashboard/modeling/pred_model_3.ipynb) | 2023–2025 |

The app reads [saved company predictions](../dashboard/modeling/dashboard_predictions.json) and [industry results](../dashboard/modeling/model3_industry_test_results.csv). These are historical tests. The [earlier count experiment](unused_pred_model_2.ipynb) is retained for its missing-data visualization.

To rerun the research notebooks, update the input paths to an authorized copy of `firm_year_panel_high_confidence.csv`. The [dashboard guide](../dashboard/) explains which features work with the public files.
