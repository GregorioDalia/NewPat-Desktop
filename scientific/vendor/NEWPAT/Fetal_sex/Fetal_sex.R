#!/usr/bin/env Rscript

suppressPackageStartupMessages({
  library(optparse)
  library(dplyr)
})

# ============================================================
# NEWPAT - Fetal sex determination
# ============================================================

option_list <- list(

  # Required inputs

  make_option("--autosomes", type = "character",
              help = "Autosomal calling table from maternal cfDNA"),

  make_option("--X", type = "character",
              help = "X chromosome calling table from maternal cfDNA"),

  make_option("--Y", type = "character",
              help = "Y chromosome calling table from maternal cfDNA"),

  make_option("--out", type = "character",
              help = "Output directory"),

  # Marker and fetal read selection

  make_option("--max_other_fraction",
              type = "double",
              default = 0.10,
              help = "Maximum Other / total_count fraction [default: %default]"),

  make_option("--maternal_hom_threshold",
              type = "double",
              default = 0.90,
              help = "Maternal homozygosity threshold [default: %default]"),

  make_option("--include_zero_coverage_Y",
              type = "character",
              default = "TRUE",
              help = "Include zero REF+ALT Y markers: TRUE or FALSE [default: %default]"),


  make_option("--min_fetal_reads", type = "integer",
              default = NULL,
              help = "Minimum non-maternal reads"),

  make_option("--min_fetal_percent", type = "double",
              default = NULL,
              help = "Minimum percentage of non-maternal reads"),

  # Fetal sex classification thresholds

  make_option("--A_threshold", type = "double",
              default = 0.5),

  make_option("--B_female_max", type = "double",
              default = 0.1),

  make_option("--B_male_min", type = "double",
              default = 1),

  make_option("--C_female_max", type = "double",
              default = 0.1),

  make_option("--C_male_min", type = "double",
              default = 2)
)

opt <- parse_args(
  OptionParser(option_list = option_list)
)

# ============================================================
# 1. INPUT VALIDATION
# ============================================================

required <- c("autosomes", "X", "Y", "out")

for (arg in required) {
  if (is.null(opt[[arg]]) || !nzchar(opt[[arg]])) {
    stop("Missing required argument: --", arg)
  }
}

if (is.null(opt$min_fetal_reads) &&
    is.null(opt$min_fetal_percent)) {

  opt$min_fetal_reads <- 2L
}

if (!is.null(opt$min_fetal_reads)) {
  if (is.na(opt$min_fetal_reads) ||
      opt$min_fetal_reads < 1) {
    stop("--min_fetal_reads must be >= 1")
  }
}

if (!is.null(opt$min_fetal_percent)) {
  if (!is.finite(opt$min_fetal_percent) ||
      opt$min_fetal_percent <= 0 ||
      opt$min_fetal_percent > 100) {
    stop("--min_fetal_percent must be > 0 and <= 100")
  }
}

if (!is.finite(opt$max_other_fraction) ||
    opt$max_other_fraction < 0 ||
    opt$max_other_fraction > 1) {
  stop("--max_other_fraction must be between 0 and 1")
}

if (!is.finite(opt$maternal_hom_threshold) ||
    opt$maternal_hom_threshold <= 0.5 ||
    opt$maternal_hom_threshold > 1) {
  stop("--maternal_hom_threshold must be > 0.5 and <= 1")
}

opt$include_zero_coverage_Y <-
  toupper(opt$include_zero_coverage_Y)

if (!opt$include_zero_coverage_Y %in% c("TRUE", "FALSE")) {
  stop("--include_zero_coverage_Y must be TRUE or FALSE")
}

opt$include_zero_coverage_Y <-
  opt$include_zero_coverage_Y == "TRUE"

thresholds <- c(
  opt$A_threshold,
  opt$B_female_max,
  opt$B_male_min,
  opt$C_female_max,
  opt$C_male_min
)

if (any(!is.finite(thresholds)) ||
    any(thresholds < 0) ||
    opt$A_threshold <= 0 ||
    opt$B_female_max >= opt$B_male_min ||
    opt$C_female_max >= opt$C_male_min) {
  stop("Invalid fetal sex classification thresholds")
}

if (file.exists(opt$out)) {
  stop("Output path already exists: ", opt$out)
}

# ============================================================
# 2. FUNCTIONS FOR READING INPUT FILES
# ============================================================

