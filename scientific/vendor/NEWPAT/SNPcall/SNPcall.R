#!/usr/bin/env Rscript
# SNPcall 2.0 scientific core from NEWPAT ce59f4beeeec710b1b42d425cb87d7aad729f71d.
# Modified by NewPat contributors on 2026-11-10 and 2026-11-28 for prepared
# pileups and batched parallel read grouping with the upstream likelihood model.
# The byte-identical upstream source is frozen in tests/reference_r/2.0.
suppressPackageStartupMessages({
  library(optparse)
  library(tidyverse)
})

source(Sys.getenv("NEWPAT_PARALLEL_HELPER", unset = "/opt/newpat/lib/newpat_scientific/parallel.R"))
source(Sys.getenv("NEWPAT_SETTINGS_HELPER", unset = file.path(dirname(Sys.getenv(
  "NEWPAT_PARALLEL_HELPER", unset = "/opt/newpat/lib/newpat_scientific/parallel.R")), "settings.R")))
newpat_cfg <- newpat_settings("snp-call")

newpat_snp_empty <- function(panel) {
  data.frame(chr = panel$chr, pos = as.integer(panel$pos),
    REF = toupper(panel$ref), ALT = toupper(panel$alt), N_REF = 0L, N_ALT = 0L,
    N_Other = 0L, total_count = 0L, ratio = NA_real_, GL0 = NA_real_,
    GL1 = NA_real_, GL2 = NA_real_, GT = NA_character_,
    reads_discarded_for_indels = NA_integer_,
    ratio_reads_discarded_for_indels = NA_real_,
    combined_bases = NA_character_, combined_counts = NA_character_,
    stringsAsFactors = FALSE)
}

newpat_snp_group_reads <- function(observations) {
  # The caller sorts by locus, QNAME and window position. Keep groups whole
  # both when splitting work and when combining their bases and qualities.
  n <- nrow(observations)
  first <- integer()
  if (n) {
    previous <- seq_len(n - 1L)
    following <- previous + 1L
    first <- c(1L, following[observations$SNP_id[previous] != observations$SNP_id[following] |
                             observations$df.V7[previous] != observations$df.V7[following]])
  }
  widths <- diff(c(first, n + 1L))
  regular <- all(widths <= 3L) && !anyNA(observations$df.V5) && !anyNA(observations$df.qual)
  aggregate_reads <- function(groups) {
    starts <- first[groups]
    if (regular && length(groups)) {
      # A regular read contributes one, two or three entries. Join each
      # positional column in a single vector operation for all such reads.
      pairs <- which(widths[groups] == 2L)
      triples <- which(widths[groups] == 3L)
      collapse_window <- function(values) {
        result <- as.character(values[starts])
        if (length(pairs)) {
          i <- starts[pairs]
          result[pairs] <- paste(values[i], values[i + 1L], sep = "|")
        }
        if (length(triples)) {
          i <- starts[triples]
          result[triples] <- paste(values[i], values[i + 1L], values[i + 2L], sep = "|")
        }
        result
      }
      return(tibble(SNP_id = observations$SNP_id[starts], df.V7 = observations$df.V7[starts],
                    df.V5 = collapse_window(observations$df.V5),
                    df.qual = collapse_window(observations$df.qual)))
    }
    # Preserve the original parser's treatment of missing or repeated entries.
    rows <- if (length(groups)) seq.int(starts[1L], max(starts + widths[groups] - 1L)) else integer()
    observations[rows, , drop = FALSE] %>% group_by(SNP_id, df.V7) %>%
      summarise(df.V5 = paste(df.V5, collapse = "|"),
                df.qual = paste(df.qual, collapse = "|"), .groups = "drop")
  }
  memory_mib <- as.numeric(object.size(observations)) * 3 / 1024^2
  workers <- newpat_parallel_workers(max(1L, n), memory_mib = memory_mib)
  tasks <- if (workers == 1L || length(first) <= 1L) list(seq_along(first)) else
    parallel::splitIndices(length(first), min(length(first), 2L * workers))
  parts <- newpat_parallel_lapply(tasks, aggregate_reads, label = "snp-read-groups",
                                  workers = min(workers, length(tasks)), memory_mib = memory_mib)
  bind_rows(parts)
}

