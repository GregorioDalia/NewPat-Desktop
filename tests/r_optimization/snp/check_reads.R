#!/usr/bin/env Rscript
# Full-table differential tests against the byte-identical SNPcall 2.0 core.
arguments <- commandArgs(trailingOnly = TRUE)
if (length(arguments) != 1L) stop("Expected one repository root argument")
repository <- normalizePath(arguments[[1L]], mustWork = TRUE)
Sys.setenv(NEWPAT_PARALLEL_HELPER = file.path(repository, "src/newpat_scientific/parallel.R"))
load_core <- function(path, upstream = FALSE) {
  environment <- new.env(parent = globalenv())
  expressions <- parse(file = path)
  if (upstream) expressions <- Filter(function(x) !identical(x, quote(main())), expressions)
  for (expression in expressions) eval(expression, environment)
  environment
}
reference <- load_core(file.path(repository, "tests/reference_r/2.0/SNPcall.R"), TRUE)
candidate <- load_core(file.path(repository, "scientific/vendor/NEWPAT/SNPcall/SNPcall.R"))
root <- tempfile("snp2-regression-")
dir.create(root)
row <- function(position, bases, names, qualities = NULL, chromosome = "chr1", extra = NULL) {
  count <- length(strsplit(names, ",", fixed = TRUE)[[1L]])
  if (is.null(qualities)) qualities <- paste(rep("I", count), collapse = "")
  paste(c(chromosome, position, "A", count, bases, qualities, names, extra), collapse = "\t")
}
window <- function(center, center_bases, names, qualities = NULL, chromosome = "chr1") {
  count <- length(strsplit(names, ",", fixed = TRUE)[[1L]])
  flank <- paste(rep(".", count), collapse = "")
  c(row(center - 1L, flank, names, chromosome = chromosome),
    row(center, center_bases, names, qualities, chromosome),
    row(center + 1L, flank, names, chromosome = chromosome))
}
panel <- function(positions = 50L, chromosome = "chr1") {
  data.frame(chr = chromosome, pos = positions, ref = "A", alt = "G")
}
names_100 <- paste(sprintf("read_%03d", seq_len(100L)), collapse = ",")
base_cases <- list(
  ordinary = list(panel(), window(50L, ".,gT", "a,B,read,shared")),
  shared_distant_windows = list(panel(c(50L, 120L)), c(
    window(50L, "..GG", "a,b,c,shared"), window(120L, "GG..", "a,b,c,shared"))),
  shared_overlapping_windows = list(panel(c(50L, 51L)),
    vapply(49:52, function(p) row(p, ".G", "shared1,shared2"), "")),
  mixed_qualities = list(panel(), window(50L, "....GG", "a,b,c,d,e,f", "!#5I?~")),
  other_below_threshold = list(panel(), window(50L,
    paste0(strrep("A", 81L), strrep("G", 10L), strrep("T", 9L)), names_100)),
  other_at_threshold = list(panel(), window(50L,
    paste0(strrep("A", 80L), strrep("G", 10L), strrep("T", 10L)), names_100)),
  reference_only = list(panel(), window(50L, "....", "a,b,c,d")),
  alternative_only = list(panel(), window(50L, "GGGG", "a,b,c,d")),
  other_only = list(panel(), window(50L, "TTTT", "a,b,c,d")),
  center_and_flank_indels = list(panel(), c(
    row(49L, "..*..", "a,b,c,d,e"), row(50L, "AG.A+1A-2", "a,b,c,d,e"),
    row(51L, ".....", "a,b,c,d,e"))),
  incomplete_reads = list(panel(), c(
    row(49L, "...", "complete,left,single"), row(50L, "GG.", "complete,left,right"),
    row(51L, ".G", "complete,right"))),
  absent_panel_locus = list(panel(c(50L, 120L)), window(50L, "..GG", "a,b,c,d")),
  off_panel_observations = list(panel(), c(window(50L, "..GG", "a,b,c,d"),
    window(120L, "TTTT", "a,b,c,d"))),
  only_off_panel = list(panel(c(120L, 50L)), window(300L, "..GG", "a,b,c,d")),
  optional_columns = list(panel(), vapply(49:51, function(p)
    row(p, "..GG", "a,b,c,d", extra = c("unused text", 123, "NA")), "")),
  numeric_qnames = list(panel(chromosome = "1"),
    window(50L, "..G", "100,101,102", chromosome = "1")),
  empty_qname = list(panel(), window(50L, ".G.", "a,,b")),
  missing_qname = list(panel(), window(50L, ".", "NA")),
  whitespace_qname = list(panel(), window(50L, ".G", "read name,b")),
  unicode_qnames = list(panel(), window(50L, ".G", "\u00e9,Z")),
  invalid_quality_length = list(panel(), window(50L, "..G", "a,b,c", "II")),
  duplicate_read_observations = list(panel(), window(50L, "..G", "a,a,b")),
  interleaved_groups = list(panel(c(50L, 51L, 120L)), c(
    vapply(49:52, function(p) row(p, strrep(".G", 50L), names_100), ""),
    window(120L, strrep("G.", 50L), names_100)))
)
configurations <- list(serial = c("serial", "4"), auto2 = c("auto", "2"),
                       auto4 = c("auto", "4"), repeat4 = c("auto", "4"))