# Locate the shared chromosome dictionary in the runtime image or a source checkout.
settings_helper <- Sys.getenv("NEWPAT_SETTINGS_HELPER", unset = "/opt/newpat/lib/newpat_scientific/settings.R")
if (!file.exists(settings_helper) && !nzchar(Sys.getenv("NEWPAT_SETTINGS_HELPER"))) {
  script <- sub("^--file=", "", grep("^--file=", commandArgs(), value = TRUE)[1])
  root <- file.path(dirname(normalizePath(script)), "../../../..")
  settings_helper <- file.path(root, if (dir.exists(file.path(root, "lib"))) "lib" else "src",
                               "newpat_scientific/settings.R")
}
source(settings_helper)

read_table <- function(path, required_columns) {

  if (!file.exists(path)) {
    stop("File not found: ", path)
  }

  x <- read.delim(
    path,
    header = TRUE,
    colClasses = "character",
    stringsAsFactors = FALSE,
    check.names = FALSE
  )

  missing_columns <- setdiff(
    required_columns,
    names(x)
  )

  if (length(missing_columns) > 0) {
    stop(
      "Missing columns in ", path, ": ",
      paste(missing_columns, collapse = ", ")
    )
  }

  return(x)
}

read_calling <- function(path, region) {

  count_columns <- c("N_REF", "N_ALT", "N_Other", "total_count")
  x <- read_table(path, c("chr", "REF", "ALT", count_columns))
  snp <- "pos" %in% names(x)
  dnp <- all(c("pos1", "pos2") %in% names(x))
  if (snp == dnp) stop("Expected either SNP or DNP coordinates in: ", path)
  marker_type <- if (snp) "SNP" else "DNP"
  positions <- if (snp) "pos" else c("pos1", "pos2")
  key <- c("chr", positions, "REF", "ALT")

  if (nrow(x) == 0) {
    stop("Empty calling file: ", path)
  }

  missing_key <- which(!complete.cases(x[, key, drop = FALSE]))
  if (length(missing_key)) {
    stop("Missing marker identifiers in ", path, " at data row ", missing_key[1], " (excluding the header).")
  }

  chr <- newpat_primary_chromosome(x$chr)
  if (anyNA(chr)) stop("Non-primary chromosome in: ", path)

  if (region == "autosomes" &&
      any(!chr %in% as.character(1:22))) {
    stop("Non-autosomal markers in: ", path)
  }

  if (region == "X" && any(chr != "X")) {
    stop("Non-X markers in: ", path)
  }

  if (region == "Y" && any(chr != "Y")) {
    stop("Non-Y markers in: ", path)
  }

  coordinates <- lapply(x[positions], function(position) {
    value <- suppressWarnings(as.numeric(position))
    if (any(!is.finite(value) | value < 1 | value != floor(value))) {
      stop("Invalid marker position in: ", path)
    }
    value
  })
  if (marker_type == "DNP" && any(coordinates$pos2 <= coordinates$pos1)) {
    stop("Expected pos2 greater than pos1 in: ", path)
  }
  loci <- do.call(paste, c(list(chr), coordinates, sep = ":"))
  duplicate <- anyDuplicated(loci)
  if (duplicate) {
    stop("Duplicate marker in ", path, " at data rows ", match(loci[duplicate], loci),
         " and ", duplicate, " (excluding the header).")
  }
  ref <- toupper(x$REF)
  alt <- toupper(x$ALT)
  pattern <- if (snp) "^[ACGT]$" else "^[ACGT]{2}$"
  invalid <- which(!grepl(pattern, ref) | !grepl(pattern, alt) | ref == alt)
  if (length(invalid)) {
    expected <- if (snp) "single SNP bases" else "two-base DNP alleles"
    stop("REF and ALT must be distinct ", expected, " (A/C/G/T) in ", path,
         " at data row ", invalid[1], " (excluding the header).")
  }

  # Preserve true zero-depth sites for the configured Y policy. Only explicit
  # marker exclusions leave the evidence set, before every count and mean.
  excluded <- newpat_identity_excluded(x)
  if (any(excluded)) x <- x[!excluded, , drop = FALSE]
  x$read_identity <- NULL
  attr(x, "marker_type") <- marker_type
  attr(x, "identity_excluded") <- any(excluded)

  for (column in count_columns) {

    values <- if (nrow(x)) type.convert(x[[column]], as.is = TRUE) else numeric()

    if (!is.numeric(values) ||
        any(!is.finite(values)) ||
        any(values < 0) ||
        any(values != floor(values))) {

      stop("Invalid read counts in: ", path)
    }
    x[[column]] <- values
  }

  if (any(x$total_count <
          x$N_REF + x$N_ALT + x$N_Other)) {
    stop("Inconsistent total_count in: ", path)
  }

  return(x)
}