validate_panel <- function(x) {
  if (!identical(names(x), c("chr", "pos", "ref", "alt")))
    stop("SNP list must have header: chr, pos, ref, alt")
  if (nrow(x) == 0L || anyNA(x)) stop("Empty SNP list or missing values")
  if (any(!nzchar(x$chr)) || any(grepl(":", x$chr, fixed=TRUE)) ||
      any(!grepl("^[0-9]+$", x$pos))) stop("Invalid coordinates")
  p <- as.numeric(x$pos)
  if (any(!is.finite(p) | p < 2 | p > .Machine$integer.max-1))
    stop("Positions must be integers between 2 and 2147483646")
  if (any(!toupper(x$ref) %in% c("A","C","G","T")) ||
      any(!toupper(x$alt) %in% c("A","C","G","T")) ||
      any(toupper(x$ref) == toupper(x$alt))) stop("Invalid REF/ALT")
  if (anyDuplicated(paste(x$chr, as.integer(p), sep=":")))
    stop("Duplicate SNP coordinates")
  invisible(TRUE)
}

call_sample <- function(pileup_file, snplist_file, block_observations = 131072L, phase = NULL) {
cat(">> reading snp list...\n")
snp_input <- readr::read_tsv(
  snplist_file, col_names = FALSE,
  col_types = readr::cols(.default = readr::col_character()),
  na = character(), show_col_types = FALSE, num_threads = 1L
)
if (nrow(snp_input) == 0L || nrow(readr::problems(snp_input)) > 0L) {
  stop("Empty or malformed tab-separated SNP list")
}
fields <- c("chr", "pos", "ref", "alt")
first <- vapply(snp_input, `[[`, character(1), 1L, USE.NAMES = FALSE)
header <- tolower(first)
columns <- if (length(first) == 4L) fields else if (length(first) == 3L) fields[-1L] else {
  stop("Expected SNP columns chr, pos, ref, alt or pos, ref, alt")
}
if (setequal(header, columns)) {
  snp_input <- snp_input[-1L, match(columns, header), drop=FALSE]
}
names(snp_input) <- columns
# Three-column panels encode the chromosome and position in a single field.
if (identical(names(snp_input), c("pos", "ref", "alt"))) {
  keys <- strsplit(snp_input$pos, ":", fixed = TRUE)
  if (any(lengths(keys) != 2L)) stop("Invalid legacy SNP coordinates")
  snp_input <- data.frame(
    chr = vapply(keys, `[`, "", 1L),
    pos = vapply(keys, `[`, "", 2L),
    ref = snp_input$ref, alt = snp_input$alt, stringsAsFactors = FALSE)
}
if (!identical(names(snp_input), c("chr", "pos", "ref", "alt"))) {
  stop("SNP list must have columns: chr, pos, ref, alt")
}
if (nrow(snp_input) == 0L || anyNA(snp_input)) {
  stop("SNP list is empty or contains missing values")
}
if (any(!nzchar(snp_input$chr)) ||
    any(grepl(":", snp_input$chr, fixed = TRUE)) ||
    any(!grepl("^[0-9]+$", snp_input$pos))) {
  stop("Invalid chromosome or position")
}
positions_numeric <- as.numeric(snp_input$pos)
if (any(!is.finite(positions_numeric) |
        positions_numeric < 2 |
        positions_numeric > .Machine$integer.max - 1)) {
  stop("SNP positions must be integers between 2 and 2147483646")
}
snp_input$ref <- toupper(snp_input$ref)
snp_input$alt <- toupper(snp_input$alt)
if (any(!snp_input$ref %in% c("A", "C", "G", "T")) ||
    any(!snp_input$alt %in% c("A", "C", "G", "T")) ||
    any(snp_input$ref == snp_input$alt)) {
  stop("REF and ALT must be different single A/C/G/T bases")
}
snp_input$pos <- as.integer(positions_numeric)
snp_input <- newpat_panel_sites(snp_input, "pos", c("ref", "alt"))
cat(">> reading pileup...\n")
if (file.info(pileup_file)$size == 0) return(newpat_snp_empty(snp_input))
# Keep the first seven fields in memory. The parser also records skipped columns
# in its schema and reports rows that depart from that schema.
df <- suppressWarnings(readr::read_tsv(
  pileup_file, col_names = FALSE, col_types = readr::cols_only(
    X1 = "c", X2 = "i", X3 = "c", X4 = "i", X5 = "c", X6 = "c", X7 = "c"),
  quote = "", trim_ws = FALSE, na = character(), lazy = FALSE, num_threads = 1L))
width <- length(readr::spec(df)$cols)
if (!width && !nrow(df)) return(newpat_snp_empty(snp_input))
# samtools repeats at least three fields per BAM after the three site fields.
# A composite count of at least six can describe two or more sample groups.
sample_fields <- width - 3L
ambiguous <- sample_fields >= 6L && any(sample_fields %% seq.int(2L, floor(sqrt(sample_fields))) == 0L)
schema <- "Regenerate from a single BAM with --output-QNAME and no extra fields."
if (width < 7L || ambiguous) stop(basename(pileup_file), ": data row 1 has ", width,
                                 " columns. The layout must identify one sample with QNAME in column seven. ", schema)
issues <- readr::problems(df)
if (nrow(issues)) stop(basename(pileup_file), ": data row ", issues$row[1L], ", column ", issues$col[1L],
                       ": expected ", issues$expected[1L], ", got ", issues$actual[1L], ". ", schema)
df <- as.data.frame(df)
names(df) <- paste0("V", seq_len(7L))
snp_input <- newpat_panel_sites(snp_input, "pos", c("ref", "alt"), unique(df$V1))
positions_numeric <- snp_input$pos
fake_DNP <- snp_input %>% transmute(pos = paste(chr, positions_numeric, sep=":"), ref, alt)
depth <- suppressWarnings(as.numeric(df$V4))
if (any(!is.finite(depth) | depth < 0 | depth != floor(depth))) stop("Invalid pileup depth")
df <- df[depth > 0, , drop = FALSE]
if (!nrow(df)) return(newpat_snp_empty(snp_input))
panel_index <- match(paste(df$V1, df$V2, sep=":"), fake_DNP$pos)
mismatch <- which(!is.na(panel_index) & toupper(df$V3) != fake_DNP$ref[panel_index])
if (length(mismatch)) {
  i <- mismatch[[1L]]
  stop("SNP panel REF differs from pileup at ", df$V1[i], ":", df$V2[i])
}
# Keep windows whole when batching. Overlapping SNPs may reuse the same coordinate.
windows <- cbind(paste(snp_input$chr, as.integer(positions_numeric) - 1L, sep = ":"),
                 fake_DNP$pos,
                 paste(snp_input$chr, as.integer(positions_numeric) + 1L, sep = ":"))
df$chr <- paste(df$V1, df$V2, sep = ":")
df <- df[df$chr %in% windows, , drop = FALSE]
cat(">> input loaded correctly\n")
if (!nrow(df)) return(newpat_snp_call_block(df, snp_input, fake_DNP, phase))
# Weight each window by the reads which would be expanded into observation rows.
depth_by_position <- rowsum(as.double(df$V4), df$chr, reorder = FALSE)
window_depth <- matrix(depth_by_position[match(windows, rownames(depth_by_position)), 1L],
                       nrow = nrow(snp_input))
weights <- rowSums(window_depth, na.rm = TRUE)
if (sum(weights) <= block_observations || length(weights) == 1L)
  return(newpat_snp_call_block(df, snp_input, fake_DNP, phase))

block <- integer(length(weights))
group <- 1L
used <- 0
for (i in seq_along(weights)) {
  if (used > 0 && used + weights[i] > block_observations) {
    group <- group + 1L
    used <- 0
  }
  block[i] <- group
  used <- used + weights[i]
}
parts <- lapply(split(seq_along(block), block), function(sites) {
  belongs <- df$chr %in% windows[sites, , drop = FALSE]
  newpat_snp_call_block(df[belongs, , drop = FALSE], snp_input[sites, , drop = FALSE],
                       fake_DNP[sites, , drop = FALSE], phase)
})
result <- bind_rows(parts)
# The original full-panel merge sorts the composite keys using the active locale.
result <- result[order(paste(result$chr, result$pos, sep = ":")), , drop = FALSE]
rownames(result) <- NULL
result
}

