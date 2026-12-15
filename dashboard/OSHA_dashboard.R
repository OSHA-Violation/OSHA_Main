# OSHA company dashboard -------------------------------------------------------
# Author: Sichao Bi
# Updated: 2026-12-02
#
# Open this file in RStudio and click Run App, or run from the dashboard folder:
# shiny::runApp("OSHA_dashboard.R")
#
# One-time dependencies: install.packages(c("shiny", "bslib", "bsicons", "jsonlite", "curl"))
# Optional for SVG charts: install.packages("svglite")
# Reads local company metadata and the matched OSHA inspection and violation CSVs
# plus the saved statistical-notebook outputs. Loads observed company statistics
# from the available panel and fetches market quotes from Yahoo Finance.
# Reads historical company predictions exported from the modeling notebooks.

required_packages <- c("shiny", "bslib", "bsicons", "jsonlite", "curl")
missing_packages <- required_packages[!vapply(
    required_packages, requireNamespace, quietly = TRUE, FUN.VALUE = logical(1)
)]
if (length(missing_packages)) {
    stop("Install the missing packages first: install.packages(c(",
         paste(sprintf('"%s"', missing_packages), collapse = ", "), "))",
         call. = FALSE)
}
library(shiny)
svg_plots_available <- requireNamespace("svglite", quietly = TRUE)

# Paths and company directory --------------------------------------------------
find_app_directory <- function() {
    configured <- getOption("osha.dashboard.root", NULL)
    if (!is.null(configured)) return(normalizePath(configured, mustWork = TRUE))
    source_files <- unlist(lapply(sys.frames(), function(frame) {
        value <- get0("ofile", envir = frame, inherits = FALSE)
        if (is.character(value)) value else character()
    }), use.names = FALSE)
    command_file <- sub("^--file=", "", grep("^--file=", commandArgs(), value = TRUE))
    files <- c(rev(source_files), command_file)
    app_file <- files[basename(files) == "OSHA_dashboard.R" & file.exists(files)]
    if (length(app_file)) return(dirname(normalizePath(app_file[[1]])))

    working_directory <- normalizePath(getwd())
    if (file.exists(file.path(working_directory, "OSHA_dashboard.R"))) return(working_directory)

    # Running selected lines in RStudio may leave the script path out of the call stack.
    if (Sys.getenv("RSTUDIO") == "1" && requireNamespace("rstudioapi", quietly = TRUE)) {
        editor_file <- tryCatch(rstudioapi::getSourceEditorContext()$path,
                                error = function(e) NULL)
        if (length(editor_file) == 1L && identical(basename(editor_file), "OSHA_dashboard.R") &&
            file.exists(editor_file)) {
            return(dirname(normalizePath(editor_file)))
        }
    }
    working_directory
}
APP_DIR <- find_app_directory()

first_text <- function(values, fallback = "") {
    values <- trimws(as.character(values))
    values <- values[!is.na(values) & nzchar(values)]
    if (length(values)) values[[1]] else fallback
}
normalize_company_id <- function(values) sub("^0+(?=.)", "", trimws(values), perl = TRUE)

read_csv_columns <- function(path, required, optional = character()) {
    header <- names(read.csv(path, nrows = 0, check.names = FALSE))
    missing <- setdiff(required, header)
    if (length(missing)) stop(basename(path), " is missing ", paste(missing, collapse = ", "), call. = FALSE)
    classes <- ifelse(header %in% c(required, optional), "character", "NULL")
    result <- read.csv(path, colClasses = classes, stringsAsFactors = FALSE,
                       check.names = FALSE, na.strings = c("", "NA", "NaN"))
    for (column in setdiff(optional, names(result))) {
        result[[column]] <- rep(NA_character_, nrow(result))
    }
    result
}
read_metadata <- function(path) {
    result <- read_csv_columns(path, c("gvkey", "conm"),
                              c("tic", "year", "naics", "naicsh", "in_sp1500_current", "dldte"))
    result$gvkey <- normalize_company_id(result$gvkey)
    result
}
empty_directory <- function() {
    result <- data.frame(id = character(), name = character(), ticker = character(),
                         naics = character(), current_listing = logical(),
                         label = character(), stringsAsFactors = FALSE)
    result$years <- I(list())
    attr(result, "directory_source") <- "No company directory connected"
    result
}
load_company_directory <- function(root) {
    panel_files <- list.files(root, pattern = "^firm_year_panel.*\\.csv$", full.names = TRUE)
    if (length(panel_files)) {
        panel_files <- panel_files[order(file.info(panel_files)$mtime, decreasing = TRUE)]
    }
    universe_file <- file.path(root, "WRDS", "sp1500_universe.csv")
    candidates <- unique(c(panel_files, universe_file,
                           file.path(root, "WRDS", "compustat_company.csv")))
    metadata <- NULL
    for (path in candidates[file.exists(candidates)]) {
        attempt <- tryCatch(read_metadata(path), error = function(e) {
            message("Cannot read company metadata from ", basename(path), ": ", conditionMessage(e))
            NULL
        })
        if (!is.null(attempt) && nrow(attempt)) {
            metadata <- attempt
            source_name <- basename(path)
            break
        }
    }
    if (is.null(metadata)) return(empty_directory())
    metadata <- metadata[!is.na(metadata$gvkey) & !is.na(metadata$conm), , drop = FALSE]
    metadata <- metadata[nzchar(metadata$gvkey) & nzchar(trimws(metadata$conm)), , drop = FALSE]
    if (!nrow(metadata)) return(empty_directory())

    universe <- if (file.exists(universe_file)) {
        tryCatch(read_metadata(universe_file), error = function(e) NULL)
    } else NULL
    groups <- split(seq_len(nrow(metadata)), metadata$gvkey)
    rows <- lapply(names(groups), function(company_id) {
        x <- metadata[groups[[company_id]], , drop = FALSE]
        years <- suppressWarnings(as.integer(x$year))
        x <- x[order(years, decreasing = TRUE, na.last = TRUE), , drop = FALSE]
        known_years <- sort(unique(years[is.finite(years)]), decreasing = TRUE)
        current <- first_text(x$in_sp1500_current) == "1"
        delisted <- first_text(x$dldte)
        if (!is.null(universe)) {
            reference <- universe[!is.na(universe$gvkey) & universe$gvkey == company_id, , drop = FALSE]
            if (nrow(reference)) {
                current <- first_text(reference$in_sp1500_current) == "1"
                delisted <- first_text(reference$dldte)
            }
        }
        ticker <- first_text(x$tic)
        company_name <- first_text(x$conm)
        row <- data.frame(id = company_id, name = company_name, ticker = ticker,
                          naics = first_text(x$naicsh, first_text(x$naics)),
                          current_listing = current && !nzchar(delisted),
                          label = paste0(company_name, if (nzchar(ticker)) paste0(" · ", ticker) else ""),
                          stringsAsFactors = FALSE)
        row$years <- I(list(known_years))
        row
    })
    directory <- do.call(rbind, rows)
    rownames(directory) <- NULL
    directory <- directory[order(directory$name, directory$ticker), , drop = FALSE]
    attr(directory, "directory_source") <- source_name
    directory
}
company_directory <- load_company_directory(APP_DIR)
company_choices <- setNames(company_directory$id, company_directory$label)

load_company_panel <- function(root, directory, path = file.path(root, attr(directory, "directory_source"))) {
    if (!file.exists(path)) return(NULL)
    measures <- c("n_violations", "current_penalty", "pay_ratio", "roa", "emp",
                  "board_size", "board_independent_share", "esg_total", "pe_ever", "pe_current")
    data <- read_csv_columns(path, c("gvkey", "year"), c(measures, "naicsh"))
    data$gvkey <- normalize_company_id(data$gvkey)
    data$year <- suppressWarnings(as.integer(data$year))
    for (column in measures) data[[column]] <- suppressWarnings(as.numeric(data[[column]]))
    if (anyNA(data$gvkey) || anyNA(data$year) || anyDuplicated(data[c("gvkey", "year")])) {
        stop("Company statistics require unique, observed company-year keys.")
    }
    # Approved nonpositive-value rules affect this in-memory view only.
    data$emp[data$emp <= 0] <- NA_real_
    data$pay_ratio[data$pay_ratio <= 0] <- NA_real_
    attr(data, "source") <- basename(path)
    data
}
company_panel <- tryCatch(load_company_panel(APP_DIR, company_directory), error = function(error) {
    message("Cannot load company statistics: ", conditionMessage(error))
    NULL
})

STATISTICAL_DIR <- file.path(APP_DIR, "outputs", "dashboard", "statistical_results")
HIGH_CONFIDENCE_PANEL <- "firm_year_panel_high_confidence.csv"
company_panel_high <- tryCatch(
    load_company_panel(APP_DIR, company_directory, file.path(STATISTICAL_DIR, "data", HIGH_CONFIDENCE_PANEL)),
    error = function(error) {
        message("Cannot load the high-confidence company panel: ", conditionMessage(error))
        NULL
    }
)
statistical_bundle <- tryCatch({
    path <- file.path(STATISTICAL_DIR, "notebook_results.json")
    if (file.exists(path)) {
        bundle <- jsonlite::fromJSON(path)
        keep <- vapply(bundle$sources, function(source) identical(source$input_filename, HIGH_CONFIDENCE_PANEL), logical(1))
        bundle$sources <- bundle$sources[keep]
        checks <- bundle$data_verification
        if (!is.null(checks)) {
            bundle$data_verification <- checks[checks$filename %in% HIGH_CONFIDENCE_PANEL, , drop = FALSE]
        }
        bundle
    }
}, error = function(error) {
    message("Cannot load statistical notebook results: ", conditionMessage(error))
    NULL
})
notebook_results <- statistical_bundle$sources
if (length(notebook_results)) {
    addResourcePath("statistical-figures", file.path(STATISTICAL_DIR, "figures"))
}

prediction_results <- tryCatch({
    path <- file.path(APP_DIR, "modeling", "dashboard_predictions.json")
    if (file.exists(path)) {
        result <- jsonlite::fromJSON(path)
        rows <- result$predictions
        columns <- c("gvkey", "feature_year", "outcome_year", "naics2", "citation_probability",
                     "expected_citations", "recorded_citations")
        if (!isTRUE(result$schema_version == 1) || !identical(result$source_panel, HIGH_CONFIDENCE_PANEL) ||
            !is.data.frame(rows) || !all(columns %in% names(rows)) || anyNA(rows[columns])) {
            stop("The prediction export must contain high-confidence company-year results.")
        }
        rows$gvkey <- normalize_company_id(rows$gvkey)
        if (any(!nzchar(rows$gvkey)) || anyDuplicated(rows[c("gvkey", "outcome_year")]) ||
            any(rows$outcome_year != rows$feature_year + 1L) ||
            any(rows$citation_probability < 0 | rows$citation_probability > 1) ||
            any(rows$expected_citations < 0 | rows$recorded_citations < 0)) {
            stop("Prediction rows have invalid years, identifiers, or values.")
        }
        result$predictions <- rows
        result
    }
}, error = function(error) {
    message("Cannot load prediction results: ", conditionMessage(error))
    NULL
})
prediction_years <- sort(unique(prediction_results$predictions$outcome_year), decreasing = TRUE)

naics_sectors <- c(
    "11" = "Agriculture, forestry, fishing & hunting",
    "21" = "Mining, quarrying, oil & gas extraction", "22" = "Utilities",
    "23" = "Construction", "31-33" = "Manufacturing", "42" = "Wholesale trade",
    "44-45" = "Retail trade", "48-49" = "Transportation & warehousing", "51" = "Information",
    "52" = "Finance & insurance", "53" = "Real estate, rental & leasing",
    "54" = "Professional, scientific & technical services",
    "55" = "Management of companies", "56" = "Administrative, support & waste management",
    "61" = "Educational services", "62" = "Health care & social assistance",
    "71" = "Arts, entertainment & recreation", "72" = "Accommodation & food services",
    "81" = "Other services", "92" = "Public administration"
)
naics_sector_code <- function(code) {
    sector <- substr(code, 1L, 2L)
    sector[sector %in% c("31", "32", "33")] <- "31-33"
    sector[sector %in% c("44", "45")] <- "44-45"
    sector[sector %in% c("48", "49")] <- "48-49"
    sector
}
industry_name <- function(code) {
    first_text(naics_sectors[naics_sector_code(first_text(code))], "Industry not available")
}

