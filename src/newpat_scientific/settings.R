# Scientific configuration shared with the Python client and engine.
# The registry is the single source of defaults, constraints and documentation.
.newpat_settings_source <- tryCatch(sys.frame(1)$ofile, error=function(e) NULL)
.newpat_settings_helper <- Sys.getenv("NEWPAT_SETTINGS_HELPER", unset="")
if (!nzchar(.newpat_settings_helper)) {
  .newpat_parallel_helper <- Sys.getenv("NEWPAT_PARALLEL_HELPER", unset="")
  .newpat_settings_helper <- if (nzchar(.newpat_parallel_helper))
    file.path(dirname(.newpat_parallel_helper), "settings.R") else
      if (!is.null(.newpat_settings_source)) .newpat_settings_source else
        "/opt/newpat/lib/newpat_scientific/settings.R"
}
.newpat_settings_registry <- Sys.getenv("NEWPAT_SETTINGS_REGISTRY",
  unset=file.path(dirname(.newpat_settings_helper), "settings_data.json"))

newpat_settings <- function(workflow) {
  registry <- jsonlite::fromJSON(.newpat_settings_registry, simplifyVector=FALSE)
  if (!identical(registry$schema_version, 1L) || is.null(registry$workflows[[workflow]]))
    stop("Unknown scientific settings workflow: ", workflow)
  definitions <- registry$workflows[[workflow]]$parameters
  values <- lapply(definitions, function(x) x$default)
  path <- Sys.getenv("NEWPAT_SCIENTIFIC_SETTINGS", unset="")
  if (nzchar(path)) {
    supplied <- jsonlite::fromJSON(path, simplifyVector=FALSE)
    if (!identical(supplied$schema_version, 1L) || !identical(supplied$workflow, workflow) ||
        !is.list(supplied$parameters)) stop("Scientific settings identity mismatch")
    unknown <- setdiff(names(supplied$parameters), names(definitions))
    if (length(unknown)) stop("Unknown scientific parameter: ", paste(unknown, collapse=", "))
    values[names(supplied$parameters)] <- supplied$parameters
  }
  newpat_validate_settings(workflow, values)
}

newpat_validate_settings <- function(workflow, values) {
  registry <- jsonlite::fromJSON(.newpat_settings_registry, simplifyVector=FALSE)
  if (!identical(registry$schema_version, 1L) || is.null(registry$workflows[[workflow]]))
    stop("Unknown scientific settings workflow: ", workflow)
  definitions <- registry$workflows[[workflow]]$parameters
  if (!is.list(values) || !setequal(names(values), names(definitions)))
    stop("Effective scientific parameters must include exactly the declared fields")
  for (name in names(definitions)) {
    spec <- definitions[[name]]
    value <- values[[name]]
    if (is.null(value) && isTRUE(spec$nullable)) next
    if (length(value) != 1L || is.na(value)) stop("Invalid scientific parameter: ", name)
    valid <- switch(spec$type, boolean=is.logical(value), string=is.character(value),
      integer=is.integer(value) && is.finite(value),
      number=is.numeric(value) && is.finite(value), FALSE)
    if (!valid) stop("Invalid scientific parameter type: ", name)
    if (!is.null(spec$minimum) && (value < spec$minimum ||
        (isTRUE(spec$exclusive_minimum) && value == spec$minimum)))
      stop("Scientific parameter below minimum: ", name)
    if (!is.null(spec$maximum) && value > spec$maximum)
      stop("Scientific parameter above maximum: ", name)
    if (!is.null(spec$choices) && !value %in% unlist(spec$choices))
      stop("Unknown scientific parameter choice: ", name)
  }
  if (!is.null(values$heterozygous_min)) {
    if (!(values$homozygous_alt_max < values$heterozygous_min &&
          values$heterozygous_min <= values$heterozygous_max &&
          values$heterozygous_max < values$homozygous_ref_min))
      stop("Overlapping genotype intervals")
  } else if (!is.null(values$homozygous_alt_max) &&
             values$homozygous_alt_max >= values$homozygous_ref_min) {
    stop("Overlapping homozygous intervals")
  }
  if (!is.null(values$log_cpi_lower) && values$log_cpi_lower >= values$log_cpi_upper)
    stop("Invalid logCPI plot guide order")
  if (isTRUE(values$redo_baq) && !isTRUE(values$baq)) stop("redo_baq requires baq=true")
  if (workflow == "fetal-sex") {
    if (is.null(values$min_fetal_reads) && is.null(values$min_fetal_percent)) values$min_fetal_reads <- 2L
    if (values$b_female_max >= values$b_male_min || values$c_female_max >= values$c_male_min)
      stop("Female maximum must be below male minimum for each of ratios B and C")
  }
  if (workflow == "cpin" && !any(unlist(values[paste0("include_", c("hom_hom", "hom_het", "het_hom", "het_het"))])))
    stop("At least one mother-child genotype combination must be enabled")
  values
}