newpat_snp_call_block <- function(df, snp_input, fake_DNP, phase = NULL) {
if (!is.null(phase)) phase("parse")
# In mpileup, a dot or comma is a match to the reference on either strand.
df$V5 <- mapply(
  function(reference, bases) {
    gsub("[.,]", toupper(reference), bases)
  },
  df$V3,
  df$V5,
  USE.NAMES = FALSE
)
df$V5 <- toupper(df$V5)
fake_DNP <- fake_DNP %>%
  mutate(
    ref = toupper(ref),
    alt = toupper(alt)
  )
df2 <- data.frame(
  df.chr = df$chr,
  df.V5 = df$V5,
  df.V7 = df$V7,
  df.qual = df$V6
)
# Preserve the upstream indel marker before aligning bases, names and qualities.
marked_bases <- gsub('\\*', '@', df2$df.V5)
marked_bases <- gsub('[.,actgACTG]([+-]\\d+)+', '@', marked_bases)
base_parts <- strsplit(marked_bases, "", fixed = TRUE)
name_parts <- strsplit(as.character(df2$df.V7), ",", fixed = TRUE)
# One QNAME cannot distinguish overlapping mates at the same coordinate.
duplicate_row <- match(TRUE, vapply(name_parts, anyDuplicated, integer(1)) > 0L)
if (!is.na(duplicate_row))
  stop("SNP pileup repeats a QNAME at one coordinate (", df2$df.chr[duplicate_row],
       "). SNPcall cannot distinguish these observations. For overlapping mates, check both ",
       "overlap removal and the minimum base quality; a threshold of zero can retain a suppressed mate.")
quality_parts <- strsplit(as.character(df2$df.qual), "", fixed = TRUE)
sizes <- lengths(base_parts)
direct <- all(!is.na(marked_bases) & !is.na(df2$df.V7) & !is.na(df2$df.qual)) &&
  all(sizes > 0L & sizes == lengths(name_parts) & sizes == lengths(quality_parts)) &&
  !any(grepl("[[:space:]]", marked_bases) | grepl("[[:space:]]", df2$df.V7) |
         grepl("[[:space:]]", df2$df.qual)) &&
  !any(grepl("(^,|,$|,,)", df2$df.V7)) &&
  all(nchar(df2$df.qual, type = "bytes") == nchar(df2$df.qual, type = "chars"))
if (!nrow(df2)) {
  # Keep the normal uncovered-locus joins and ordering for off-panel pileups.
  df3 <- df2
} else if (direct) {
  df3 <- data.frame(
    df.chr = rep.int(df2$df.chr, sizes),
    df.V5 = unlist(base_parts, use.names = FALSE),
    df.V7 = unlist(name_parts, use.names = FALSE),
    df.qual = unlist(lapply(df2$df.qual, function(x) as.integer(charToRaw(x)) - 33L),
                     use.names = FALSE), stringsAsFactors = FALSE)
} else {
# add commas at both ends of read names to enable the next step
df2$df.V7 <- paste0(",", df2$df.V7, ",")
# replace indels with a special character
df2$df.V5 <- gsub('\\*', '@', df2$df.V5)
df2$df.V5 <- gsub('[.,actgACTG]([+-]\\d+)+', '@', df2$df.V5)
# replace delimiters in bases and read names with a single space
df2$df.V5 <- gsub('', ' ', df2$df.V5)
df2$df.V7 <- gsub(',', ' ', df2$df.V7)
df2$df.qual <- gsub('', ' ', df2$df.qual)
# split values pairing base with the corresponding read
df3 <- df2 %>%
  separate_rows(df.V5, df.V7, df.qual, sep = " ") %>%
  mutate(
    df.qual = vapply(
      df.qual,
      function(x) {
        if (is.na(x) || !nzchar(x)) return(NA_integer_)
        values <- as.integer(charToRaw(x))
        if (length(values) != 1L) {
          stop("Invalid quality character")
        }
        as.integer(values - 33L)
      },
      integer(1)
    )
  )
}
rm(df, df2, base_parts, name_parts, quality_parts, marked_bases, sizes)
# Assign each SNP an identifier and its three expected positions.
if (!is.null(phase)) phase("group")
snp_coordinates <- tibble(
  SNP_id = seq_len(nrow(snp_input)),
  snp_chr = snp_input$chr,
  snp_pos = as.integer(snp_input$pos)
)
position_map <- bind_rows(
  snp_coordinates %>%
    transmute(
      SNP_id,
      position_order = 1L,
      df.chr = paste0(snp_chr, ":", snp_pos - 1L)
    ),
  snp_coordinates %>%
    transmute(
      SNP_id,
      position_order = 2L,
      df.chr = paste0(snp_chr, ":", snp_pos)
    ),
  snp_coordinates %>%
    transmute(
      SNP_id,
      position_order = 3L,
      df.chr = paste0(snp_chr, ":", snp_pos + 1L)
    )
)
# A position shared by nearby SNP windows belongs to both groups.
df3_marked <- df3 %>%
  filter(!is.na(df.V7), df.V7 != "") %>%
  inner_join(
    position_map,
    by = "df.chr",
    relationship = "many-to-many"
  ) %>%
  arrange(SNP_id, df.V7, position_order)
# One aggregation replaces three independent groupings and joins. Parallel
# tasks always contain the complete (SNP_id, QNAME) group, including overlapping
# windows; canonical group order is restored before all scientific calculations.
# Keep the target coordinate from the panel, even if a contig contains a pipe.
df_merged <- newpat_snp_group_reads(df3_marked) %>%
  mutate(df.chr = fake_DNP$pos[SNP_id]) %>%
  select(-SNP_id)
rm(df3, df3_marked)
# Keep observations spanning the three-base window with a read name.
df_merged2 <- df_merged[nchar(df_merged$df.V5) > 4, ]
df_merged3 <- df_merged2[nchar(df_merged2$df.V7) > 0, ]
# harmonize strand characters
df_merged3$df.V5 <- gsub('g', 'G', df_merged3$df.V5)
df_merged3$df.V5 <- gsub('a', 'A', df_merged3$df.V5)
df_merged3$df.V5 <- gsub('c', 'C', df_merged3$df.V5)
df_merged3$df.V5 <- gsub('t', 'T', df_merged3$df.V5)
df_merged3$df.V5 <- gsub(',', '.', df_merged3$df.V5)
# Count central indels before excluding reads with an indel anywhere in the window.
if (!is.null(phase)) phase("counts")
indel_observations <- df_merged3 %>%
  mutate(
    SNP_base = vapply(
      strsplit(df.V5, "|", fixed = TRUE),
      function(x) {
        if (length(x) != 3L) {
          stop("Expected three bases for indel statistics")
        }
        x[2]
      },
      character(1)
    )
  )
indel_summary <- indel_observations %>%
  group_by(SNP_key = df.chr) %>%
  summarise(
    reads_discarded_for_indels = sum(SNP_base == "@"),
    ratio_reads_discarded_for_indels =
      reads_discarded_for_indels / n(),
    .groups = "drop"
  )
# Only bases encode indels; chromosome and read names are identifiers.
df_merged4 <- df_merged3 %>% filter(!grepl("@", df.V5, fixed = TRUE))
# The middle base of each three-position window determines the observed SNP allele.
df_merged5 <- df_merged4 %>% mutate(df.V5.1 = substring(df.V5, 3, 3))
df_merged5 <- subset(df_merged5, select = -df.V5)
df_count2 <- df_merged5 %>% group_by(df.chr, df.V5.1) %>% summarise(n = n(), .groups = "drop")
data_info <- merge(df_count2, fake_DNP, by.x = "df.chr", by.y = "pos")
data_info2 <- data_info %>%
  mutate(is.alt = case_when(
    df.V5.1 == alt ~ "ALT",
    df.V5.1 != alt ~ "NO"
  ))
ref_dt <- subset(data_info2, df.V5.1 == ref)
colnames(ref_dt) <- c("SNPs", "geno", "n_ref", "ref", "alt", "is.alt")
alt_dt <- subset(data_info2, is.alt == "ALT")
colnames(alt_dt) <- c("SNPs", "geno", "n_alt", "ref", "alt", "is.alt")
altro_dt <- subset(data_info2, df.V5.1 != alt & df.V5.1 != ref)
altro_dt2 <- data.frame(altro_dt$df.chr, altro_dt$n)
altro_dt3 <- altro_dt2 %>% group_by(altro_dt.df.chr) %>% summarise(sum = sum(altro_dt.n), .groups = "drop")
colnames(altro_dt3) <- c("SNPs", "n_altro")
merged1 <- merge(ref_dt, alt_dt,  by.x = "SNPs", by.y = "SNPs", all = TRUE)
merged2 <- merge(merged1, altro_dt3, by.x = "SNPs", by.y = "SNPs", all = TRUE)
merged3 <- merge(merged2, fake_DNP, by.x = "SNPs", by.y = "pos",   all = TRUE)
# replace na with zero
merged3[is.na(merged3)] <- 0
dataframe_final <- merged3[, c(1, 13, 14, 3, 8, 12)]
colnames(dataframe_final) <- c("SNPs", "Reference", "Alternative", "N_Reference", "N_Alternative", "N_Altro")
dataframe_final <- dataframe_final %>% separate(SNPs, into = c("chr", "pos"), sep = ":")
dataframe_final$total_count <- dataframe_final$N_Reference + dataframe_final$N_Alternative + dataframe_final$N_Altro
dataframe_final$ratio <- dataframe_final$N_Reference / (dataframe_final$N_Reference + dataframe_final$N_Alternative)
if (!is.null(phase)) phase("likelihood")
# Same likelihood model as DNPcall.
computeGL_snp <- function(haps, Qavg, ref_hap, ploidy = 2) {
  n <- length(haps)
  if (length(Qavg) != n) {
    stop("haps e Qavg need to be of the same length")
  }
  eps <- 10^(-Qavg/10)
  isRef <- (haps == ref_hap)
  logL <- numeric(ploidy + 1)
  names(logL) <- 0:ploidy
  for (g in 0:ploidy) {
    p_ref <- (ploidy - g)/ploidy * (1 - eps) +
      g/ploidy * eps
    p_alt <- (ploidy - g)/ploidy * eps +
      g/ploidy * (1 - eps)
    pj <- ifelse(isRef, p_ref, p_alt)
    logL[as.character(g)] <- sum(log(pj))
  }
  logL
}
# Use only REF and ALT observations.
gl_reads <- df_merged5 %>%
  inner_join(fake_DNP, by = c("df.chr" = "pos")) %>%
  filter(df.V5.1 == ref | df.V5.1 == alt) %>%
  mutate(
    Q_snp = vapply(
      strsplit(df.qual, "|", fixed = TRUE),
      function(x) {
        if (length(x) < 2L) {
          stop("Missing quality for central SNP base")
        }
        as.numeric(x[2])
      },
      numeric(1)
    )
  )
if (any(!is.finite(gl_reads$Q_snp) | gl_reads$Q_snp < 0)) {
  stop("Invalid quality for SNP likelihood calculation")
}
positions <- unique(gl_reads$df.chr)
# Index once instead of rescanning every read for each SNP; ordering is the
# same as the upstream unique(gl_reads$df.chr) / subset sequence.
gl_rows <- split(seq_len(nrow(gl_reads)), match(gl_reads$df.chr, positions))
fit_block <- function(indices) {
  likelihoods <- vapply(indices, function(index) {
    rows <- gl_rows[[as.character(index)]]
    computeGL_snp(haps = gl_reads$df.V5.1[rows], Qavg = gl_reads$Q_snp[rows],
                  ref_hap = gl_reads$ref[rows[[1L]]], ploidy = 2)
  }, numeric(3))
  best <- vapply(seq_along(indices), function(i) which.max(likelihoods[, i]), integer(1))
  data.frame(SNPs = positions[indices],
             GL0 = unname(likelihoods[1L, ]), GL1 = unname(likelihoods[2L, ]),
             GL2 = unname(likelihoods[3L, ]), GT = c("0/0", "0/1", "1/1")[best],
             stringsAsFactors = FALSE)
}
# Keep full loci together so read order within each likelihood is unchanged.
# Small panels use one block; deeper loci can justify workers at lower counts.
locus_count <- length(positions)
task_limit <- min(locus_count, max(1L, locus_count %/% 1024L, nrow(gl_reads) %/% 524288L))
memory_mib <- if (task_limit > 1L) 3 * as.numeric(object.size(gl_reads)) / 1024^2 else NULL
workers <- if (task_limit > 1L) newpat_parallel_workers(task_limit, memory_mib) else 1L
blocks <- if (workers > 1L) parallel::splitIndices(locus_count, min(task_limit, 2 * workers)) else
  list(seq_along(positions))
gl_table <- bind_rows(newpat_parallel_lapply(blocks, fit_block, label = "snp-likelihood-loci",
  workers = workers, memory_mib = memory_mib))
if (!is.null(phase)) phase("format")
idx <- match(
  paste(dataframe_final$chr, dataframe_final$pos, sep = ":"),
  gl_table$SNPs
)
dataframe_final$GL0 <- gl_table$GL0[idx]
dataframe_final$GL1 <- gl_table$GL1[idx]
dataframe_final$GL2 <- gl_table$GL2[idx]
dataframe_final$GT <- gl_table$GT[idx]
other_fraction <- with(
  dataframe_final,
  N_Altro / (N_Reference + N_Alternative + N_Altro)
)
dataframe_final$GT[
  which(!is.na(other_fraction) & other_fraction >= newpat_cfg$other_fraction_max)
] <- NA_character_
indel_idx <- match(
  paste(dataframe_final$chr, dataframe_final$pos, sep = ":"),
  indel_summary$SNP_key
)
dataframe_final$reads_discarded_for_indels <-
  indel_summary$reads_discarded_for_indels[indel_idx]
dataframe_final$ratio_reads_discarded_for_indels <-
  indel_summary$ratio_reads_discarded_for_indels[indel_idx]
dataframe_final <- dataframe_final %>%
  rename(
    REF = Reference,
    ALT = Alternative,
    N_REF = N_Reference,
    N_ALT = N_Alternative,
    N_Other = N_Altro
  )

# Per-allele observations, equivalent to DNPcall combined_bases/counts.
allele_counts <- df_merged5 %>%
  group_by(SNP_key = df.chr, df.V5.1) %>%
  summarise(n = n(), .groups="drop") %>%
  group_by(SNP_key) %>%
  summarise(combined_bases=paste(df.V5.1,collapse="-"),
            combined_counts=paste(n,collapse="-"), .groups="drop")
allele_idx <- match(paste(dataframe_final$chr,dataframe_final$pos,sep=":"),
                    allele_counts$SNP_key)
dataframe_final$combined_bases <- allele_counts$combined_bases[allele_idx]
dataframe_final$combined_counts <- allele_counts$combined_counts[allele_idx]

return(dataframe_final)

}