# Keep the legacy subsector labels used by the OSHA extract (e.g., NAICS 452).
# Reference: https://www.census.gov/naics/reference_files_tools/2017_NAICS_Manual.pdf
naics_subsectors <- c(
    "111" = "Crop production",
    "112" = "Animal production & aquaculture",
    "113" = "Forestry & logging",
    "114" = "Fishing, hunting & trapping",
    "115" = "Support activities for agriculture & forestry",
    "211" = "Oil & gas extraction",
    "212" = "Mining, except oil & gas",
    "213" = "Support activities for mining",
    "221" = "Utilities",
    "236" = "Construction of buildings",
    "237" = "Heavy & civil engineering construction",
    "238" = "Specialty trade contractors",
    "311" = "Food manufacturing",
    "312" = "Beverage & tobacco product manufacturing",
    "313" = "Textile mills",
    "314" = "Textile product mills",
    "315" = "Apparel manufacturing",
    "316" = "Leather & allied product manufacturing",
    "321" = "Wood product manufacturing",
    "322" = "Paper manufacturing",
    "323" = "Printing & related support activities",
    "324" = "Petroleum & coal products manufacturing",
    "325" = "Chemical manufacturing",
    "326" = "Plastics & rubber products manufacturing",
    "327" = "Nonmetallic mineral product manufacturing",
    "331" = "Primary metal manufacturing",
    "332" = "Fabricated metal product manufacturing",
    "333" = "Machinery manufacturing",
    "334" = "Computer & electronic product manufacturing",
    "335" = "Electrical equipment, appliance & component manufacturing",
    "336" = "Transportation equipment manufacturing",
    "337" = "Furniture & related product manufacturing",
    "339" = "Miscellaneous manufacturing",
    "423" = "Durable goods merchant wholesalers",
    "424" = "Nondurable goods merchant wholesalers",
    "425" = "Wholesale electronic markets, agents & brokers",
    "441" = "Motor vehicle & parts dealers",
    "442" = "Furniture & home furnishings stores",
    "443" = "Electronics & appliance stores",
    "444" = "Building material & garden equipment stores",
    "445" = "Food & beverage stores",
    "446" = "Health & personal care stores",
    "447" = "Gasoline stations",
    "448" = "Clothing & clothing accessories stores",
    "451" = "Sporting goods, hobby, musical instrument & book stores",
    "452" = "General merchandise stores",
    "453" = "Miscellaneous store retailers",
    "454" = "Nonstore retailers",
    "481" = "Air transportation",
    "482" = "Rail transportation",
    "483" = "Water transportation",
    "484" = "Truck transportation",
    "485" = "Transit & ground passenger transportation",
    "486" = "Pipeline transportation",
    "487" = "Scenic & sightseeing transportation",
    "488" = "Support activities for transportation",
    "491" = "Postal service",
    "492" = "Couriers & messengers",
    "493" = "Warehousing & storage",
    "511" = "Publishing industries, except internet",
    "512" = "Motion picture & sound recording industries",
    "515" = "Broadcasting, except internet",
    "516" = "Internet publishing & broadcasting (legacy)",
    "517" = "Telecommunications",
    "518" = "Data processing, hosting & related services",
    "519" = "Other information services",
    "521" = "Monetary authorities & central banks",
    "522" = "Credit intermediation & related activities",
    "523" = "Securities, commodity contracts & other investments",
    "524" = "Insurance carriers & related activities",
    "525" = "Funds, trusts & other financial vehicles",
    "531" = "Real estate",
    "532" = "Rental & leasing services",
    "533" = "Lessors of nonfinancial intangible assets",
    "541" = "Professional, scientific & technical services",
    "551" = "Management of companies & enterprises",
    "561" = "Administrative & support services",
    "562" = "Waste management & remediation services",
    "611" = "Educational services",
    "621" = "Ambulatory health care services",
    "622" = "Hospitals",
    "623" = "Nursing & residential care facilities",
    "624" = "Social assistance",
    "711" = "Performing arts, spectator sports & related industries",
    "712" = "Museums, historical sites & similar institutions",
    "713" = "Amusement, gambling & recreation industries",
    "721" = "Accommodation",
    "722" = "Food services & drinking places",
    "811" = "Repair & maintenance",
    "812" = "Personal & laundry services",
    "813" = "Religious, grantmaking, civic, professional & similar organizations",
    "814" = "Private households",
    "921" = "Executive, legislative & general government support",
    "922" = "Justice, public order & safety activities",
    "923" = "Administration of human resource programs",
    "924" = "Administration of environmental quality programs",
    "925" = "Administration of housing, urban planning & community development",
    "926" = "Administration of economic programs",
    "927" = "Space research & technology",
    "928" = "National security & international affairs"
)

load_industry_history <- function(root) {
    matched_dir <- file.path(root, "Matched_to_company_data")
    inspection_path <- file.path(matched_dir, "osha_inspections_matched.csv")
    violation_path <- file.path(matched_dir, "osha_violations_matched.csv")
    if (!all(file.exists(c(inspection_path, violation_path)))) return(NULL)

    retained <- c("high", "medium")
    inspections <- read_csv_columns(inspection_path, c("activity_nr", "open_date", "naics_code", "confidence"))
    inspections <- inspections[inspections$confidence %in% retained, , drop = FALSE]
    if (!nrow(inspections)) return(NULL)
    dates <- as.Date(substr(inspections$open_date, 1L, 10L), format = "%Y-%m-%d")
    if (anyNA(dates) || anyNA(inspections$activity_nr) || anyDuplicated(inspections$activity_nr)) {
        stop("Matched inspection IDs must be present and unique, with valid opening dates.")
    }

    violations <- read_csv_columns(violation_path, c("activity_nr", "citation_id", "confidence"), "delete_flag")
    violations <- violations[violations$confidence %in% retained &
                                 !(violations$delete_flag %in% "X"), , drop = FALSE]
    inspection_rows <- match(violations$activity_nr, inspections$activity_nr)
    if (anyNA(inspection_rows) || anyNA(violations$citation_id) ||
        anyDuplicated(violations[c("activity_nr", "citation_id")])) {
        stop("Retained violation items must be unique and link to a matched inspection.")
    }
    inspection_counts <- tabulate(inspection_rows, nbins = nrow(inspections))

    # Exclude a trailing partial calendar year from year-to-year comparisons.
    latest_date <- max(dates)
    years <- as.integer(format(dates, "%Y"))
    partial_year <- format(latest_date, "%m-%d") != "12-31"
    complete <- !partial_year | years < max(years)
    codes <- trimws(inspections$naics_code[complete])
    codes[!grepl("^[0-9]{2,6}$", codes)] <- NA_character_
    sector_rows <- data.frame(year = years[complete], code = naics_sector_code(codes),
                              citations = inspection_counts[complete])
    subsector_rows <- sector_rows
    subsector_rows$code <- substr(codes, 1L, 3L)
    observations <- rbind(sector_rows, subsector_rows)
    labels <- c(naics_sectors, naics_subsectors)
    observations <- observations[observations$code %in% names(labels), , drop = FALSE]
    if (!nrow(observations)) return(NULL)

    # An industry-year with inspections and no citation items remains zero.
    totals <- aggregate(citations ~ year + code, data = observations, FUN = sum)
    list(annual = totals, years = sort(unique(years[complete])),
         labels = labels[names(labels) %in% totals$code],
         latest_date = latest_date, partial_year = partial_year)
}
industry_history <- tryCatch(load_industry_history(APP_DIR), error = function(error) {
    message("Cannot load industry trends: ", conditionMessage(error))
    NULL
})

yahoo_link <- function(company) {
    ticker <- toupper(first_text(company$ticker))
    # Verified share-class spellings, rather than assuming every period is a hyphen.
    overrides <- c("BRK.B" = "BRK-B", "BF.B" = "BF-B")
    symbol <- if (ticker %in% names(overrides)) unname(overrides[[ticker]]) else ticker
    direct <- isTRUE(company$current_listing[[1]]) &&
        grepl("^[A-Z][A-Z0-9-]{0,14}$", symbol)
    if (direct) {
        list(url = paste0("https://finance.yahoo.com/quote/", URLencode(symbol, reserved = TRUE), "/"),
             label = "View on Yahoo Finance", quote = TRUE, symbol = symbol)
    } else {
        list(url = paste0("https://finance.yahoo.com/lookup/?s=",
                          URLencode(first_text(company$name), reserved = TRUE)),
             label = "Find on Yahoo Finance", quote = FALSE)
    }
}

# Company statistics and historical predictions --------------------------------
get_company_statistics <- function(company_id, historical_year, sample = "original") {
    empty <- list(citations = NA_real_, pay_ratio = NA_real_, roa = NA_real_,
                  employees = NA_real_, penalties_usd = NA_real_,
                  esg_score = NA_real_, board_size = NA_real_, board_independence = NA_real_,
                  pe_ever = NA_real_, pe_current = NA_real_)
    data <- if (identical(sample, "high")) company_panel_high else company_panel
    if (is.null(data) || is.null(company_id) || is.null(historical_year)) return(empty)
    row <- data[data$gvkey == company_id & data$year == historical_year, , drop = FALSE]
    if (!nrow(row)) return(empty)
    list(citations = row$n_violations[[1]], pay_ratio = row$pay_ratio[[1]], roa = row$roa[[1]],
         employees = row$emp[[1]] * 1000, penalties_usd = row$current_penalty[[1]],
         esg_score = row$esg_total[[1]], board_size = row$board_size[[1]],
         board_independence = row$board_independent_share[[1]],
         pe_ever = row$pe_ever[[1]], pe_current = row$pe_current[[1]])
}
get_company_history <- function(company_id, sample = "original") {
    data <- if (identical(sample, "high")) company_panel_high else company_panel
    if (is.null(data) || is.null(company_id)) {
        return(data.frame(year = integer(), citations = numeric(), penalties_usd = numeric()))
    }
    rows <- data[data$gvkey == company_id, , drop = FALSE]
    rows <- rows[order(rows$year), , drop = FALSE]
    data.frame(year = rows$year, citations = rows$n_violations, penalties_usd = rows$current_penalty)
}

render_dashboard_plot <- function(output_id, session, draw, alt) {
    renderImage({
        width <- session$clientData[[paste0("output_", output_id, "_width")]]
        height <- session$clientData[[paste0("output_", output_id, "_height")]]
        req(isTRUE(width > 0), isTRUE(height > 0))

        vector <- svg_plots_available
        path <- tempfile(fileext = if (vector) ".svg" else ".png")
        complete <- FALSE
        on.exit(if (!complete) unlink(path), add = TRUE)

        # Keep graphics and text sized to the browser's CSS pixels.
        css_dpi <- 96
        if (vector) {
            svglite::svglite(path, width = width / css_dpi, height = height / css_dpi, bg = "transparent")
        } else {
            grDevices::png(path, width = width / css_dpi, height = height / css_dpi,
                           units = "in", res = 3 * css_dpi, bg = "transparent")
        }
        device <- grDevices::dev.cur()
        tryCatch(draw(), finally = grDevices::dev.off(device))
        complete <- TRUE

        list(src = path, contentType = if (vector) "image/svg+xml" else "image/png",
             width = width, height = height, alt = alt)
    }, deleteFile = TRUE)
}