# Native R invocations may explicitly override values from the engine settings
# file. Write the final values after applying those arguments, before analysis.
newpat_write_settings <- function(workflow, values, out_dir) {
  values <- newpat_validate_settings(workflow, values)
  registry <- jsonlite::fromJSON(.newpat_settings_registry, simplifyVector=FALSE)
  document <- list(schema_version=1L, workflow=workflow, parameters=values,
                   constants=registry$workflows[[workflow]]$constants)
  dir.create(out_dir, recursive=TRUE, showWarnings=FALSE)
  if (!dir.exists(out_dir)) stop("Cannot create scientific settings output directory")
  target <- file.path(out_dir, "scientific-settings.json")
  link <- Sys.readlink(target)
  linked <- !is.na(link) && nzchar(link)
  if (file.exists(target) || linked) {
    if (linked) stop("Scientific settings output cannot be a symbolic link")
    existing <- jsonlite::fromJSON(target, simplifyVector=FALSE)
    if (!isTRUE(all.equal(existing, document, tolerance=0)))
      stop("Different scientific settings already exist in output directory")
    return(invisible(target))
  }
  temporary <- tempfile(".scientific-settings-", tmpdir=out_dir)
  on.exit(unlink(temporary), add=TRUE)
  # The engine checks these settings exactly. Round-trip binary64 values
  # even when neighboring thresholds differ only in the last digit.
  jsonlite::write_json(document, temporary, auto_unbox=TRUE, pretty=TRUE,
                      digits=17, null="null", na="null")
  if (!file.link(temporary, target)) stop("Cannot claim scientific settings output file")
  invisible(target)
}

# Read NEWPAT marker tables while retaining base R's numeric NA handling.
# Callers pin the chromosome column to character. With that class read.table
# represents the token "NA" as NA_character_, and an empty field as "".
# Python validates # as literal data, including at the start of an ID field.
newpat_read_marker_table <- function(..., chromosome_column="chr", comment.char="") {
  x <- read.table(..., comment.char=comment.char, tryLogical=FALSE)
  if (chromosome_column %in% names(x)) {
    chromosome <- x[[chromosome_column]]
    chromosome[is.na(chromosome)] <- "NA"
    chromosome[!nzchar(trimws(chromosome))] <- NA_character_
    x[[chromosome_column]] <- chromosome
  }
  x
}

# Retain the source token when a positive decimal rounds to zero. NaN marks
# that allele in memory; ordinary missing coordinates enter via the joins as NA.
newpat_cpi_frequencies <- function(population, site_columns, out_dir) {
  limits <- list()
  for (column in c("Ref_f.pop", "Alt_f.pop")) {
    original <- population[[column]]
    raw <- trimws(gsub(",", ".", original, fixed=TRUE))
    values <- suppressWarnings(as.numeric(raw))
    zero <- which(values == 0 & !startsWith(raw, "-"))
    tiny <- zero[grepl("[1-9]", sub("[eE].*", "", raw[zero]))]
    invalid <- !is.finite(values) | values <= 0 | values > 1
    invalid[tiny] <- FALSE
    if (any(invalid)) stop("Population frequencies must be finite and in (0, 1]")
    if (length(tiny)) {
      limits[[column]] <- cbind(population[tiny, site_columns, drop=FALSE], Column=column,
                                Value=original[tiny], Reason="frequency_below_numeric_range")
      values[tiny] <- NaN
    }
    population[[column]] <- values
  }
  if (length(limits)) {
    audit <- do.call(rbind, limits)
    write.table(audit, file.path(out_dir, "CPI_frequency_numeric_limits.tsv"), sep="\t",
                row.names=FALSE, quote=FALSE)
    message(nrow(audit), " population frequency value(s) below the numeric range; see CPI_frequency_numeric_limits.tsv")
  }
  population
}

