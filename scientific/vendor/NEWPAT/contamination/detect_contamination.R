# NewPat adapts the NEWPAT 9c2a8be model to shared settings and bounded sample workers.
suppressPackageStartupMessages({
  library(dplyr)
  library(tools)
})

source(Sys.getenv("NEWPAT_PARALLEL_HELPER", unset="/opt/newpat/lib/newpat_scientific/parallel.R"))
source(Sys.getenv("NEWPAT_SETTINGS_HELPER", unset="/opt/newpat/lib/newpat_scientific/settings.R"))
newpat_cfg <- newpat_settings("contamination")

args <- commandArgs(trailingOnly = TRUE)

if (length(args) < 3) {
  stop("\nusage:\n  Rscript detect_contamination.R <marker_panel.txt> <input_path> <output_dir> [--include_zero | --exclude_zero]\n\nDefault: include sites with N_unexpected = 0.\n\n")
}

panel_file <- args[1]
input_path <- args[2]
output_dir <- args[3]

# Keep the original behaviour unless zero-support sites are explicitly excluded.
options <- if (length(args) > 3L) args[seq.int(4L, length(args))] else character()
unknown <- setdiff(options, c("--include_zero", "--exclude_zero"))
if (length(unknown)) {
  stop("unknown option(s): ", paste(unknown, collapse=", "))
}
if (all(c("--include_zero", "--exclude_zero") %in% options)) {
  stop("choose either --include_zero or --exclude_zero, not both")
}
include_zero_sites <- if ("--exclude_zero" %in% options) FALSE else
  if ("--include_zero" %in% options) TRUE else newpat_cfg$include_zero
newpat_cfg$include_zero <- include_zero_sites
message("Sites with N_unexpected = 0: ",
        if (include_zero_sites) "included (original behaviour)" else "excluded")

dir.create(output_dir, showWarnings = FALSE, recursive = TRUE)

# Detect the panel format from its coordinate columns.
clean <- function(x) tolower(gsub("[^a-z0-9]+", "", tolower(x)))
marker_type <- function(x, label) {
  snp <- "pos" %in% names(x)
  dnp <- all(c("pos1", "pos2") %in% names(x))
  if (snp == dnp) {
    stop(label, ": use chr/pos for SNPs or chr/pos1/pos2 for DNPs")
  }
  if (snp) "SNP" else "DNP"
}

first_line <- readLines(panel_file, n=1, warn=FALSE)
if (!length(first_line)) stop("marker panel is empty")
raw_fields <- strsplit(first_line, "\t", fixed=TRUE)[[1]]
first_fields <- clean(raw_fields)
has_header <- "chr" %in% first_fields &&
  ("pos" %in% first_fields || all(c("pos1", "pos2") %in% first_fields))

dnplist <- newpat_read_marker_table(panel_file, header=has_header, sep="\t",
                      stringsAsFactors=FALSE, check.names=FALSE, chromosome_column=if (has_header) raw_fields[match("chr", first_fields)] else "V1",
                      quote="", comment.char="",
                      colClasses=if (has_header) {
                        text_fields <- raw_fields[first_fields %in% c("chr", "ref", "alt")]
                        setNames(rep("character", length(text_fields)), text_fields)
                      } else {
                        classes <- rep(NA_character_, length(first_fields))
                        classes[1L] <- "character"
                        if (length(classes) %in% 4:5) classes[(length(classes)-1L):length(classes)] <- "character"
                        classes
                      })
if (has_header) {
  cleaned <- clean(names(dnplist))
  for (column in c("chr", "pos", "pos1", "pos2", "REF", "ALT")) {
    index <- which(cleaned == clean(column))
    if (length(index) > 1L) stop("duplicate panel column: ", column)
    if (length(index) == 1L) names(dnplist)[index] <- column
  }
} else {
  names(dnplist) <- switch(as.character(ncol(dnplist)),
    "2"=c("chr", "pos"),
    "3"=c("chr", "pos1", "pos2"),
    "4"=c("chr", "pos", "REF", "ALT"),
    "5"=c("chr", "pos1", "pos2", "REF", "ALT"),
    stop("headerless panels require 2/4 SNP columns or 3/5 DNP columns"))
}
marker <- marker_type(dnplist, "marker panel")
site_columns <- if (marker == "SNP") c("chr", "pos") else c("chr", "pos1", "pos2")
position_columns <- setdiff(site_columns, "chr")
if (!all(site_columns %in% names(dnplist))) stop("missing panel coordinates")
dnplist <- dnplist %>%
  mutate(chr=as.character(chr), across(all_of(position_columns), as.numeric))