draw_company_history <- function(history, measure, money = FALSE) {
    validate(need(nrow(history) > 0, "Choose a company to view its historical records."))
    year_bounds <- range(history$year)
    years <- seq.int(year_bounds[[1]], year_bounds[[2]])
    values <- history[[measure]][match(years, history$year)]
    values[!is.finite(values)] <- NA_real_
    validate(need(any(!is.na(values)), "Historical values are unavailable for this company and sample."))

    value_bounds <- range(0, values, na.rm = TRUE)
    if (diff(value_bounds) == 0) value_bounds <- c(0, 1)
    y_ticks <- pretty(value_bounds, n = 4)
    if (!money) y_ticks <- unique(round(y_ticks))
    y_limits <- range(y_ticks, value_bounds)
    units <- setNames(c(1e9, 1e6, 1e3, 1), c("b", "m", "k", ""))
    unit_index <- which(max(1, abs(y_ticks)) >= units)[1L]
    y_labels <- paste0(if (money) "$" else "",
                       format(y_ticks / units[[unit_index]], trim = TRUE, scientific = FALSE, drop0trailing = TRUE),
                       names(units)[[unit_index]])

    # Keep the outer ticks and points inside the drawing area.
    x_padding <- max(0.6, 0.055 * diff(year_bounds))
    y_padding <- 0.06 * diff(y_limits)
    par(mar = c(3.6, 4.6, 0.85, 1.15), mgp = c(3, 0.55, 0), family = "sans", cex.lab = 0.9, cex.axis = 0.85)
    plot(years, values, type = "n", xlim = year_bounds + c(-x_padding, x_padding),
         ylim = y_limits + c(-y_padding, y_padding), xlab = "",
         ylab = if (money) "Assessed penalties" else "Citation items",
         axes = FALSE, xaxs = "i", yaxs = "i", bty = "n", col.lab = "#405571")
    n_labels <- min(length(years), max(2L, min(8L, floor(par("pin")[[1L]] * 1.55))))
    x_ticks <- years[round(seq.int(1L, length(years), length.out = n_labels))]
    abline(h = y_ticks, col = "#e4ebf5")
    axis(1, x_ticks, tick = FALSE, col.axis = "#405571")
    mtext("Inspection year", side = 1, line = 1.9, cex = 0.9, col = "#405571")
    axis(2, y_ticks, y_labels, tick = FALSE, las = 1, col.axis = "#405571")
    lines(years, values, type = "o", col = "#245bc3", lwd = 2.5, pch = 16)
}
get_company_predictions <- function(company_id, outcome_year) {
    rows <- prediction_results$predictions
    if (is.null(rows) || is.null(company_id) || is.null(outcome_year)) return(NULL)
    found <- rows[rows$gvkey == company_id & rows$outcome_year == outcome_year, , drop = FALSE]
    if (nrow(found)) found
}
# Yahoo Finance regular-session quotes ----------------------------------------
parse_yahoo_quote <- function(body, symbol) {
    chart <- jsonlite::fromJSON(body, simplifyVector = FALSE)$chart
    if (!is.null(chart$error) || !length(chart$result)) return(NULL)
    result <- chart$result[[1L]]
    meta <- result$meta
    if (!identical(meta$symbol, symbol) || !identical(meta$instrumentType, "EQUITY") ||
        !available_number(meta$regularMarketPrice) || meta$regularMarketPrice <= 0 ||
        !available_number(meta$regularMarketTime) || meta$regularMarketTime <= 0) return(NULL)

    zone <- first_text(meta$exchangeTimezoneName, "America/New_York")
    if (!zone %in% OlsonNames()) zone <- "America/New_York"
    quote_time <- as.POSIXct(meta$regularMarketTime, origin = "1970-01-01", tz = zone)
    price <- meta$regularMarketPrice
    previous_close <- meta$regularMarketPreviousClose
    # chartPreviousClose can refer to the day before the entire requested range.
    if (!available_number(previous_close) || previous_close <= 0) {
        timestamps <- vapply(result$timestamp, function(value) {
            if (available_number(value)) value else NA_real_
        }, numeric(1))
        closes <- if (length(result$indicators$quote)) result$indicators$quote[[1L]]$close else NULL
        dates <- as.Date(as.POSIXct(timestamps, origin = "1970-01-01", tz = zone), tz = zone)
        earlier <- which(dates < as.Date(quote_time, tz = zone))
        if (length(earlier) && length(closes) == length(timestamps)) {
            latest <- earlier[[which.max(timestamps[earlier])]]
            previous_close <- closes[[latest]]
        }
    }
    change <- if (available_number(previous_close) && previous_close > 0) {
        100 * (price / previous_close - 1)
    } else NA_real_
    list(price = price, daily_change_percent = change, currency = first_text(meta$currency),
         updated_at = format(quote_time, "%b %d, %Y, %I:%M %p %Z", tz = zone))
}

yahoo_quote_cache <- new.env(parent = emptyenv())
get_market_snapshot <- function(symbol) {
    cached <- get0(symbol, envir = yahoo_quote_cache, inherits = FALSE)
    if (!is.null(cached) && difftime(Sys.time(), cached$fetched_at, units = "secs") < 120) {
        return(cached$quote)
    }
    quote <- tryCatch({
        url <- paste0("https://query2.finance.yahoo.com/v8/finance/chart/",
                      URLencode(symbol, reserved = TRUE), "?range=5d&interval=1d&includePrePost=false")
        response <- curl::curl_fetch_memory(url, curl::new_handle(connecttimeout = 2, timeout = 5))
        if (response$status_code == 200L) parse_yahoo_quote(rawToChar(response$content), symbol) else NULL
    }, error = function(error) NULL)
    yahoo_quote_cache[[symbol]] <- list(quote = quote, fetched_at = Sys.time())
    quote
}

# UI helpers ------------------------------------------------------------------
bi <- function(name, size = "1.15em") bsicons::bs_icon(name, size = size)
available_number <- function(value) {
    is.numeric(value) && length(value) == 1L && !is.na(value) && is.finite(value)
}
format_stat <- function(value, kind = "number") {
    if (!available_number(value)) return("—")
    switch(kind,
           ratio = paste0(format(round(value, 1), trim = TRUE, big.mark = ","), ":1"),
           percent = sprintf("%.1f%%", 100 * value),
           expected = sprintf("%.1f", value),
           money = paste0("$", format(round(value), trim = TRUE, big.mark = ",")),
           format(round(value), trim = TRUE, big.mark = ",", scientific = FALSE))
}
metric_tile <- function(label, value, note, icon_name = NULL, kind = "number", accent = FALSE) {
    tags$section(class = paste("metric-tile", if (accent) "accent-metric"),
                 tags$div(class = "metric-top", tags$span(label), if (!is.null(icon_name)) bi(icon_name)),
                 tags$div(class = "metric-value", format_stat(value, kind)),
                 tags$p(class = "metric-note", note))
}
panel <- function(title, subtitle = NULL, ..., class = "") {
    tags$section(class = paste("content-panel", class),
                 tags$div(class = "panel-heading", tags$h3(title), if (!is.null(subtitle)) tags$p(subtitle)), ...)
}
detail_list <- function(labels, values) {
    tags$dl(class = "detail-list", lapply(seq_along(labels), function(i) {
        tags$div(class = "detail-row", tags$dt(labels[[i]]), tags$dd(values[[i]]))
    }))
}
year_span <- function(company) {
    years <- company$years[[1]]
    if (!length(years)) return("Year coverage not connected")
    if (length(years) == 1L) as.character(years) else paste0(min(years), "–", max(years))
}

# Statistical findings from the high-confidence panel --------------------------
# Loaded by OSHA_dashboard.R after its data providers and UI helpers.

research_labels <- c(
    Intercept = "Intercept",
    violations_per_1k_emp = "Citations per 1,000 employees",
    log_pay_ratio = "Log CEO-to-worker pay ratio",
    emp = "Employees (thousands)",
    roa = "Return on assets",
    board_independent_share = "Independent directors (share)",
    leverage = "Leverage",
    n_injured_workers = "Recorded injured workers",
    n_fatalities = "Recorded fatalities",
    n_violations = "Recorded citation items",
    initial_penalty = "Initial assessed penalties ($)",
    current_penalty = "Current assessed penalties ($)",
    pe_ever = "Reported PE history",
    pe_current = "Reported current PE flag"
)
research_measures <- setNames(names(research_labels)[3:7], unname(research_labels[3:7]))
pe_measures <- setNames(c("n_violations", "current_penalty", "initial_penalty", "n_injured_workers", "n_fatalities"),
                       unname(research_labels[c("n_violations", "current_penalty", "initial_penalty", "n_injured_workers", "n_fatalities")]))

research_p <- function(value) {
    printed <- as.character(value)
    p <- suppressWarnings(as.numeric(printed))
    if (!available_number(p) || p < 0 || p > 1) return("—")
    stars <- c("***", "**", "*", "")[[1L + sum(p >= c(0.001, 0.01, 0.05))]]
    label <- if (p == 0) "<0.001" else printed
    if (nzchar(stars)) paste(label, stars) else label
}
research_significance_note <- "Significance from saved p-values · * p < 0.05 · ** p < 0.01 · *** p < 0.001. Printed zeros appear as <0.001."
research_mean <- function(value, variable) {
    if (grepl("penalty", variable)) paste0("$", formatC(value, format = "f", digits = 2, big.mark = ",")) else sprintf("%.2f", value)
}
research_table <- function(data, caption = NULL) {
    tags$div(class = "research-table-scroll",
             tags$table(class = "method-table research-table",
                        if (!is.null(caption)) tags$caption(caption),
                        tags$thead(tags$tr(lapply(names(data), function(name) tags$th(scope = "col", name)))),
                        tags$tbody(lapply(seq_len(nrow(data)), function(i) {
                            tags$tr(lapply(data[i, ], function(value) tags$td(value)))
                        }))))
}

prediction_year_span <- function(years) paste(unique(range(years)), collapse = "–")

prediction_model_table <- function(results) {
    if (is.null(results)) return(tags$p(class = "plain-note", "The model results are unavailable."))
    industries <- results$industry$results
    top_industry <- industries[which.max(industries$r2), , drop = FALSE]
    years <- prediction_year_span(results$predictions$outcome_year)
    report <- data.frame(
        Study = c("At least one citation", "Citation count", "Citation count by industry"),
        Model = c("Random Forest", "Random Forest", top_industry$model),
        `Test outcome years` = c(years, years, prediction_year_span(results$industry$outcome_years)),
        F1 = c(sprintf("%.3f", results$occurrence$f1), "—", "—"),
        `ROC AUC` = c(sprintf("%.3f", results$occurrence$roc_auc), "—", "—"),
        MAE = c("—", sprintf("%.2f citations", results$count$mae),
                sprintf("%.2f citations", top_industry$mae)),
        `R²` = c("—", sprintf("%.3f", c(results$count$r2, top_industry$r2))),
        check.names = FALSE
    )
    tagList(
        htmltools::tagAppendAttributes(research_table(report), tabindex = "0", role = "region",
                                        `aria-label` = "Reported test results table"),
        tags$p(class = "plain-note prediction-study-note",
               sprintf("The industry result is for %s, which had the highest reported R² among %d sectors.",
                       top_industry$industry, nrow(industries))),
        tags$dl(class = "prediction-metric-definitions",
                tags$div(tags$dt("F1"),
                         tags$dd("Balances how often citation flags are correct with how many actual cases are caught. Higher is better.")),
                tags$div(tags$dt("ROC AUC"),
                         tags$dd("Measures how well the model ranks company-years with citations above those without. Higher is better.")),
                tags$div(tags$dt("MAE"),
                         tags$dd("Mean absolute error, the average size of a prediction error Lower is better.")),
                tags$div(tags$dt("R²"),
                         tags$dd("Compares squared prediction error with the baseline test set mean. Higher is better.")))
    )
}

prediction_method_notes <- function(results) {
    if (is.null(results)) return(tags$p("The model results are unavailable."))
    rows <- results$predictions
    tags$ul(
        tags$li(sprintf("The occurrence model trains on %s feature years. The count model (%s in its notebook) trains on %s.",
                        prediction_year_span(results$occurrence$train_feature_years), results$count$experiment,
                        prediction_year_span(results$count$train_feature_years))),
        tags$li(sprintf("Both models were tested on %s company-years. The tests use %s features and %s outcomes.",
                        format_stat(nrow(rows)), prediction_year_span(rows$feature_year),
                        prediction_year_span(rows$outcome_year))),
        tags$li("The occurrence model uses profitability, leverage, assets, employees, board size, and industry. The count model adds the feature year and its recorded citation count."),
        tags$li(sprintf("The count model's average absolute error is %.2f citations. Using the training mean gives an average absolute error of %.2f citations.",
                        results$count$mae, results$count$baseline_mae)),
        tags$li("The industry study uses 2022–2024 features to predict 2023–2025 citation counts.")
    )
}