write_output <- function(x, filename) {

  write.table(
    x,
    file.path(opt$out, filename),
    sep = "\t",
    row.names = FALSE,
    quote = FALSE,
    na = "NA"
  )
}

# ============================================================
# 3. READ MATERNAL cfDNA CALLING OUTPUTS
# ============================================================

autosomes <- read_calling(
  opt$autosomes, "autosomes"
)

X <- read_calling(
  opt$X, "X"
)

Y <- read_calling(
  opt$Y, "Y"
)

# X marker specificity must be validated upstream.

# ============================================================
# 4. MATERNAL INFORMATIVE SITE SELECTION
# ============================================================

compute_madre_info <- function(x) {

  info <- x %>%
    mutate(
      ratio_Ref_mother =
        N_REF / (N_REF + N_ALT),

      ratio_Other =
        N_Other / total_count
    ) %>%
    filter(
      N_REF + N_ALT > 0,
      total_count > 0,
      ratio_Other <= opt$max_other_fraction,
      ratio_Ref_mother >= opt$maternal_hom_threshold |
      ratio_Ref_mother <= round(1 - opt$maternal_hom_threshold, 15)
    ) %>%
    mutate(

      fetal_reads = ifelse(
        ratio_Ref_mother >= opt$maternal_hom_threshold,
        N_ALT,
        N_REF
      ),

      fetal_percent =
        100 * fetal_reads /
        (N_REF + N_ALT)
    )

  if (!is.null(opt$min_fetal_reads)) {

    info <- info %>%
      filter(
        fetal_reads >= opt$min_fetal_reads
      )
  }

  if (!is.null(opt$min_fetal_percent)) {

    info <- info %>%
      filter(
        fetal_percent >= opt$min_fetal_percent
      )
  }

  return(info)
}

info_A <- compute_madre_info(autosomes)

info_X <- compute_madre_info(X)

# ============================================================
# 5. Y CHROMOSOME READS
# ============================================================

info_Y <- Y %>%
  mutate(
    Y_reads = N_REF + N_ALT,
    Covered = Y_reads > 0,
    Included = opt$include_zero_coverage_Y | Covered
  )

# ============================================================
# 6. CALCULATE MFF
# ============================================================

MFF_A <- if (nrow(info_A) > 0) {

  mean(info_A$fetal_reads)

} else {

  NA_real_
}

MFF_X <- if (nrow(info_X) > 0) {

  mean(info_X$fetal_reads)

} else {

  NA_real_
}

# No usable site after an identity exclusion cannot be evidence of zero Y.
# Keep the historical all-uncovered policy when there is no such exclusion.
Y_unavailable <- isTRUE(attr(Y, "identity_excluded")) && !any(info_Y$Included)
MFF_Y <- if (any(info_Y$Included)) {
  mean(info_Y$Y_reads[info_Y$Included])
} else if (Y_unavailable) {
  NA_real_
} else {
  0
}

# ============================================================
# 7. CALCULATE A, B AND C RATIOS
# ============================================================

safe_ratio <- function(numerator, denominator) {

  if (is.na(numerator) ||
      is.na(denominator)) {

    return(NA_real_)
  }

  if (denominator == 0) {

    if (numerator > 0) {
      return(Inf)
    }

    return(NA_real_)
  }

  return(numerator / denominator)
}

A <- safe_ratio(MFF_X, MFF_A)

B <- safe_ratio(MFF_Y, MFF_A)

C <- safe_ratio(MFF_Y, MFF_X)

# ============================================================
# 8. FETAL SEX CLASSIFICATION
# ============================================================

classify_sex <- function(A, B, C) {

  if (any(is.na(c(A, B, C)))) {

    return("Undetermined")
  }

  if (A >= opt$A_threshold &&
      B <= opt$B_female_max &&
      C <= opt$C_female_max) {

    return("F")
  }

  if (A < opt$A_threshold &&
      B >= opt$B_male_min &&
      C >= opt$C_male_min) {

    return("M")
  }

  return("Undetermined")
}