evaluate <- function(environment, pileup, snplist) {
  tryCatch({
    invisible(capture.output(result <- suppressMessages(suppressWarnings(
      environment$call_sample(pileup, snplist)))))
    list(ok = TRUE, result = result)
  }, error = function(error) list(ok = FALSE, message = conditionMessage(error)))
}
original_locale <- Sys.getlocale("LC_COLLATE")
comparisons <- 0L
results <- list()
for (locale in unique(c(original_locale, "C", "C.UTF-8"))) {
  selected <- suppressWarnings(Sys.setlocale("LC_COLLATE", locale))
  if (!nzchar(selected)) next
  for (name in names(base_cases)) {
    case <- base_cases[[name]]
    snplist <- file.path(root, paste0(name, ".tsv"))
    pileup <- file.path(root, paste0(name, ".pileup"))
    write.table(case[[1L]], snplist, quote = FALSE, sep = "\t", row.names = FALSE)
    writeLines(case[[2L]], pileup, useBytes = TRUE)
    expected <- evaluate(reference, pileup, snplist)
    for (configuration in configurations) {
      Sys.setenv(NEWPAT_EXECUTION_MODE = configuration[[1L]], NEWPAT_MAX_WORKERS = configuration[[2L]])
      actual <- evaluate(candidate, pileup, snplist)
      if (name == "duplicate_read_observations") {
        # The old caller cannot resolve a repeated name. The new one must
        # return exactly one unavailable marker and all three reasons.
        events <- attr(actual$result, "identity")
        stopifnot(actual$ok, nrow(actual$result) == 1L, is.na(actual$result$GT),
                  actual$result$total_count == 0L, nrow(events) == 3L,
                  identical(sort(events$position), 49:51),
                  all(events$reason == "repeated_qname"), all(events$action == "exclude_marker"))
      } else if (name %in% c("empty_qname", "whitespace_qname", "invalid_quality_length")) {
        stopifnot(!actual$ok, grepl("Invalid SNP pileup", actual$message))
      } else if (expected$ok != actual$ok || (expected$ok && !identical(expected$result, actual$result))) {
        print(list(reference = expected, candidate = actual))
        stop("SNP 2.0 mismatch: ", name, " / ", locale, " / ", paste(configuration, collapse = ":"))
      }
      comparisons <- comparisons + 1L
    }
    if (!expected$ok && !name %in% c("whitespace_qname", "invalid_quality_length", "duplicate_read_observations"))
      stop("Unexpected oracle failure: ", name, ": ", expected$message)
    results[[name]] <- expected$result
  }
}
# Start + mapping quality and end marks are not observations. Exercise marks
# on the panel, including punctuation that also has a meaning in the bases field.
snplist <- file.path(root, "ends.tsv")
pileup <- file.path(root, "ends.pileup")
write.table(panel(), snplist, quote = FALSE, sep = "\t", row.names = FALSE)
writeLines(c(row(49L, "^$.^,.", "a,b"), row(50L, ".G", "a,b"), row(51L, ".$.$", "a,b")), pileup)
marked <- candidate$call_sample(pileup, snplist)
writeLines(window(50L, ".G", "a,b"), pileup)
stopifnot(identical(marked, candidate$call_sample(pileup, snplist)),
          marked$N_REF == 1L, marked$N_ALT == 1L, is.null(attr(marked, "identity")))