statistical_findings_ui <- if (!length(notebook_results)) {
    tags$section(class = "content-panel",
                 tags$h2(class = "industry-title", "Statistical findings"),
                 tags$p(class = "plain-note", "Connect the imported high-confidence notebook results to explore the research findings."))
} else {
    tags$section(
        class = "research-content",
        tags$p(class = "plain-note", "Results use the high-confidence OSHA match panel."),
        bslib::navset_pill(
            id = "research_section", selected = "characteristics",
            bslib::nav_panel(
                "Firm characteristics", value = "characteristics",
                tags$section(
                    class = "content-panel research-panel",
                    tags$div(class = "research-controls",
                             selectInput("regression_measure", "Characteristic", width = "100%", selectize = FALSE,
                                         choices = c("All five characteristics" = "all", research_measures))),
                    tags$p(class = "input-help", "Outcome · recorded citation items per 1,000 employees. Company random-intercept model, fitted on complete cases."),
                    uiOutput("regression_sample_summary"),
                    tags$h3("Estimated relationships"),
                    imageOutput("regression_forest", height = "355px"),
                    tags$p(class = "plain-note", "Dots show saved coefficient estimates; bars show 95% confidence intervals. Coefficients use each characteristic’s original units."),
                    uiOutput("regression_coefficients"),
                    tags$p(class = "plain-note", research_significance_note),
                    tags$p(class = "plain-note", "Coefficients were saved to three decimal places. The employee coefficient rounds to −0.000. The fitted model omits year and industry fixed effects.")
                ),
                tags$div(
                    class = "two-column",
                    panel("Exploratory correlations", "Pairwise correlations with the recorded citation rate.",
                          imageOutput("research_correlations", height = "310px")),
                    panel("Data coverage", "Missing values in the six regression variables, before complete-case selection.",
                          imageOutput("research_missingness", height = "310px"))
                ),
                tags$details(class = "content-panel research-panel",
                             tags$summary("Regression and Statistical Model Notes"),
                             tags$div(class = "method-copy",
                                      tags$ul(tags$li("A higher log CEO-to-worker pay ratio is associated with a lower recorded citation rate in this model. The estimate meets the 5% significance threshold."),
                                              tags$li("The leverage estimate is positive, and its 95% confidence interval includes zero."),
                                              tags$li("The model converged after an optimizer retry."),
                                              tags$li("Correlations and regressions use different missing-value rules."),
                                              tags$li("CEO pay ratio uses a log transform. Employee counts use thousands. ROA, leverage, and board independence use fractions."))))
            ),
            bslib::nav_panel(
                "Private equity", value = "private_equity",
                tags$section(
                    class = "content-panel research-panel",
                    tags$div(class = "research-controls pe-controls",
                             selectInput("pe_sample", "Company-years", width = "100%", selectize = FALSE,
                                         choices = c("All company-years" = "pe_all", "Company-years with citations" = "pe_cited")),
                             selectInput("pe_unit", "Observation unit", width = "100%", selectize = FALSE,
                                         choices = c("Company-year observations" = "annual", "One average per company" = "company")),
                             selectInput("pe_group", "PE definition", width = "100%", selectize = FALSE,
                                         choices = setNames(c("pe_ever", "pe_current"), research_labels[c("pe_ever", "pe_current")])),
                             selectInput("pe_measure", "Outcome", width = "100%", selectize = FALSE, choices = pe_measures)),
                    uiOutput("pe_sample_summary"),
                    imageOutput("pe_means_plot", height = "310px"),
                    uiOutput("pe_selected_result"),
                    tags$h3("Results across outcomes"),
                    uiOutput("pe_results_table"),
                    tags$p(class = "plain-note", research_significance_note),
                    tags$p(class = "plain-note", "Welch’s test compares means; Mann–Whitney compares distributions. Cohen’s d uses the notebook’s direction, flag 0 minus flag 1.")
                ),
                tags$details(
                    class = "content-panel research-panel", open = TRUE,
                    tags$summary("How to read the PE comparisons"),
                    tags$div(class = "method-copy",
                             tags$ul(tags$li("PE labels are source snapshot indicators. A current flag repeated across company history does not establish ownership in each year."),
                                     tags$li("The annual tests treat repeated company-years as independent observations. The one-average-per-company check gives each company one observation."),
                                     tags$li("The saved company-level checks cover the PE-history flag. For both the all-year and cited-only comparisons, every saved company-level Welch and Mann–Whitney p-value exceeds 0.05."),
                                     tags$li("Some mean and rank tests disagree, especially for penalties. Large means can coexist with small standardized effects and different distribution shapes."),
                                     tags$li("The cited-only sample conditions on having at least one citation in a year. It describes severity among those observations, rather than citation occurrence."),
                                     tags$li("The tests use unadjusted p-values and omit industry, year, and company-size adjustments. Company matches, ownership timing, and inspection activity affect interpretation."),
                                     tags$li("A before-and-after buyout design would require verified transaction dates and historical ownership. These comparisons use the reported PE flags."))))
            )
            # Sources & figures is hidden for now. Its saved results remain connected.
            # , bslib::nav_panel(
            #     "Sources & figures", value = "sources",
            #     tags$section(
            #         class = "content-panel research-panel",
            #         tags$div(class = "research-controls",
            #                  selectInput("research_notebook", "Source notebook", width = "100%", selectize = FALSE,
            #                              choices = setNames(names(notebook_results), vapply(notebook_results, `[[`, character(1), "title"))),
            #                  selectInput("research_figure", "Saved figure", choices = character(), width = "100%", selectize = FALSE)),
            #         uiOutput("research_source_details"),
            #         uiOutput("research_saved_figure"),
            #         tags$div(class = "research-downloads",
            #                  downloadButton("download_research_notebook", "Download source notebook", class = "research-download", icon = NULL),
            #                  downloadButton("download_research_figure", "Download saved figure", class = "research-download", icon = NULL),
            #                  downloadButton("download_notebook_results", "Download all saved results", class = "research-download", icon = NULL))
            #     ),
            #     panel("Source coverage", "The data summaries were checked against the supplied CSVs. Model coefficients and test statistics come from the notebooks’ saved outputs.",
            #           uiOutput("research_coverage_table")),
            #     panel("Missing values in the selected notebook", "Reported counts before the notebook’s missing-value exclusions.",
            #           uiOutput("research_source_missingness")),
            #     uiOutput("research_sector_summary")
            # )
        )
    )
}

