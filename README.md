# OSHA Violation README
## Group Members
- Maya Kareer (kareer@bc.edu)
- Sam Pergola (pergolsa@bc.edu)
- Tommy Bi (bisc@bc.edu)
- Lynda Vasquez (vasquely@bc.edu)
## Mentor
Professor Mary Ellen Carter (maryellen.carter@bc.edu)

## Data pipeline (run in this order)
- `wrds_pull.py`: pulls the S&P 1500 company list, Compustat, ExecuComp, BoardEx, S&P Global ESG scores and SEC Exhibit 21 subsidiary names from WRDS (requires a WRDS account).
- `osha_filter.py`: cuts the public Department of Labor OSHA and Wage & Hour downloads to records from 2010 onward and links injuries to their inspections.
- `osha_match.py`: cleans workplace names and matches OSHA and Wage & Hour records to S&P 1500 companies using three rules (exact parent name, exact subsidiary name, starts with parent name) with high, medium and low confidence tiers.
- `build_panel.py`: builds the company-year panel used for the analysis (high-confidence matches only) by joining the matched OSHA records, WRDS data, CEO pay ratio and Capital IQ private equity data.

## Database and private equity scripts (`database/`)
- `pe_match.py`: matches Capital IQ private equity deal targets to S&P 1500 companies using the same name-matching rules as `osha_match.py`.
- `pe_classify.py`: separates buyout from growth deals, applies the deal filters and hand-check corrections, and writes the deal list that `build_panel.py` uses for the private equity variables.
- `build_db.py`: loads the project's data into a MySQL-compatible database, with an option to build a smaller test copy.
- `validate_db.py`: runs automated checks that the database matches the source files and the panel CSV.
- `dbconfig.py`: reads database connection settings from a local `.env` file and retries a batch if the connection drops.
- `backup_db.py`: exports a loaded database to compressed CSV files with a checksum for each table.
- `restore_db.py`: restores one of those backups into a database after verifying the checksums.
- `test_reconnect.py`: tests the retry logic in `dbconfig.py` against a throwaway table in the test database.

Licensed WRDS and Capital IQ data are not included in this repository.