region_markers <- vapply(list(autosomes = autosomes, x = X, y = Y),
                         attr, character(1), which = "marker_type")
qualified <- identical(unname(region_markers), c("DNP", "DNP", "SNP"))
fetal_sex <- if (qualified) classify_sex(A, B, C) else "Not classified"

# ============================================================
# 9. SUMMARY
# ============================================================

summary_result <- data.frame(

  Sample = sub(
    "^full_output_", "",
    tools::file_path_sans_ext(
      basename(opt$autosomes)
    )
  ),

  N_A_original = nrow(autosomes),

  N_A_sites = nrow(info_A),

  N_X_original = nrow(X),

  N_X_sites = nrow(info_X),

  N_Y_sites = nrow(info_Y),

  N_Y_covered_sites = sum(info_Y$Covered),

  N_Y_sites_used = sum(info_Y$Included),

  Fetal_reads_A = if (nrow(autosomes)) sum(info_A$fetal_reads) else NA_real_,

  Fetal_reads_X = if (nrow(X)) sum(info_X$fetal_reads) else NA_real_,

  Reads_Y = if (Y_unavailable) NA_real_ else sum(info_Y$Y_reads),

  MFF_A = MFF_A,

  MFF_X = MFF_X,

  MFF_Y = MFF_Y,

  Ratio_A = A,

  Ratio_B = B,

  Ratio_C = C,

  Fetal_sex = fetal_sex,

  Max_other_fraction = opt$max_other_fraction,

  Maternal_hom_threshold = opt$maternal_hom_threshold,

  Include_zero_coverage_Y = opt$include_zero_coverage_Y,

  Min_fetal_reads = if (
    is.null(opt$min_fetal_reads)
  ) NA_integer_ else opt$min_fetal_reads,

  Min_fetal_percent = if (
    is.null(opt$min_fetal_percent)
  ) NA_real_ else opt$min_fetal_percent,

  A_threshold = opt$A_threshold,

  B_female_max = opt$B_female_max,

  B_male_min = opt$B_male_min,

  C_female_max = opt$C_female_max,

  C_male_min = opt$C_male_min
)

# ============================================================
# Unqualified combinations still report observed counts, means and ratios.
# Record which combination was measured and leave unapplied decision thresholds empty.
if (!qualified) {
  summary_result[c("A_threshold", "B_female_max", "B_male_min", "C_female_max", "C_male_min")] <- NA_real_
  for (region in names(region_markers)) {
    summary_result[[paste0("Marker_", region)]] <- region_markers[[region]]
  }
  summary_result$Classification_status <- "unqualified_marker_combination"
}

# 10. SAVE OUTPUT FILES
# ============================================================

dir.create(
  opt$out,
  recursive = TRUE,
  showWarnings = FALSE
)

if (!dir.exists(opt$out)) {
  stop("Cannot create output directory")
}

write_output(
  summary_result,
  "Fetal_sex_summary.txt"
)

write_output(
  info_A,
  "Autosomal_informative_sites.txt"
)

write_output(
  info_X,
  "X_informative_sites.txt"
)

write_output(
  info_Y,
  "Y_sites.txt"
)

# ============================================================
# 11. TERMINAL OUTPUT
# ============================================================

cat("\n====================================\n")
cat("NEWPAT - FETAL SEX DETERMINATION\n")
cat("====================================\n\n")

cat("Sample:", summary_result$Sample, "\n")

cat("Autosomal informative sites:",
    nrow(info_A), "\n")

cat("X informative sites:",
    nrow(info_X), "\n")

cat("Y covered sites:",
    sum(info_Y$Covered), "/", nrow(info_Y), "\n\n")

cat("Y sites used:", sum(info_Y$Included), "\n\n")

cat("MFF_A:", MFF_A, "\n")
cat("MFF_X:", MFF_X, "\n")
cat("MFF_Y:", MFF_Y, "\n\n")

cat("Ratio A (X/autosomes):", A, "\n")
cat("Ratio B (Y/autosomes):", B, "\n")
cat("Ratio C (Y/X):", C, "\n\n")

cat("Fetal sex:", fetal_sex, "\n")

cat("\nResults saved in:", opt$out, "\n")