newpat_snp_memory_mb <- function() {
  if (file.exists("/proc/self/status")) {
    line <- grep("^VmRSS:", readLines("/proc/self/status", warn = FALSE), value = TRUE)
    if (length(line)) return(as.numeric(gsub("[^0-9]", "", line[[1L]])) / 1024)
  }
  NA_real_
}

# Per-invocation diagnostic only. Attribute elapsed time to the parent phase,
# including its worker waits. RSS is sampled at phase boundaries, not a peak.
newpat_snp_profile <- function(path) {
  previous <- NULL
  started <- 0
  totals <- list()
  function(next_phase = NULL) {
    now <- unname(proc.time()[["elapsed"]])
    if (!is.null(previous)) {
      item <- totals[[previous]]
      if (is.null(item)) item <- list(seconds = 0, calls = 0L, rss_mib = NA_real_)
      item$seconds <- item$seconds + (now - started)
      item$calls <- item$calls + 1L
      rss <- tryCatch(newpat_snp_memory_mb(), error = function(e) NA_real_)
      if (is.finite(rss)) item$rss_mib <- max(rss, item$rss_mib, na.rm = TRUE)
      totals[[previous]] <<- item
    }
    previous <<- next_phase
    started <<- unname(proc.time()[["elapsed"]])
    if (is.null(next_phase) && dir.exists(dirname(path))) {
      tryCatch(jsonlite::write_json(list(schema_version = 1L, phases = totals), path,
                                    auto_unbox = TRUE, digits = 6, na = "null"),
               error = function(e) message("SNP phase measurements unavailable"))
    }
    invisible(NULL)
  }
}

