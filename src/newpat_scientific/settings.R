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
    if (!isTRUE(all.equal(existing, document)))
      stop("Different scientific settings already exist in output directory")
    return(invisible(target))
  }
  temporary <- tempfile(".scientific-settings-", tmpdir=out_dir)
  on.exit(unlink(temporary), add=TRUE)
  jsonlite::write_json(document, temporary, auto_unbox=TRUE, pretty=TRUE,
                      digits=NA, null="null", na="null")
  if (!file.link(temporary, target)) stop("Cannot claim scientific settings output file")
  invisible(target)
}

# Read NEWPAT marker tables while retaining base R's numeric NA handling.
# Callers pin the chromosome column to character. With that class read.table
# represents the token "NA" as NA_character_, and an empty field as "".
newpat_read_marker_table <- function(..., chromosome_column="chr") {
  x <- read.table(..., tryLogical=FALSE)
  if (chromosome_column %in% names(x)) {
    chromosome <- x[[chromosome_column]]
    chromosome[is.na(chromosome)] <- "NA"
    chromosome[!nzchar(trimws(chromosome))] <- NA_character_
    x[[chromosome_column]] <- chromosome
  }
  x
}

# GRCh37/GRCh38 primary chromosome X names. Other contig names retain their
# original identity, including distinct custom contigs with an X prefix.
newpat_cpi_is_x <- function(chromosome) {
  toupper(chromosome) %in% c("X", "CHRX", "NC_000023.10", "NC_000023.11", "CM000685.1", "CM000685.2")
}