register_statistical_outputs <- function(input, output, session) {
    model <- notebook_results$regression_high
    regression_rows <- reactive({
        req(model, input$regression_measure)
        variables <- if (identical(input$regression_measure, "all")) research_measures else input$regression_measure
        rows <- model$coefficients
        rows[rows$variable %in% variables, , drop = FALSE]
    })
    coefficient_table <- reactive({
        data <- regression_rows()
        data.frame(Characteristic = unname(research_labels[data$variable]),
                   Estimate = data$coefficient_printed,
                   `95% interval` = sprintf("[%.3f, %.3f]", data$lower, data$upper),
                   `p-value` = vapply(data$p_printed, research_p, character(1)), check.names = FALSE)
    })
    output$regression_sample_summary <- renderUI({
        req(model)
        rows <- model$missingness$rows[[1]]
        tags$div(class = "research-metrics",
                 metric_tile("Panel company-years", rows, "Before complete-case selection"),
                 metric_tile("Model company-years", model$observations, "All six variables observed"),
                 metric_tile("Companies in model", model$companies, "Company random intercepts"),
                 metric_tile("Excluded company-years", rows - model$observations, "Missing at least one model variable"))
    })
    output$regression_coefficients <- renderUI(research_table(coefficient_table()))
    output$regression_forest <- render_dashboard_plot("regression_forest", session, function() {
        data <- regression_rows()
        req(nrow(data) > 0L)
        variables <- unname(research_measures)[unname(research_measures) %in% data$variable]
        y <- match(data$variable, variables)
        narrow <- session$clientData$output_regression_forest_width < 650
        par(mar = c(4.5, if (isTRUE(narrow)) 8.5 else 12, 1, 0.7), mgp = c(2.7, 0.6, 0), family = "sans")
        limits <- range(c(0, data$lower, data$upper))
        padding <- max(diff(limits) * 0.08, 0.01)
        plot(NA, xlim = limits + c(-padding, padding), ylim = c(length(variables) + 0.7, 0.3),
             xlab = "Coefficient", ylab = "", yaxt = "n", bty = "n", col.lab = "#405571")
        abline(v = 0, col = "#8494ac", lty = 2)
        for (i in seq_along(variables)) abline(h = i, col = "#edf1f7")
        labels <- vapply(research_labels[variables], function(label) paste(strwrap(label, if (isTRUE(narrow)) 16 else 28), collapse = "\n"), character(1))
        axis(2, seq_along(variables), labels, las = 1, tick = FALSE, cex.axis = 0.82, col.axis = "#405571")
        segments(data$lower, y, data$upper, y, col = "#ac4a16", lwd = 2)
        points(data$coefficient, y, pch = 16, cex = 1.1, col = "#ac4a16")
    }, alt = "Coefficient estimates and 95 percent confidence intervals from the high-confidence mixed-effects model. Exact saved values appear in the table.")

    output$research_correlations <- render_dashboard_plot("research_correlations", session, function() {
        req(model)
        variables <- unname(research_measures)
        values <- model$correlations$correlation[match(variables, model$correlations$variable)]
        par(mar = c(3, 7.5, 0.7, 2.2), mgp = c(1.9, 0.5, 0), family = "sans")
        positions <- barplot(values, horiz = TRUE, col = "#ac4a16", border = NA,
                             names.arg = vapply(research_labels[variables], function(x) paste(strwrap(x, 18), collapse = "\n"), character(1)),
                             las = 1, cex.names = 0.78, xlim = range(c(-0.05, 0.01, values)),
                             xlab = "Correlation", col.lab = "#405571")
        abline(v = 0, col = "#8494ac")
        text(values, positions, sprintf("%.3f", values),
             pos = ifelse(values < 0, 2, 4), cex = 0.7, col = "#405571", xpd = NA)
    }, alt = "Pairwise correlations between citation rate and the five firm characteristics.")
    output$research_missingness <- render_dashboard_plot("research_missingness", session, function() {
        req(model)
        data <- model$missingness
        values <- 100 * data$missing / data$rows
        par(mar = c(3, 7.5, 0.7, 2.2), mgp = c(1.9, 0.5, 0), family = "sans")
        positions <- barplot(values, horiz = TRUE, col = "#245bc3", border = NA,
                             names.arg = vapply(research_labels[data$variable], function(x) paste(strwrap(x, 18), collapse = "\n"), character(1)),
                             las = 1, cex.names = 0.78, xlim = c(0, 100), xlab = "Missing (%)", col.lab = "#405571")
        text(values, positions, sprintf("%.1f%%", values), pos = 4, cex = 0.8, col = "#405571")
    }, alt = "Missing-value percentages for the six variables in the high-confidence regression notebook.")

    observeEvent(input$pe_unit, {
        choices <- c("pe_ever", if (input$pe_unit != "company") "pe_current")
        selected <- if (length(input$pe_group) == 1L && input$pe_group %in% choices) input$pe_group else choices[[1]]
        updateSelectInput(session, "pe_group", choices = setNames(choices, research_labels[choices]), selected = selected)
    })
    pe_source <- reactive({
        req(notebook_results, input$pe_sample %in% c("pe_all", "pe_cited"))
        notebook_results[[input$pe_sample]]
    })
    pe_rows <- reactive({
        source <- pe_source()
        req(input$pe_unit, input$pe_group)
        if (input$pe_unit == "company") return(source$firm_tests)
        source$tests[source$tests$group == input$pe_group, , drop = FALSE]
    })
    pe_selected <- reactive({
        data <- pe_rows()
        req(input$pe_measure)
        selected <- data[data$variable == input$pe_measure, , drop = FALSE]
        req(nrow(selected) == 1)
        selected
    })
    output$pe_sample_summary <- renderUI({
        source <- pe_source()
        company <- identical(input$pe_unit, "company")
        n <- if (company) source$firm_count else source$pe_observed_rows
        groups <- source$group_counts
        groups <- groups[groups$group == input$pe_group, , drop = FALSE]
        counts <- if (company) c(source$firm_non_pe, source$firm_pe) else groups$rows[match(c(0, 1), groups$flag)]
        tags$div(class = "research-metrics",
                 metric_tile(if (company) "Companies compared" else "Company-years compared", n,
                             if (company) "One mean per company" else "Rows with an observed PE flag"),
                 metric_tile("Reported PE flag 0", counts[[1]], if (company) "Companies" else "Company-years"),
                 metric_tile("Reported PE flag 1", counts[[2]], if (company) "Companies" else "Company-years"),
                 metric_tile("Missing PE flags", source$rows - source$pe_observed_rows, "Company-years excluded before comparison"))
    })
    output$pe_means_plot <- render_dashboard_plot("pe_means_plot", session, function() {
        row <- pe_selected()
        values <- c(row$non_pe_mean, row$pe_mean)
        par(mar = c(3.5, 4.5, 2, 0.7), mgp = c(2.5, 0.6, 0), family = "sans")
        positions <- barplot(values, names.arg = c("Reported flag 0", "Reported flag 1"),
                             ylim = c(0, max(values, 0.01) * 1.28), col = c("#8a9bb7", "#245bc3"),
                             border = NA, ylab = "Mean per observation", col.lab = "#405571", cex.names = 0.9)
        title(main = research_labels[row$variable], col.main = "#17253d", cex.main = 1)
        text(positions, values, vapply(values, research_mean, character(1), variable = row$variable),
             pos = 3, col = "#17253d", cex = 1)
    }, alt = "Saved average outcome for observations with reported private-equity flag zero and one.")
    output$pe_selected_result <- renderUI({
        row <- pe_selected()
        tags$div(class = "research-result-note",
                 tags$span(tags$strong("Welch p-value "), research_p(row$welch_printed)),
                 tags$span(tags$strong("Mann–Whitney p-value "), research_p(row$mann_printed)),
                 if ("cohens_d" %in% names(row)) tags$span(tags$strong("Cohen’s d "), sprintf("%.3f", row$cohens_d)))
    })
    pe_table <- reactive({
        rows <- pe_rows()
        data <- data.frame(Outcome = unname(research_labels[rows$variable]),
                           `Flag 0 mean` = mapply(research_mean, rows$non_pe_mean, rows$variable),
                           `Flag 1 mean` = mapply(research_mean, rows$pe_mean, rows$variable),
                           `Welch p` = vapply(rows$welch_printed, research_p, character(1)),
                           `Mann–Whitney p` = vapply(rows$mann_printed, research_p, character(1)), check.names = FALSE)
        if ("cohens_d" %in% names(rows)) data[["Cohen’s d"]] <- sprintf("%.3f", rows$cohens_d)
        data
    })
    output$pe_results_table <- renderUI(research_table(pe_table()))

    selected_notebook <- reactive({
        req(notebook_results, input$research_notebook %in% names(notebook_results))
        notebook_results[[input$research_notebook]]
    })
    observeEvent(input$research_notebook, {
        figures <- selected_notebook()$figures
        labels <- figures$title
        if ("group" %in% names(figures)) {
            labels <- paste(research_labels[figures$group], research_labels[figures$variable], sep = " · ")
        }
        updateSelectInput(session, "research_figure", choices = setNames(figures$filename, labels), selected = tail(figures$filename, 1))
    })
    selected_figure <- reactive({
        figures <- selected_notebook()$figures
        req(input$research_figure %in% figures$filename)
        figures[figures$filename == input$research_figure, , drop = FALSE]
    })
    output$research_saved_figure <- renderUI({
        figure <- selected_figure()
        tags$figure(class = "research-source-figure",
                    tags$img(src = paste0("statistical-figures/", figure$filename), alt = figure$title),
                    tags$figcaption(class = "plain-note", paste("Original saved figure · source cell", figure$source_cell)))
    })
    output$research_source_details <- renderUI({
        source <- selected_notebook()
        tags$div(class = "method-copy research-source-details",
                 tags$p(tags$strong("Notebook "), source$filename),
                 tags$p(tags$strong("Input data "), source$input_filename),
                 tags$p("Results imported from saved outputs. Printed coefficients and p-values retain their source precision. PE figure labels reproduce the notebooks’ snapshot labels."))
    })
    output$research_coverage_table <- renderUI({
        req(notebook_results)
        data <- do.call(rbind, lapply(notebook_results, function(source) {
            data.frame(Analysis = source$title,
                       `Source company-years` = format(source$missingness$rows[[1]], big.mark = ","),
                       `Analysis observations` = format(if (source$kind == "regression") source$observations else source$pe_observed_rows, big.mark = ","),
                       `Source mean citation rate` = if (source$kind == "regression") sprintf("%.3f", source$outcome_mean) else "—",
                       `Source median citation rate` = if (source$kind == "regression") sprintf("%.3f", source$outcome_median) else "—",
                       Unit = "Company-years", check.names = FALSE)
        }))
        research_table(data, "Citation rates are items per 1,000 employees, summarized over nonmissing values in each source panel.")
    })
    output$research_source_missingness <- renderUI({
        data <- selected_notebook()$missingness
        research_table(data.frame(Variable = unname(research_labels[data$variable]),
                                  Missing = format(data$missing, big.mark = ","),
                                  `Share missing` = sprintf("%.1f%%", 100 * data$missing / data$rows), check.names = FALSE))
    })
    output$research_sector_summary <- renderUI({
        source <- selected_notebook()
        if (is.null(source$sector_summary)) return(NULL)
        sectors <- c("10" = "Energy", "15" = "Materials", "20" = "Industrials", "25" = "Consumer discretionary",
                     "30" = "Consumer staples", "35" = "Health care", "40" = "Financials", "45" = "Information technology",
                     "50" = "Communication services", "55" = "Utilities", "60" = "Real estate")
        data <- source$sector_summary
        panel("PE history by GICS sector", "All company-years in the PE notebook, using rows with an observed PE-history flag.",
              research_table(data.frame(Sector = unname(sectors[data$sector]),
                                        `Observed company-years` = format(data$observed_rows, big.mark = ","),
                                        `PE-history flag 1` = format(data$pe_history_rows, big.mark = ","),
                                        `Current PE flag 1` = format(data$pe_current_rows, big.mark = ","),
                                        `PE-history share` = sprintf("%.1f%%", data$pe_history_percent), check.names = FALSE)),
              tags$p(class = "plain-note", "Counts are company-years. The same company can contribute several observations. These GICS sectors differ from the NAICS industries used in Industry Trends."))
    })
    output$download_research_notebook <- downloadHandler(
        filename = function() selected_notebook()$filename,
        content = function(file) file.copy(file.path(STATISTICAL_DIR, "notebooks", selected_notebook()$filename), file)
    )
    output$download_research_figure <- downloadHandler(
        filename = function() selected_figure()$filename,
        content = function(file) file.copy(file.path(STATISTICAL_DIR, "figures", selected_figure()$filename), file)
    )
    output$download_notebook_results <- downloadHandler(
        filename = function() "statistical_notebook_results.json",
        content = function(file) jsonlite::write_json(statistical_bundle, file, auto_unbox = TRUE,
                                                     digits = NA, pretty = TRUE, na = "null")
    )
}