newpat_snp_main <- function() {
  options <- list(
    make_option(c("-p", "--pileup"), type = "character"),
    make_option(c("-s", "--snplist"), type = "character"),
    make_option(c("-o", "--out"), type = "character", default = "SNPcall_output.txt"))
  arguments <- parse_args(OptionParser(option_list = options))
  if (is.null(arguments$pileup) || is.null(arguments$snplist))
    stop("Required: --pileup --snplist --out")
  newpat_write_settings("snp-call", newpat_cfg, dirname(arguments$out))
  cat(">> SNPcall 2.0 started\n")
  started <- unname(proc.time()[["elapsed"]])
  resident_start <- newpat_snp_memory_mb()
  phase <- NULL
  if (nzchar(Sys.getenv("NEWPAT_PERFORMANCE_DIR"))) {
    phase <- newpat_snp_profile(file.path(dirname(dirname(arguments$out)), "work", "snp-profile.json"))
    phase("read")
  }
  final <- call_sample(arguments$pileup, arguments$snplist, phase = phase)
  if (!is.null(phase)) phase("write")
  write.table(final, arguments$out, sep = "\t", quote = FALSE, row.names = FALSE)
  if (!is.null(phase)) phase("plots")
  source(Sys.getenv("NEWPAT_PLOTS_HELPER", unset = "/opt/newpat/lib/newpat_scientific/plots.R"))
  directory <- dirname(arguments$out)
  sample <- "sample_0001"
  newpat_sample_plots(final, file.path(directory, "plots", sample), sample, "SNP")
  if (!is.null(phase)) phase("write")
  summary_directory <- file.path(directory, "summary")
  dir.create(summary_directory, recursive = TRUE, showWarnings = FALSE)
  genotype <- final[, c("chr", "pos", "REF", "ALT", "GT")]
  names(genotype)[[5L]] <- paste0("GT_", sample)
  write.table(genotype, file.path(summary_directory, "SNPcall_AllGenotypes.txt"),
              sep = "\t", quote = FALSE, row.names = FALSE)
  if (!is.null(phase)) phase("plots")
  newpat_genotype_summary(genotype, summary_directory, "SNP")
  if (!is.null(phase)) phase()
  resources <- data.frame(sample = sample,
    seconds = unname(proc.time()[["elapsed"]]) - started,
    resident_MB_start = resident_start, resident_MB_end = newpat_snp_memory_mb())
  write.table(resources, file.path(summary_directory, "resources.tsv"),
              sep = "\t", quote = FALSE, row.names = FALSE)
  cat(">> done\n")
}

if (sys.nframe() == 0L) newpat_snp_main()