if (!nrow(dnplist) || anyNA(dnplist[site_columns])) {
  stop("marker panel is empty or contains missing/invalid coordinates")
}
message("Marker type: ", marker)

if (file.exists(input_path) && !dir.exists(input_path)) {

  chip_files <- input_path

} else if (dir.exists(input_path)) {

  chip_files <- list.files(
    path = input_path,
    pattern = "\\.txt$",
    full.names = TRUE,
    recursive = TRUE
  )

} else {

  stop("error: input_path does not exist: ", input_path)
}

if (length(chip_files) == 0) {
  stop("no input files found in: ", input_path)
}

# remove the marker panel file from the input files
panel_normalized <- normalizePath(panel_file, mustWork = TRUE)
chip_normalized <- normalizePath(chip_files, mustWork = TRUE)

chip_files <- chip_files[chip_normalized != panel_normalized]

contamination_summary <- data.frame(
  individuo = character(),
  informative_sites = integer(),
  mean_contamination = numeric(),
  sd_contamination = numeric(),
  stringsAsFactors = FALSE
)

process_df <- function(file_path) {

  header <- strsplit(readLines(file_path, n=1L, warn=FALSE), "\t", fixed=TRUE)[[1]]
  text_fields <- intersect(c("chr", "REF", "ALT"), header)
  df <- newpat_read_marker_table(
    file_path,
    header = TRUE,
    sep = "\t",
    quote = "",
    comment.char = "",
    fill = TRUE,
    stringsAsFactors = FALSE,
    check.names = FALSE,
    colClasses = setNames(rep("character", length(text_fields)), text_fields)
  )

  if (marker_type(df, basename(file_path)) != marker) {
    stop("input format differs from marker panel: ", basename(file_path))
  }
  required_cols <- c(site_columns, "N_REF", "N_ALT", "N_Other")

  missing_cols <- setdiff(required_cols, colnames(df))

  if (length(missing_cols) > 0) {
    stop(
      "error: missing columns in ",
      basename(file_path),
      ": ",
      paste(missing_cols, collapse = ", ")
    )
  }

  df <- df %>%
    mutate(
      chr = as.character(chr),
      across(all_of(position_columns), as.numeric),
      N_REF = as.numeric(N_REF),
      N_ALT = as.numeric(N_ALT),
      N_Other = as.numeric(N_Other)
    )

  counts <- as.matrix(df[c("N_REF", "N_ALT", "N_Other")])
  if (anyNA(counts) || any(!is.finite(counts) | counts < 0 | counts != floor(counts))) {
    stop("Calling-output counts must be finite nonnegative integers")
  }

  # Ambiguous evidence is unavailable even when zero-contamination sites are included.
  if ("read_identity" %in% names(df)) {
    df <- df[!newpat_identity_excluded(df), , drop = FALSE]
    df$read_identity <- NULL
  }

  # Derive the reference fraction from the same observed counts used in
  # all subsequent calculations, even for tables with a supplied ratio.
  df <- df %>%
    mutate(ratio_REF_ALT = ifelse(
      (N_REF + N_ALT) > 0, N_REF / (N_REF + N_ALT), NA_real_
    ))

  informative_rows <- function(df) {
  # remove positions without REF or ALT reads
  df <- df %>%
    filter(
      if_all(all_of(site_columns), ~ !is.na(.x)),
      !is.na(N_REF),
      !is.na(N_ALT),
      !is.na(N_Other),
      !is.na(ratio_REF_ALT),
      (N_REF + N_ALT) > 0
    )

  # keep only marker panel positions
  df <- semi_join(
    df,
    dnplist,
    by = site_columns
  )

  # Use the same Other/total denominator as the CPI scripts.
  df <- df %>%
    mutate(
      ratio_Other = N_Other / (N_REF + N_ALT + N_Other)
    ) %>%
    filter(
      !is.na(ratio_Other),
      ratio_Other <= newpat_cfg$other_fraction_max
    )

  # keep informative positions and compute contamination per site
  filtered_df <- df %>%
    filter(
      ratio_REF_ALT >= newpat_cfg$homozygous_ref_min |
        ratio_REF_ALT <= newpat_cfg$homozygous_alt_max
    ) %>%
    mutate(
      N_unexpected = ifelse(
        ratio_REF_ALT >= newpat_cfg$homozygous_ref_min,
        N_ALT,
        N_REF
      ),
      contamination = N_unexpected / (N_REF + N_ALT)
    )

  # This choice applies to the per-site output, site count, mean and SD.
  if (!include_zero_sites) {
    filtered_df <- filtered_df %>% filter(N_unexpected > 0)
  }

  filtered_df
  }
  row_tasks <- max(1L, ceiling(nrow(df) / 50000L))
  row_workers <- newpat_parallel_workers(row_tasks)
  if (row_workers > 1L) {
    boundaries <- floor(seq(0, nrow(df), length.out=row_workers + 1L))
    chunks <- newpat_parallel_lapply(seq_len(row_workers), function(index) {
      rows <- seq.int(boundaries[index] + 1L, boundaries[index + 1L])
      informative_rows(df[rows, , drop=FALSE])
    }, label="contamination-rows", workers=row_workers)
    filtered_df <- dplyr::bind_rows(chunks)
  } else {
    filtered_df <- informative_rows(df)
  }

  if (nrow(filtered_df) > 0) {
    mean_contam <- mean(filtered_df$contamination, na.rm = TRUE)
  } else {
    mean_contam <- NA_real_
  }

  if (nrow(filtered_df) > 1) {
    sd_contam <- sd(filtered_df$contamination, na.rm = TRUE)
  } else {
    sd_contam <- NA_real_
  }

  sample_name <- file_path_sans_ext(basename(file_path))

  summary_row <- data.frame(
    individuo=sample_name, informative_sites=nrow(filtered_df),
    mean_contamination=mean_contam, sd_contamination=sd_contam,
    stringsAsFactors=FALSE)

  write.table(
    filtered_df,
    file = file.path(
      output_dir,
      paste0("contamination_", sample_name, ".txt")
    ),
    sep = "\t",
    row.names = FALSE,
    quote = FALSE
  )
  summary_row
}