# Force adjacent loci into separate blocks; read windows can overlap and arrive
# out of panel order. The uncovered site must retain the same zeros and NAs.
shuffled <- panel(c(120L, 51L, 700L, 50L))
snplist <- file.path(root, "shuffled-blocks.tsv")
pileup <- file.path(root, "shuffled-blocks.pileup")
write.table(shuffled, snplist, quote = FALSE, sep = "\t", row.names = FALSE)
writeLines(base_cases$interleaved_groups[[2L]], pileup)
expected <- evaluate(reference, pileup, snplist)
stopifnot(expected$ok)
for (configuration in configurations) {
  Sys.setenv(NEWPAT_EXECUTION_MODE = configuration[[1L]], NEWPAT_MAX_WORKERS = configuration[[2L]])
  small_blocks <- candidate$call_sample(pileup, snplist, block_observations = 10)
  stopifnot(identical(small_blocks, expected$result))
}
# One coordinate belongs to two windows. The same collision is incomplete
# on the left and unresolved on the right, independent of order and block size.
for (order in list(50:51, 51:50)) {
  write.table(panel(order), snplist, quote=FALSE, sep="\t", row.names=FALSE)
  pile <- c(row(49L, ".", "ref"), row(50L, ".GG", "ref,q,q"),
            row(51L, ".G", "ref,q"), row(52L, ".G", "ref,q"))
  for (lines in list(pile, rev(pile))) {
    writeLines(lines, pileup)
    for (limit in c(1L, 131072L)) {
      result <- candidate$call_sample(pileup, snplist, block_observations = limit)
      events <- arrange(attr(result, "identity"), pos1)
      stopifnot(identical(result$GT, c("0/0", NA_character_)), all(result$N_ALT == 0L),
                identical(events$pos1, 50:51), all(events$position == 50L),
                identical(events$action, c("exclude_group", "exclude_marker")))
    }
  }
}
Sys.setlocale("LC_COLLATE", original_locale)
# Incomplete read windows and repeated pileup rows must retain the exact
# grouping semantics, including NA and order across worker boundaries.
for (widths in list(c(1L, 2L, 3L, 1L), c(1L, 4L, 2L, 3L))) {
  obs <- tibble(SNP_id = rep(c(1L, 1L, 2L, 2L), widths),
                df.V7 = rep(c("a", "b", "a", "b"), widths),
                df.V5 = rep(c("A", "G", "@"), length.out = sum(widths)),
                df.qual = seq_len(sum(widths)))
  if (max(widths) == 4L) obs$df.qual[4L] <- NA_integer_
  expected <- obs %>% group_by(SNP_id, df.V7) %>%
    summarise(df.V5 = paste(df.V5, collapse = "|"), df.qual = paste(df.qual, collapse = "|"),
              .groups = "drop")
  for (configuration in configurations) {
    Sys.setenv(NEWPAT_EXECUTION_MODE = configuration[[1L]], NEWPAT_MAX_WORKERS = configuration[[2L]])
    stopifnot(identical(candidate$newpat_snp_group_reads(obs), expected))
  }
}
# Independent assertions prevent an accidentally empty oracle comparison.
stopifnot(results$shared_distant_windows$total_count == c(4L, 4L))
stopifnot(results$shared_overlapping_windows$total_count == c(2L, 2L))
stopifnot(results$other_below_threshold$GT == "0/1", is.na(results$other_at_threshold$GT))
stopifnot(results$reference_only$GT == "0/0", results$alternative_only$GT == "1/1")
stopifnot(is.na(results$other_only$GT), is.na(results$other_only$GL0))
stopifnot(results$center_and_flank_indels$N_REF == 1L,
          results$center_and_flank_indels$N_ALT == 1L,
          results$center_and_flank_indels$reads_discarded_for_indels == 2L,
          results$center_and_flank_indels$ratio_reads_discarded_for_indels == 2 / 5)
