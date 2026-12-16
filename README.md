# OSHA Violation README
## Group Members
- Maya Kareer (kareer@bc.edu)
- Sam Pergola (pergolsa@bc.edu)
- Tommy Bi (bisc@bc.edu)
- Lynda Vasquez (vasquely@bc.edu)
## Mentor
Professor Mary Ellen Carter (maryellen.carter@bc.edu)

## Data
- `wrds_pull.py`: pulls the S&P 1500 company list, Compustat, ExecuComp, BoardEx, S&P Global ESG scores and SEC Exhibit 21 subsidiary names from WRDS (requires a WRDS account)
- `osha_filter.py`: cuts the public Department of Labor OSHA and Wage & Hour downloads to records from 2010 onward and links injuries to their inspections
- `osha_match.py`: cleans workplace names and matches OSHA and Wage & Hour records to S&P 1500 companies using the three rules with high, medium and low confidence tiers.
- `build_panel.py`: builds the company-year panel used for the analysis (high-confidence matches only) by joining the matched OSHA records, WRDS data, CEO pay ratio and Capital IQ private equity data.