dashboard_css <- "
:root{--ink:#17253d;--muted:#65738a;--line:#e2e8f2;--blue:#2761d9;}
body{background:#f5f7fb;color:var(--ink);font-family:system-ui,-apple-system,BlinkMacSystemFont,'Segoe UI',Arial,sans-serif;}
body>.container-fluid{padding:0;}
.dashboard-content{max-width:1336px;margin:0 auto;padding:34px 38px 28px;}
.company-controls{display:grid;grid-template-columns:minmax(0,1.8fr) minmax(8rem,0.9fr) auto;align-items:end;gap:8px 16px;margin-top:18px;padding-top:18px;border-top:1px solid var(--line);}
.company-controls .shiny-input-container,.industry-controls .shiny-input-container{min-width:0;margin:0;}
.company-controls .control-label,.industry-controls .control-label{display:block;font-size:0.9375rem;font-weight:650;margin-bottom:7px;}
.company-feedback{grid-column:1/-1;}
.selectize-input,.form-select,.industry-controls select{border:1px solid #d8e0ed!important;border-radius:8px!important;min-height:48px;box-shadow:none!important;}
.selectize-input,.selectize-input>input,.selectize-dropdown,.form-select,.industry-controls select{font-size:1rem;line-height:1.4;}
.selectize-input{padding:11px 32px 11px 12px;}.selectize-dropdown{border-radius:7px;z-index:1100;}.selectize-input.focus,.form-select:focus{border-color:var(--blue)!important;}
.company-picker .plugin-clear_button .selectize-input.has-items{padding-right:61px;}
.company-picker .selectize-input>.item{display:inline-block;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;vertical-align:middle;}
.company-search-help,.company-search-status,.input-help{font-size:0.875rem;line-height:1.5;}
.company-search-help{color:var(--muted);margin:0;}
.company-search-status:not(:empty){color:#8b5920;margin-top:6px;}
.reset-button{min-height:48px;border:1px solid #dbe3ef;background:white;color:#42536d;font-size:0.9375rem;padding:10px 14px;border-radius:8px;white-space:nowrap;}
.reset-button:hover{background:#f1f6ff;border-color:#d9e5fc;color:#17469f;}
.page-heading{margin-bottom:20px;}
.page-heading h1{margin:0;font-size:30px;font-weight:760;letter-spacing:-1px;line-height:1.2;}
.company-banner{background:white;border:1px solid var(--line);border-radius:13px;padding:24px;margin-bottom:22px;}
.company-profile-header{display:flex;align-items:center;justify-content:space-between;gap:16px;}
.company-identity{display:flex;gap:17px;align-items:center;min-width:0;}.company-avatar{width:62px;height:62px;display:grid;place-items:center;border-radius:14px;background:#edf3ff;color:var(--blue);font-size:22px;font-weight:750;flex-shrink:0;}
.company-banner h2{font-size:24px;letter-spacing:-.5px;font-weight:730;margin:0;overflow-wrap:anywhere;}.company-subline{color:var(--muted);font-size:0.9375rem;line-height:1.6;margin:7px 0 0;}
.company-subline .ticker{color:#354865;font-weight:700;}.company-coverage{color:var(--muted);font-size:0.875rem;margin-top:4px;}
.external-link{display:inline-flex;flex-shrink:0;gap:8px;align-items:center;text-decoration:none;color:var(--blue);border:1px solid #d9e5fc;padding:10px 13px;border-radius:8px;font-size:0.875rem;font-weight:600;white-space:nowrap;}
.external-link:hover{background:#f1f6ff;color:#17469f;}
.lookup-notice{color:#8b5920;background:#fff7e9;border:1px solid #f3e3c9;padding:12px 15px;border-radius:9px;margin:10px 0 0;font-size:0.9375rem;}
.directory-notice{margin:0 0 20px;}
.nav-tabs{border-bottom:1px solid var(--line);margin-bottom:23px;gap:4px 20px;}.nav-tabs .nav-link{border:0;border-bottom:2px solid transparent;border-radius:0;background:transparent;padding:12px 2px;color:var(--muted);font-size:0.9375rem;font-weight:550;}
.nav-tabs .nav-link:hover{color:var(--blue);border-color:transparent;}.nav-tabs .nav-link.active{color:var(--blue);border:0;border-bottom:2px solid var(--blue);background:transparent;font-weight:700;}.nav-link svg{margin-right:6px;vertical-align:-2px;}
.section-intro{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:end;gap:5px 15px;margin:0 0 14px;}.section-intro h3{font-size:18px;font-weight:700;margin:0;}.section-intro span{color:var(--muted);font-size:0.875rem;}
.metric-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:15px;margin-bottom:22px;}.metric-tile{background:#fff;border:1px solid var(--line);border-radius:11px;padding:19px 18px 17px;min-height:143px;}
.metric-top{display:flex;justify-content:space-between;gap:10px;align-items:center;font-size:0.9375rem;color:var(--muted);line-height:1.5;}.metric-top svg{color:#7084a6;flex-shrink:0;}
.metric-value{margin-top:16px;color:var(--ink);font-size:30px;font-weight:700;letter-spacing:-1px;line-height:1.1;}.metric-note{font-size:0.875rem;color:var(--muted);margin:10px 0 0;}
.two-column{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:20px;margin-bottom:22px;}.content-panel{background:#fff;border:1px solid var(--line);border-radius:12px;padding:21px 22px;min-width:0;}
.panel-heading h3{font-size:18px;font-weight:700;margin:0 0 7px;}.panel-heading p{color:var(--muted);font-size:0.9375rem;line-height:1.6;margin:0 0 18px;}
.company-history .content-panel{display:flex;flex-direction:column;}
.company-history .shiny-image-output{height:clamp(255px,32vw,330px);min-width:0;margin-top:auto;}
.dashboard-content .shiny-image-output img{display:block;max-width:100%;height:auto;}
.detail-list{margin:9px 0 0;}.detail-row{display:flex;justify-content:space-between;gap:15px;padding:12px 0;border-bottom:1px solid #edf0f6;font-size:0.9375rem;line-height:1.6;}
.detail-row:last-child{border-bottom:0;padding-bottom:2px;}.detail-row dt{color:var(--muted);font-weight:400;}.detail-row dd{text-align:right;margin:0;color:#405571;font-weight:550;max-width:65%;overflow-wrap:anywhere;}
.market-note{color:var(--muted);font-size:0.875rem;margin-top:17px;line-height:1.6;}
.price-increase{color:#146c43;}.price-decrease{color:#b42318;}
.forecast-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:20px;margin:14px 0 18px;}.forecast-grid .metric-value{color:var(--blue);}.accent-metric{border-top:3px solid var(--blue);}
.forecast-context{display:flex;flex-wrap:wrap;gap:12px 30px;padding:15px 18px;border:1px solid var(--line);background:white;border-radius:9px;color:var(--muted);font-size:0.9375rem;}.forecast-context strong{color:#405571;font-weight:600;margin-right:6px;}
.plain-note{font-size:0.875rem;color:var(--muted);line-height:1.65;margin:15px 0;}
.method-table{width:100%;border-collapse:collapse;font-size:0.875rem;}.method-table th{text-align:left;font-weight:600;color:#405571;padding:12px 10px;background:#f6f8fc;}
.method-table td{padding:13px 10px;border-bottom:1px solid #edf1f7;color:#53657e;vertical-align:top;line-height:1.65;}.method-table tr:last-child td{border-bottom:0;}
.method-copy{font-size:0.9375rem;color:var(--muted);line-height:1.75;}.method-copy strong{color:#415773;}
.industry-title{font-size:24px;font-weight:730;letter-spacing:-.5px;margin:0 0 6px;}
.industry-description{color:var(--muted);font-size:0.9375rem;margin:0 0 22px;}
.industry-controls{display:grid;align-items:end;grid-template-columns:minmax(0,1fr) repeat(2,minmax(8rem,10rem));gap:12px 16px;}
.industry-controls .selectize-input>.item{max-width:100%;overflow-wrap:anywhere;}
.input-help{color:var(--muted);margin:8px 0 0;}
.industry-results{border-top:1px solid var(--line);margin-top:20px;padding-top:20px;}
.industry-results h3{font-size:18px;font-weight:700;margin:0 0 12px;}
.industry-totals{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,185px),1fr));gap:10px;list-style:none;margin:0 0 14px;padding:0;}
.industry-totals li{background:#f6f8fc;border:1px solid var(--line);border-radius:8px;padding:11px 13px;min-width:0;}
.industry-key{display:flex;gap:8px;align-items:baseline;color:#405571;font-size:0.875rem;line-height:1.4;}
.industry-swatch{display:inline-block;width:20px;flex:0 0 20px;border-top:3px var(--series-style) var(--series-color);align-self:flex-start;margin-top:8px;}
.industry-totals strong{display:block;font-size:1.5rem;font-variant-numeric:tabular-nums;margin:4px 0 0 28px;}
#industry_plot{height:clamp(285px,42vw,400px);}
.industry-table{margin-top:10px;}.industry-table summary{cursor:pointer;color:#224fa8;font-size:0.9375rem;font-weight:650;}
.industry-table .industry-table-scroll{overflow-x:auto;margin-top:10px;}.industry-table table{table-layout:fixed;min-width:24rem;}
.industry-table th,.industry-table td{text-align:right;font-variant-numeric:tabular-nums;overflow-wrap:anywhere;}
.industry-table th:first-child{text-align:left;width:5rem;}.industry-table tbody th{background:transparent;border-bottom:1px solid #edf1f7;}
.industry-source{border-top:1px solid var(--line);padding-top:14px;margin:20px 0 0;}
.research-content .nav-pills{gap:8px;margin:18px 0 20px;}
.research-content .nav-pills .nav-link{border:1px solid var(--line);border-radius:8px;background:white;color:#405571;font-size:0.9375rem;padding:9px 15px;}
.research-content .nav-pills .nav-link.active{background:var(--blue);border-color:var(--blue);color:white;}
.research-panel{margin-bottom:22px;}.research-panel>h3{font-size:18px;font-weight:700;margin:22px 0 12px;}
.research-controls{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;align-items:end;}
.research-controls.pe-controls{grid-template-columns:repeat(2,minmax(0,1fr));}
.research-controls .shiny-input-container{width:100%;min-width:0;margin:0;}
.research-controls label{font-size:0.9375rem;font-weight:650;}
.research-controls select{font-size:1rem;min-height:48px;border:1px solid #d8e0ed;border-radius:8px;}
.research-metrics{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin:20px 0;}
.research-metrics .metric-tile{background:#f7f9fd;min-height:145px;}
.research-table-scroll{overflow-x:auto;margin-top:12px;}.research-table{min-width:520px;}
.research-table th{white-space:nowrap;}.research-table td{font-variant-numeric:tabular-nums;}
.research-table th:first-child,.research-table td:first-child{min-width:180px;}
.prediction-report .research-table{min-width:640px;}
.prediction-report .research-table :is(th,td):nth-child(n+4){text-align:right;}
.prediction-report .research-table-scroll:focus-visible{outline:2px solid var(--blue);outline-offset:2px;}
.prediction-study-note{margin:10px 0 0;}
.prediction-metric-definitions{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px 24px;border-top:1px solid var(--line);margin:14px 0 0;padding-top:13px;font-size:0.875rem;line-height:1.5;}
.prediction-metric-definitions dt{color:#405571;font-weight:650;}.prediction-metric-definitions dd{color:var(--muted);margin:2px 0 0;}
.research-panel>summary{font-size:1rem;font-weight:650;cursor:pointer;}.research-panel .method-copy{margin-top:14px;}
.research-panel li{margin-bottom:9px;}.research-download{margin-top:12px;font-size:0.875rem;color:#245bc3;}
.research-downloads{display:flex;flex-wrap:wrap;gap:10px;}
.research-result-note{display:flex;flex-wrap:wrap;gap:12px 28px;background:#f6f8fc;border:1px solid var(--line);border-radius:8px;padding:14px 16px;margin:8px 0 22px;font-size:0.9375rem;color:#405571;}
.research-source-figure{margin:20px 0 0;}.research-source-figure img{width:100%;max-height:720px;object-fit:contain;display:block;}
.research-source-details{overflow-wrap:anywhere;}.research-source-details p{margin:10px 0;}
.company-series-note{margin:0 0 20px;}
.page-footer{border-top:1px solid var(--line);padding-top:16px;margin-top:26px;display:flex;justify-content:flex-end;flex-wrap:wrap;gap:14px 36px;color:var(--muted);font-size:0.875rem;line-height:1.65;}
.page-footer strong{color:var(--ink);display:block;font-weight:650;}.project-credit a{display:block;}
.btn:focus-visible,a:focus-visible{outline:3px solid #96b9ff;outline-offset:3px;}
@media(max-width:1100px){.dashboard-content{padding:26px 22px;}.metric-grid,.research-metrics{grid-template-columns:repeat(2,minmax(0,1fr));}.company-controls{grid-template-columns:minmax(0,1fr) auto;}.company-picker{grid-column:1/-1;}}
@media(max-width:900px){.company-history{grid-template-columns:minmax(0,1fr);}}
@media(max-width:767px){.dashboard-content{padding:22px 16px;}.page-heading h1{font-size:26px;}.two-column,.forecast-grid{grid-template-columns:1fr;}.company-banner{padding:19px;}.company-banner h2{font-size:21px;}.metric-grid{gap:10px;}.metric-tile{padding:16px 13px;}.nav-tabs{gap:0 14px;}.nav-tabs .nav-link{font-size:0.875rem;}.content-panel{padding:19px 17px;}.industry-controls{grid-template-columns:repeat(2,minmax(0,1fr));}.industry-controls .shiny-input-container:first-child{grid-column:1/-1;}}
@media(max-width:640px){.company-profile-header{flex-direction:column;align-items:flex-start;}.company-controls{grid-template-columns:repeat(2,minmax(0,1fr));}.company-picker{grid-column:1/-1;}.reset-button{justify-self:start;}.company-feedback{margin-bottom:4px;}.page-footer{flex-direction:column;}.research-controls,.research-controls.pe-controls{grid-template-columns:1fr;}}
@media(max-width:640px){.prediction-metric-definitions{grid-template-columns:1fr;}}
@media(max-width:380px){.company-controls{grid-template-columns:minmax(0,1fr);}.reset-button{justify-self:start;}}
"

# Interface -------------------------------------------------------------------
# The directory is small enough to search locally. Loading all options with the
# page avoids the remote-search race that treated a quick Enter as an unknown ID.
clear_company_search_status <- I("function() {
  var status = document.getElementById('company_search_status');
  if (status) status.textContent = '';
}")

company_controls <- tags$div(
    class = "company-controls",
    tags$div(
        class = "company-picker",
        selectizeInput(
            "company", "Company name or ticker", width = "100%",
            choices = c(setNames("", ""), company_choices), selected = "",
            options = list(
                placeholder = "Search name or ticker…", maxItems = 1,
                create = FALSE, closeAfterSelect = TRUE, maxOptions = 30,
                plugins = c("clear_button"),
                score = I("function(query) {
                  function normalize(value) {
                    return String(value).toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
                  }
                  var key = normalize(query);
                  var fallback = this.getScoreFunction(query);
                  var labelField = this.settings.labelField;
                  return function(option) {
                    var label = String(option[labelField] || '');
                    var divider = label.lastIndexOf(' · ');
                    var name = divider < 0 ? label : label.slice(0, divider);
                    var ticker = divider < 0 ? '' : label.slice(divider + 3);
                    if (key && ticker && normalize(ticker) === key) return 3;
                    if (key && normalize(name) === key) return 2;
                    return fallback(option);
                  };
                }"),
                onType = I("function(query) {
                  var status = document.getElementById('company_search_status');
                  if (status) status.textContent = query.trim() && !this.search(query).items.length
                    ? 'No companies in the research sample match this search.' : '';
                }"),
                onChange = clear_company_search_status,
                onBlur = clear_company_search_status
            )
        )
    ),
    tags$div(
        conditionalPanel("input.main_tabs === 'overview'",
                         selectInput("historical_year", "Historical financial year", width = "100%",
                                     choices = c("Select a company first" = ""))),
        if (length(prediction_years)) {
            conditionalPanel("input.main_tabs === 'predictions'",
                             selectInput("forecast_year", "Outcome year", width = "100%", selectize = FALSE,
                                         choices = as.character(prediction_years)))
        }
    ),
    actionButton("reset", "Reset selection", icon = bi("arrow-counterclockwise"), class = "reset-button"),
    tags$div(
        class = "company-feedback",
        tags$div(id = "company_search_status", class = "company-search-status", role = "status"),
        uiOutput("company_notice")
    )
)

industry_colors <- c("#245bc3", "#ac4a16", "#087965", "#7751a4")
industry_line_types <- c("solid", "dashed", "dotted", "dotdash")
industry_trends_ui <- local(tags$section(
    class = "content-panel", `aria-labelledby` = "industry-heading",
    tags$h2(id = "industry-heading", class = "industry-title", "OSHA violations by industry"),
    if (is.null(industry_history)) {
        tags$p(class = "lookup-notice", role = "status",
               "Industry history is unavailable. Check the inspection and violation CSVs in Matched_to_company_data, then restart the app.")
    } else {
        labels <- industry_history$labels
        choices <- setNames(names(labels), paste0(labels, " (", names(labels), ")"))
        examples <- intersect(c("333", "211"), names(labels))
        years <- as.character(industry_history$years)
        tagList(
            tags$div(class = "industry-controls",
                     selectizeInput("industry_codes", "Industries", width = "100%", multiple = TRUE,
                                    choices = list("NAICS sectors" = choices[choices %in% names(naics_sectors)],
                                                   "NAICS subsectors" = choices[choices %in% names(naics_subsectors)]),
                                    selected = if (length(examples)) examples else head(names(labels), 1L),
                                    options = list(placeholder = "Search by industry name or NAICS code…",
                                                   plugins = c("remove_button"), maxItems = length(industry_colors))),
                     selectInput("industry_from", "From year", years, selected = years[[1L]],
                                 selectize = FALSE, width = "100%"),
                     selectInput("industry_to", "Through year", years, selected = tail(years, 1L),
                                 selectize = FALSE, width = "100%")),
            tags$p(class = "input-help", "Select up to four industries to compare."),
            tags$div(class = "industry-results",
                     uiOutput("industry_totals"),
                     conditionalPanel(
                         "output.industry_chart_available === 'TRUE'",
                         tags$h3("Violations by year"),
                         imageOutput("industry_plot", height = NULL),
                         tags$details(class = "industry-table",
                                      tags$summary("View yearly counts"),
                                      tags$div(class = "industry-table-scroll", uiOutput("industry_table"))))),
            tags$p(class = "plain-note industry-source",
                   if (industry_history$partial_year) {
                       sprintf("The chart does not include %s, which has recorded inspection openings through %s.",
                               format(industry_history$latest_date, "%Y"), format(industry_history$latest_date, "%B %d"))
                   })
        )
    }
))

ui <- bslib::page_fluid(
    title = "OSHA Insights | Company dashboard",
    theme = bslib::bs_theme(
        version = 5, bg = "#f5f7fb", fg = "#17253d", primary = "#2761d9",
        base_font = "system-ui", heading_font = "system-ui", border_radius = "0.55rem"
    ),
    tags$head(
        tags$style(HTML(dashboard_css)),
        tags$link(rel = "icon", type = "image/svg+xml", href = paste0(
            "data:image/svg+xml,", URLencode(paste0(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">',
                '<rect width="64" height="64" rx="14" fill="#2761d9"/>',
                '<text x="32" y="43" text-anchor="middle" font-family="Arial" font-size="38" font-weight="700" fill="white">W</text></svg>'
            ), reserved = TRUE)
        ))
    ),
    tags$main(class = "dashboard-content",
              tags$header(class = "page-heading", tags$h1("Company OSHA violation insights")),
              bslib::navset_tab(id = "main_tabs", selected = "overview",
                                header = conditionalPanel(
                                    "input.main_tabs === 'overview' || input.main_tabs === 'predictions'",
                                    if (!nrow(company_directory)) {
                                        tags$div(class = "lookup-notice directory-notice", role = "status", bi("info-circle"),
                                                 " Keep the firm-year CSV beside OSHA_dashboard.R, then restart the app to enable company search.")
                                    },
                                    tags$section(class = "company-banner", `aria-labelledby` = "company-heading",
                                                 uiOutput("company_profile"), company_controls)),
                                bslib::nav_panel("Overview", value = "overview", icon = bi("grid"),
                                                 tags$div(class = "section-intro", tags$h3("Company snapshot"), textOutput("snapshot_context", inline = TRUE)),
                                                 uiOutput("overview_metrics"),
                                                 # tags$p(class = "plain-note company-series-note", "Financial measures use the selected fiscal-year label. Recorded citations and penalties use the matching calendar year of inspection opening. Missing records and zero recorded citations have different meanings."),
                                                 tags$div(class = "two-column company-history",
                                                          panel("Recorded citation history", "Recorded citation items by inspection opening year.", imageOutput("company_citation_plot", height = NULL)),
                                                          panel("Penalty history", "Current assessed penalties associated with inspections opened each year.", imageOutput("company_penalty_plot", height = NULL))),
                                                 tags$div(class = "two-column",
                                                          panel("Firm characteristics", "Latest available company identity and industry.", uiOutput("company_details")),
                                                          panel("Market snapshot", "Yahoo Finance regular-session price and change from the previous trading close.", uiOutput("market_snapshot")))),
                                bslib::nav_panel("Industry Trends", value = "industry", icon = bi("bar-chart"),
                                                 industry_trends_ui),
                                bslib::nav_panel("Statistical Findings", value = "statistics",
                                                 statistical_findings_ui),
                                bslib::nav_panel("Predictions", value = "predictions", icon = bi("graph-up-arrow"),
                                                 tags$div(class = "section-intro", tags$h3("Historical citation predictions"),
                                                          tags$span("High-confidence OSHA matches")),
                                                 uiOutput("prediction_metrics"),
                                                 panel("Reported test results", "The test years are outcome years held out from training.",
                                                       prediction_model_table(prediction_results), class = "prediction-report")),
                                # bslib::nav_panel("Data & Methods", value = "methods", icon = bi("journal-text"),
                                #                  tags$div(class = "two-column",
                                #                           panel("Data connections", "Identity metadata are separate from analytical results.", uiOutput("data_connections")),
                                #                           panel("Reading the dashboard", NULL,
                                #                                 tags$div(class = "method-copy",
                                #                                          tags$p(tags$strong("Historical financial year"), " selects the year shown on Overview. Outcome year selects the past year the model was tested on."),
                                #                                          tags$p(tags$strong("Predictions"), " use the high-confidence company panel. Industry Trends uses workplace NAICS codes from the matched OSHA extract."),
                                #                                          tags$p(tags$strong("Recorded citations"), " are retained OSHA citation records matched to a company. Missing coverage is not the same as a verified zero."),
                                #                                          tags$p(tags$strong("Industry trends"), " group citation items using the workplace industry codes recorded by OSHA. Each sector includes its subsectors. ",
                                #                                                 tags$a(href = "https://www.census.gov/naics/reference_files_tools/2017_NAICS_Manual.pdf", target = "_blank", rel = "noopener noreferrer", "Census NAICS reference"),
                                #                                                 " · ", tags$a(href = "https://www.osha.gov/data/inspection-detail-definitions", target = "_blank", rel = "noopener noreferrer", "OSHA data definitions")),
                                #                                          tags$p(tags$strong("Placeholder values"), " remain blank until reviewed data are connected. No simulated company statistics or predictions are displayed.")))),
                                #                  panel("Statistical notebook methods", "Saved results from the high-confidence OSHA match panel.",
                                #                        tags$div(class = "method-copy",
                                #                                 tags$ul(tags$li("Firm characteristics uses a complete-case linear mixed model with a company random intercept. The model omits year and industry fixed effects."),
                                #                                         tags$li("Private equity: Welch mean tests, Mann–Whitney distribution tests, Cohen’s d, and one-average-per-company sensitivity checks."),
                                #                                         tags$li("The cited-only PE analysis keeps company-years with a positive citation count."),
                                #                                         tags$li("Printed values retain saved rounding. Annual PE tests do not adjust for repeated observations of each company or multiple testing.")),
                                #                                 tags$a(href = "https://www.statsmodels.org/stable/mixed_linear.html", target = "_blank", rel = "noopener noreferrer", "Mixed-model documentation"),
                                #                                 " · ", tags$a(href = "https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.mannwhitneyu.html", target = "_blank", rel = "noopener noreferrer", "Mann–Whitney documentation"))),
                                #                  panel("Prediction methods", "The notebooks pair each feature year with the next year in the company panel.",
                                #                        tags$div(class = "method-copy", prediction_method_notes(prediction_results)),
                                #                        tags$p(class = "plain-note", "Sources are the three citation prediction notebooks in the modeling folder.")))
              ),
              tags$footer(class = "page-footer",
                          uiOutput("directory_status"),
                          tags$div(class = "project-credit",
                                   tags$strong("Boston College CSCI4900 Data Science Capstone"),
                                   tags$a(href = "https://www.bc.edu/bc-web/schools/carroll-school/faculty-research/faculty-directory/mary-ellen-carter.html",
                                          target = "_blank", rel = "noopener noreferrer",
                                          "Mentor: Professor Mary Ellen Carter")))
    )
)

# Reactive outputs ------------------------------------------------------------
server <- function(input, output, session) {
    register_statistical_outputs(input, output, session)
    selection_state <- reactive({
        id <- input$company
        if (is.null(id) || !length(id) || is.na(id[[1]]) || !nzchar(id[[1]])) return("empty")
        if (!id[[1]] %in% company_directory$id) return("unknown")
        "selected"
    })
    selected_company <- reactive({
        if (selection_state() != "selected") return(NULL)
        company_directory[company_directory$id == input$company[[1]], , drop = FALSE]
    })
    selected_year <- reactive({
        company <- selected_company()
        if (is.null(company)) return(NULL)
        year <- suppressWarnings(as.integer(input$historical_year))
        if (length(year) != 1L || is.na(year) || !year %in% company$years[[1]]) return(NULL)
        year
    })
    observeEvent(input$company, {
        company <- selected_company()
        years <- if (is.null(company)) integer() else company$years[[1]]
        if (length(years)) {
            updateSelectInput(session, "historical_year", choices = as.character(years), selected = as.character(max(years)))
        } else {
            prompt <- if (is.null(company)) "Select a company first" else "Year coverage not available"
            updateSelectInput(session, "historical_year", choices = setNames("", prompt), selected = "")
        }
    }, ignoreNULL = FALSE)
    observeEvent(input$reset, {
        updateSelectizeInput(session, "company", selected = "")
        updateSelectInput(session, "historical_year", choices = c("Select a company first" = ""), selected = "")
        if (length(prediction_years)) updateSelectInput(session, "forecast_year", selected = prediction_years[[1L]])
        bslib::nav_select("main_tabs", "overview", session = session)
    })
    statistics <- reactive({
        company <- selected_company()
        if (is.null(company) || is.null(selected_year())) return(get_company_statistics(NULL, NULL))
        get_company_statistics(company$id[[1]], selected_year(), input$company_sample)
    })
    company_history <- reactive({
        company <- selected_company()
        get_company_history(if (is.null(company)) NULL else company$id[[1]], input$company_sample)
    })
    outcome_year <- reactive({
        year <- suppressWarnings(as.integer(input$forecast_year))
        if (length(year) == 1L && year %in% prediction_years) year
    })
    predictions <- reactive({
        company <- selected_company()
        if (!is.null(company)) get_company_predictions(company$id[[1]], outcome_year())
    })
    industry_selection <- reactive({
        req(industry_history, input$industry_from, input$industry_to)
        codes <- head(intersect(input$industry_codes, names(industry_history$labels)), length(industry_colors))
        from <- suppressWarnings(as.integer(input$industry_from))
        to <- suppressWarnings(as.integer(input$industry_to))
        validate(
            need(length(codes) > 0L, "Select at least one industry to see its violation history."),
            need(length(from) == 1L && length(to) == 1L &&
                     from %in% industry_history$years && to %in% industry_history$years && from <= to,
                 "Choose a start year on or before the end year.")
        )
        years <- seq.int(from, to)
        annual <- industry_history$annual
        shown <- annual[annual$year %in% years & annual$code %in% codes, , drop = FALSE]
        counts <- matrix(NA_real_, nrow = length(years), ncol = length(codes))
        counts[cbind(match(shown$year, years), match(shown$code, codes))] <- shown$citations
        list(years = years, codes = codes, counts = counts,
             titles = paste0(unname(industry_history$labels[codes]), " (", codes, ")"))
    })
    output$industry_chart_available <- renderText({
        tryCatch(any(!is.na(industry_selection()$counts)), shiny.silent.error = function(error) FALSE)
    })
    outputOptions(output, "industry_chart_available", suspendWhenHidden = FALSE)

    output$industry_totals <- renderUI({
        selection <- industry_selection()
        years <- selection$years
        counts <- selection$counts
        validate(need(any(!is.na(counts)), "There are no matched inspections for these industries and years."))
        period <- if (length(years) == 1L) years else paste0(min(years), "–", max(years))
        swatch_style <- c("solid", "dashed", "dotted", "dashed")
        tagList(
            tags$h3(paste("Total citation items for", period)),
            tags$ul(class = "industry-totals", lapply(seq_along(selection$titles), function(i) {
                values <- counts[, i]
                total <- if (all(is.na(values))) NA_real_ else sum(values, na.rm = TRUE)
                swatch <- sprintf("--series-color:%s;--series-style:%s", industry_colors[[i]], swatch_style[[i]])
                tags$li(tags$div(class = "industry-key",
                                 tags$span(class = "industry-swatch", `aria-hidden` = "true", style = swatch),
                                 selection$titles[[i]]),
                        tags$strong(format_stat(total)))
            }))
        )
    })
    output$industry_table <- renderUI({
        selection <- industry_selection()
        tags$table(class = "method-table",
                   tags$caption("A dash marks a year with no matched inspections for that industry."),
                   tags$thead(tags$tr(tags$th(scope = "col", "Year"),
                                      lapply(selection$titles, function(title) tags$th(scope = "col", title)))),
                   tags$tbody(lapply(seq_along(selection$years), function(i) {
                       tags$tr(tags$th(scope = "row", selection$years[[i]]),
                               lapply(selection$counts[i, ], function(n) tags$td(format_stat(n))))
                   })))
    })
    output$industry_plot <- render_dashboard_plot("industry_plot", session, function() {
        selection <- industry_selection()
        counts <- selection$counts
        years <- selection$years
        req(any(!is.na(counts)))
        y_ticks <- unique(round(pretty(c(0, max(1, counts, na.rm = TRUE)), n = 5)))
        par(mar = c(3.5, 4.8, 0.6, 0.7), mgp = c(2.6, 0.65, 0), family = "sans")
        plot(NA_real_, type = "n", xlim = range(years) + c(-0.45, 0.45), ylim = c(0, max(y_ticks)),
             xlab = "Inspection opening year", ylab = "Citation items", col.lab = "#405571",
             xaxs = "i", yaxs = "i", axes = FALSE, bty = "n")
        max_labels <- max(2L, min(9L, floor(par("pin")[[1L]] * 1.7)))
        x_ticks <- years[round(seq(1, length(years), length.out = min(max_labels, length(years))))]
        abline(h = y_ticks, col = "#e4ebf5")
        axis(1, x_ticks, col = "#cad5e5", col.axis = "#405571", cex.axis = 0.9, tick = FALSE)
        axis(2, y_ticks, format(y_ticks, big.mark = ",", trim = TRUE, scientific = FALSE),
             las = 1, col.axis = "#405571", cex.axis = 0.9, tick = FALSE)
        matlines(years, counts, type = "o", lwd = 2.5, pch = 16,
                 col = industry_colors[seq_along(selection$codes)], lty = industry_line_types[seq_along(selection$codes)])
    }, alt = "Line chart of recorded OSHA citation items by inspection opening year. The yearly counts table lists the exact values.")

    output$directory_status <- renderUI({
        tags$div(class = "directory-status",
                 tags$strong(if (nrow(company_directory)) "Company directory connected" else "Company directory not connected"),
                 if (nrow(company_directory)) paste(format(nrow(company_directory), big.mark = ","), "companies available to search") else "Add a local company directory to enable lookup.",
                 tags$br())
    })
    output$company_notice <- renderUI({
        if (selection_state() == "unknown") {
            tags$div(class = "lookup-notice", role = "status", bi("search"),
                     " This company is not available in our research sample. Try another name or ticker.")
        }
    })
    output$company_profile <- renderUI({
        company <- selected_company()
        if (is.null(company)) {
            return(tags$div(class = "company-profile-header",
                            tags$div(class = "company-identity",
                                     tags$div(class = "company-avatar", "aria-hidden" = "true", bi("building", "1.4em")),
                                     tags$h2(id = "company-heading", "Select a company"))))
        }
        words <- strsplit(gsub("[^[:alnum:] ]", " ", company$name[[1]]), " +")[[1]]
        words <- words[nzchar(words)]
        initials <- toupper(paste(substr(head(words, 2), 1, 1), collapse = ""))
        link <- yahoo_link(company)
        tags$div(class = "company-profile-header",
                 tags$div(class = "company-identity", tags$div(class = "company-avatar", "aria-hidden" = "true", initials),
                          tags$div(tags$h2(id = "company-heading", company$name[[1]]),
                                   tags$p(class = "company-subline", tags$span(class = "ticker", first_text(company$ticker, "Ticker unavailable")),
                                          " · ", industry_name(company$naics)),
                                   tags$div(class = "company-coverage", "Financial-year coverage: ", year_span(company)))),
                 tags$a(class = "external-link", href = link$url, target = "_blank", rel = "noopener noreferrer",
                        title = if (link$quote) "Open the company's Yahoo Finance quote page in a new tab" else "Look up the company; historical or uncertain ticker mappings need confirmation",
                        link$label, bi("box-arrow-up-right", "0.95em")))
    })
    output$snapshot_context <- renderText({
        year <- selected_year()
        sample <- "High-confidence only"
        if (is.null(year)) "Choose a company and historical year" else paste("Financial-year label", year, "·", sample)
    })
    output$overview_metrics <- renderUI({
        data <- statistics()
        tags$div(class = "metric-grid",
                 metric_tile("Recorded citations", data$citations, "Matched citation items in the selected year"),
                 metric_tile("CEO-to-worker pay ratio", data$pay_ratio, "Reported annual pay ratio", kind = "ratio"),
                 metric_tile("Return on assets", data$roa, "Reported profitability", kind = "percent"),
                 metric_tile("Employees", data$employees, "Source headcount converted from thousands"))
    })
    output$company_citation_plot <- render_dashboard_plot("company_citation_plot", session, function() {
        draw_company_history(company_history(), "citations")
    }, alt = "Historical recorded citation items for the selected company and matching sample.")
    output$company_penalty_plot <- render_dashboard_plot("company_penalty_plot", session, function() {
        draw_company_history(company_history(), "penalties_usd", money = TRUE)
    }, alt = "Historical assessed OSHA penalties for the selected company and matching sample.")
    output$company_details <- renderUI({
        company <- selected_company()
        data <- statistics()
        pe_flag <- function(value) {
            if (!available_number(value)) "Unknown in source" else if (value == 1) "Yes" else "No"
        }
        detail_list(c("Latest available industry", "NAICS code", "Financial-year coverage", "Reported ESG score", "Reported board size", "Independent directors", "Reported PE history", "Reported current PE flag", "Selected-year assessed penalties"),
                    c(if (is.null(company)) "Select a company" else industry_name(company$naics),
                      if (is.null(company)) "Not selected" else first_text(company$naics, "Not available"),
                      if (is.null(company)) "Not selected" else year_span(company),
                      format_stat(data$esg_score), format_stat(data$board_size), format_stat(data$board_independence, "percent"),
                      pe_flag(data$pe_ever), pe_flag(data$pe_current), format_stat(data$penalties_usd, "money")))
    })
    output$market_snapshot <- renderUI({
        company <- selected_company()
        link <- if (!is.null(company)) yahoo_link(company)
        quote <- NULL
        note <- NULL
        if (is.null(link)) {
            note <- "Select a company to see its market quote."
        } else if (!link$quote) {
            note <- "A current ticker is unavailable in the company directory. Use the Yahoo Finance lookup above."
        } else {
            invalidateLater(120000L, session)
            quote <- get_market_snapshot(link$symbol)
            # note <- if (is.null(quote)) {
            #     "The quote is temporarily unavailable. See the Yahoo Finance link above."
            # } else "Quotes may be delayed."
        }
        price <- change <- "—"
        if (!is.null(quote)) {
            amount <- formatC(quote$price, format = "f", digits = 2, big.mark = ",")
            price <- if (identical(quote$currency, "USD")) paste0("$", amount) else trimws(paste(amount, quote$currency))
            daily_change <- quote$daily_change_percent
            if (available_number(daily_change)) {
                direction <- if (daily_change > 0) "price-increase" else if (daily_change < 0) "price-decrease"
                change <- tags$span(class = direction,
                                    if (daily_change == 0) "0.00%" else sprintf("%+.2f%%", daily_change))
            }
        }
        tags$div(detail_list(c("Latest stock price", "Daily price change", if (!is.null(quote)) "Quote time"),
                            list(price, change, quote$updated_at)),
                 if (!is.null(note)) tags$p(class = "market-note", note))
    })
    output$prediction_metrics <- renderUI({
        if (!length(prediction_years)) return(tags$p(class = "plain-note", "Historical predictions are unavailable."))
        if (is.null(selected_company())) {
            return(tags$p(class = "plain-note", "Choose a company to compare predictions with recorded outcomes."))
        }
        year <- req(outcome_year())
        data <- predictions()
        if (is.null(data)) return(tags$p(class = "plain-note", paste("This company is outside the", year, "test sample.")))

        industry <- prediction_results$industry$results
        sector <- naics_sector_code(as.character(data$naics2[[1L]]))
        industry <- industry[industry$sector == sector, , drop = FALSE]
        tagList(
            tags$div(class = "forecast-context",
                     tags$span(tags$strong("Feature year"), data$feature_year[[1L]]),
                     tags$span(tags$strong("Recorded citations in outcome year"), format_stat(data$recorded_citations))),
            tags$div(class = "forecast-grid",
                     metric_tile("Estimated chance of at least one citation", data$citation_probability,
                                 "Uncalibrated random forest score", kind = "percent", accent = TRUE),
                     metric_tile("Expected recorded citations", data$expected_citations,
                                 "Random forest count estimate", kind = "expected", accent = TRUE)),
            if (nrow(industry)) {
                tags$p(class = "plain-note", tags$strong("Industry study "), sprintf(
                    "%s · %s · R² %.3f · MAE %.2f citations (%s test outcomes).",
                    industry$industry, industry$model, industry$r2, industry$mae,
                    prediction_year_span(prediction_results$industry$outcome_years)))
            }
        )
    })
    output$data_connections <- renderUI({
        detail_list(c("Company identity & year coverage", "Industry citation counts", "Company citation histories",
                      "Company financial characteristics", "Statistical findings", "High-confidence company sample", "Company predictions", "Market quotes"),
                    c(if (nrow(company_directory)) "Connected" else "Not connected",
                      if (!is.null(industry_history)) "Connected" else "Not connected",
                      if (!is.null(company_panel)) "Connected" else "Not connected",
                      if (!is.null(company_panel)) "Connected" else "Not connected",
                      if (length(notebook_results)) sprintf("%d high-confidence notebooks connected", length(notebook_results)) else "Not connected",
                      if (!is.null(company_panel_high)) "Connected" else "Not connected",
                      if (length(prediction_years)) paste(format_stat(nrow(prediction_results$predictions)), "held-out company-years") else "Not connected",
                      "Yahoo Finance quotes for eligible tickers"))
    })
}

app <- shinyApp(ui, server)