# Distinct output aliases are mandatory; a duplicate must not overwrite a result.
sample_names <- file_path_sans_ext(basename(chip_files))
if (anyDuplicated(tolower(sample_names))) stop("Duplicate sample output names")
if (!length(chip_files)) stop("No calling-output tables remain after excluding the panel")
newpat_write_settings("contamination", newpat_cfg, output_dir)
# The file size is a useful workload observation only for uncompressed text.
# Keep unfamiliar inputs on the existing single-table path; the loaded rows
# can still use the shared pool when the sample stage runs in the coordinator.
sample_memory_mib <- function(paths) {
  if (length(paths) < 2L) return(NULL)
  rss <- newpat_parallel_rss_mib()
  sizes <- file.size(paths)
  if (!is.finite(rss) || any(!is.finite(sizes) | sizes <= 0) ||
      !all(file_test("-f", paths))) return(NULL)
  plain_table <- function(path) {
    tryCatch({
      connection <- file(path, open = "rb", raw = TRUE)
      on.exit(close(connection))
      prefix <- as.integer(readBin(connection, "raw", n = 4096L))
      any(prefix == 9L) && all(prefix >= 32L | prefix %in% c(9L, 10L, 13L))
    }, error = function(e) FALSE)
  }
  if (!all(vapply(paths, plain_table, logical(1)))) return(NULL)
  # Allow heap growth for parsing short fields, coercion, joins and temporary
  # row copies. Charge every active sample for the largest table in the batch.
  2 * rss + 64 * max(sizes) / 1024^2
}
sample_memory <- sample_memory_mib(chip_files)
summary_rows <- newpat_parallel_lapply(chip_files, process_df, label="contamination-samples",
                                      memory_mib=sample_memory, workload_observed=!is.null(sample_memory))
contamination_summary <- do.call(rbind, summary_rows)

write.table(
  contamination_summary,
  file = file.path(output_dir, "contamination_summary.txt"),
  sep = "\t",
  row.names = FALSE,
  quote = FALSE
)