# A contig/read name is metadata. Renaming it must preserve all scientific values;
# the frozen upstream mishandles these names, so use its ordinary-name result.
for (name in c("shared_overlapping_windows", "center_and_flank_indels")) {
  for (chromosome in c("chr@1", "chr|1")) {
    expected <- results[[name]]
    expected$chr <- chromosome
    snplist <- file.path(root, "renamed.tsv")
    pileup <- file.path(root, "renamed.pileup")
    target <- base_cases[[name]][[1L]]
    target$chr <- chromosome
    write.table(target, snplist, sep = "\t", quote = FALSE, row.names = FALSE)
    reads <- sub("^chr1", chromosome, base_cases[[name]][[2L]])
    reads <- sub("shared1", "shared@1", reads, fixed = TRUE)
    writeLines(reads, pileup)
    for (configuration in configurations) {
      Sys.setenv(NEWPAT_EXECUTION_MODE = configuration[[1L]], NEWPAT_MAX_WORKERS = configuration[[2L]])
      stopifnot(identical(candidate$call_sample(pileup, snplist), expected))
    }
  }
}
# Empty whole-sample input uses the upstream worker fallback, including NA
# indel statistics; the upstream call_sample itself never receives this input.
empty <- file.path(root, "empty.pileup")
file.create(empty)
snplist <- file.path(root, "empty.tsv")
write.table(panel(c(50L, 120L)), snplist, sep = "\t", quote = FALSE, row.names = FALSE)
zero <- candidate$call_sample(empty, snplist)
stopifnot(identical(zero$total_count, c(0L, 0L)), all(is.na(zero$GT)),
          all(is.na(zero$ratio)), all(is.na(zero$reads_discarded_for_indels)))
writeLines("chr1\t50\tA\t0\t*\t*\t*", empty)
stopifnot(identical(zero, candidate$call_sample(empty, snplist)))
legacy <- file.path(root, "legacy.tsv")
writeLines(c("pos\tref\talt", "chr1:50\tA\tG"), legacy)
ordinary <- file.path(root, "reference_only.pileup")
stopifnot(identical(results$reference_only, candidate$call_sample(ordinary, legacy)))
# readr's own thread pool must respect the same serial/resource budget.
settings <- options(readr.num_threads = 8L)
trace("read_tsv", where = asNamespace("readr"), print = FALSE,
      tracer = quote(stopifnot(identical(num_threads, 1L))))
invisible(candidate$call_sample(ordinary, legacy))
untrace("read_tsv", where = asNamespace("readr"))
options(settings)
# Cross the likelihood threshold by one locus. Input order differs from the
# lexical order of coordinate strings; compare all GL/GT and count columns.
likelihood_oracles <- new.env(parent = emptyenv())
check_likelihood <- function(count, mode, child = FALSE) {
  coords <- rev(50L + 5L * seq_len(count))
  snps <- file.path(root, "likelihood.tsv")
  reads <- file.path(root, "likelihood.pileup")
  write.table(panel(coords), snps, sep = "\t", quote = FALSE, row.names = FALSE)
  writeLines(unlist(lapply(sort(coords), function(p) {
    bases <- c("..GG", "GGGG", "....")[[1L + p %% 3L]]
    window(p, bases, "r1,r2,r3,r4", qualities = "5?II")
  }), use.names = FALSE), reads)
  logs <- tempfile("likelihood-events-", tmpdir = root)
  Sys.setenv(NEWPAT_EXECUTION_MODE = mode, NEWPAT_MAX_WORKERS = "2",
             NEWPAT_PARALLEL_LOG_DIR = logs, NEWPAT_PARALLEL_CHILD = if (child) "1" else "")
  key <- as.character(count)
  if (!exists(key, envir = likelihood_oracles, inherits = FALSE)) {
    likelihood_oracles[[key]] <- evaluate(reference, reads, snps)
  }
  expected <- likelihood_oracles[[key]]
  actual <- evaluate(candidate, reads, snps)
  stopifnot(expected$ok, actual$ok, identical(actual$result, expected$result),
            nrow(actual$result) == count)
  lines <- unlist(lapply(list.files(logs, full.names = TRUE), readLines), use.names = FALSE)
  events <- Filter(function(x) x$label == "snp-likelihood-loci", lapply(lines, jsonlite::fromJSON))
  plans <- Filter(function(x) x$event == "plan", events)
  starts <- Filter(function(x) x$event == "task-start", events)
  expected_workers <- if (mode == "auto" && !child && count >= 2048L) 2L else 1L
  stopifnot(length(plans) == 1L, plans[[1L]]$workers == expected_workers,
            length(starts) == expected_workers)
  pids <- unique(vapply(starts, function(x) as.integer(x$pid), integer(1)))
  stopifnot(length(pids) == expected_workers,
            (plans[[1L]]$coordinator_pid %in% pids) == (expected_workers == 1L))
}
check_likelihood(2047L, "auto")
check_likelihood(2048L, "serial")
check_likelihood(2048L, "auto")
check_likelihood(2048L, "auto", child = TRUE)
unlink(root, recursive = TRUE)
cat("PASS SNP 2.0 tables:", comparisons, "strict oracle comparisons and edge assertions\n")