# Normalize native calling lists to the chromosome spelling in their data.
# Keep versioned accessions and non-primary contig names distinct.
newpat_panel_sites <- function(panel, positions, alleles, contigs=character()) {
  alias <- function(names) {
    code <- toupper(sub("^chr", "", names, ignore.case=TRUE))
    ordinary <- code %in% c(as.character(1:22), "X", "Y")
    names[ordinary] <- code[ordinary]
    names
  }
  input_key <- alias(panel$chr)
  contigs <- unique(contigs)
  keys <- alias(contigs)
  ambiguous <- intersect(input_key, keys[duplicated(keys)])
  if (length(ambiguous)) stop("Ambiguous contig names for chromosome ", ambiguous[[1L]])
  fallback <- match(input_key, input_key)
  target <- match(input_key, keys)
  panel$chr <- ifelse(is.na(target), panel$chr[fallback], contigs[target])
  sites <- do.call(paste, c(unname(as.list(panel[c("chr", positions)])), sep=":"))
  same <- match(sites, sites)
  for (name in alleles) {
    conflicts <- which(panel[[name]] != panel[[name]][same])
    if (length(conflicts)) stop("Conflicting alleles at ", sites[conflicts[[1L]]])
  }
  repeated <- duplicated(sites)
  if (any(repeated)) message("Collapsed identical panel markers: ", paste(unique(sites[repeated]), collapse=", "))
  panel[!repeated, , drop=FALSE]
}

# Exact primary chromosome aliases in the UCSC hg19/hg38 chromAlias tables.
# A versioned accession from another build or an alternate scaffold is not a primary.
.newpat_primary_aliases <- local({
  chromosomes <- c(as.character(1:22), "X", "Y")
  hg19_refseq_versions <- c(10,11,11,11,9,11,13,10,11,10,9,11,10,8,9,9,10,9,9,10,8,10,10,9)
  refseq <- sprintf("NC_%06d.", seq_along(chromosomes))
  genbank <- sprintf("CM%06d.", 662L + seq_along(chromosomes))
  names <- c(chromosomes, paste0("CHR", chromosomes), paste0(refseq, hg19_refseq_versions),
             paste0(refseq, hg19_refseq_versions + 1L), paste0(genbank, 1L), paste0(genbank, 2L))
  setNames(rep(chromosomes, 6L), names)
})

newpat_primary_chromosome <- function(chromosome) {
  unname(.newpat_primary_aliases[toupper(chromosome)])
}

newpat_cpi_is_autosome <- function(chromosome) {
  newpat_primary_chromosome(chromosome) %in% as.character(1:22)
}

# CPI joins use numeric coordinates. Only composite lookup keys need text.
# R can otherwise render the same position as "100000" or "1e+05" depending
# on whether read.table inferred integer or double for the entire column.
newpat_cpi_site_key <- function(x, site_columns) {
  parts <- unname(as.list(x[site_columns]))
  for (i in seq_along(parts)[-1L]) {
    if (is.double(parts[[i]])) parts[[i]] <- sprintf("%.0f", parts[[i]])
  }
  do.call(paste, c(parts, sep="\t"))
}

newpat_cpi_sites <- function(x, site_columns, required, label) {
  missing <- setdiff(c(site_columns, required), names(x))
  if (length(missing)) stop(label, ": missing columns ", paste(missing, collapse=", "))
  x$chr <- as.character(x$chr)
  if (anyNA(x$chr) || any(!nzchar(trimws(x$chr)))) stop(label, ": empty chromosome")
  for (column in setdiff(site_columns, "chr")) {
    position <- suppressWarnings(as.numeric(x[[column]]))
    # Above this range two distinct integer positions can round to one double.
    if (any(!is.finite(position) | position < 1 | position != floor(position) | position >= 2^53))
      stop(label, ": coordinates must be positive integers below 2^53")
    x[[column]] <- if (all(position <= .Machine$integer.max)) as.integer(position) else position
  }
  if (anyDuplicated(newpat_cpi_site_key(x, site_columns))) stop(label, ": duplicate coordinates")
  x
}

# The input validator checks the complete event list against the marker.
# A discarded incomplete group leaves the marker usable. Missing genotypes
# and zero coverage are distinct from an explicit exclusion decision.
newpat_identity_excluded <- function(x) {
  if (!"read_identity" %in% names(x)) return(rep(FALSE, nrow(x)))
  grepl(":exclude_marker([|]|$)", x[["read_identity"]])
}
