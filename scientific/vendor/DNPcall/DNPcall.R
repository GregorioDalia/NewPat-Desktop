# NewPat runs pileup acquisition and genotype calculation under a shared resource budget.
cat("\n###### DNPcall ######\n\n\n\n")


start_time <- Sys.time()
get_memory_usage_mb <- function() {
  mem_kb <- as.numeric(gsub("VmRSS:\\s+| kB", "", grep("VmRSS", readLines("/proc/self/status"), value = TRUE)))
  mem_mb <- mem_kb / 1024
  return(round(mem_mb, 2))
}

start_mem <- get_memory_usage_mb()

peak_mem <- start_mem

update_peak <- function() {
  current_mem <- get_memory_usage_mb()
  if (current_mem > peak_mem) {
    assign("peak_mem", current_mem, envir = .GlobalEnv)
  }
}




suppressPackageStartupMessages(library('tidyverse'))
suppressPackageStartupMessages(library('stringr'))
suppressPackageStartupMessages(library('purrr'))
suppressPackageStartupMessages(library('ComplexUpset'))
suppressPackageStartupMessages(library('parallel'))

args <- commandArgs(trailingOnly = TRUE)
error0 = c()

if(length(grep("bamlist",args)) != 0) {
  bamlist = strsplit(args[grep("--bamlist*",args)],"=")[[1]][[2]]
} else {
  error0 = c(error0,"bamlist")
}
if(length(grep("DNPs",args)) != 0) {
  DNPlist = strsplit(args[grep("--DNPs*",args)],"=")[[1]][[2]]
} else {
  error0 = c(error0,"DNPs")
}
if(length(grep("reference",args)) != 0) {
  reference = strsplit(args[grep("--reference*",args)],"=")[[1]][[2]]
} else {
  error0 = c(error0,"reference")
}
if(length(grep("out",args)) != 0) {
  output = strsplit(args[grep("--out*",args)],"=")[[1]][[2]]
} else {
  error0 = c(error0,"out")
}
if(length(error0)>0) {
  cat("Missing required arguments:",
      paste(error0, collapse = ", "),
      "\n", file = stderr())
  quit(save = "no", status = 2L)
}

dir.create(output, showWarnings = FALSE)
dir.create(file.path(output, "individual_outputs"), showWarnings = FALSE)
dir.create(file.path(output, "plots"), showWarnings = FALSE)
dir.create(file.path(output, "summary"), showWarnings = FALSE)

format_df_decimals <- function(df, digits = 3) {
  df[] <- lapply(df, function(col) {
    if (is.numeric(col)) {
      fractional <- is.finite(col) & col != trunc(col)
      col[fractional] <- round(col[fractional], digits)
      return(col)  # Q0 can yield an exact -Inf log-likelihood.
    } else {
      return(col)
    }
  })
  return(df)
}



# The legacy --parallel argument remains accepted. The common execution policy
# selects automatic or serial work for all R modules and caps the global pool.
source(Sys.getenv("NEWPAT_PARALLEL_HELPER", unset = "/opt/newpat/lib/newpat_scientific/parallel.R"))
source(Sys.getenv("NEWPAT_SETTINGS_HELPER", unset = file.path(dirname(Sys.getenv(
  "NEWPAT_PARALLEL_HELPER", unset = "/opt/newpat/lib/newpat_scientific/parallel.R")), "settings.R")))
source(file.path(dirname(.newpat_settings_helper), "read_identity.R"))
newpat_cfg <- newpat_settings("dnp-call")
newpat_write_settings("dnp-call", newpat_cfg, output)
source(Sys.getenv("NEWPAT_PLOTS_HELPER", unset = "/opt/newpat/lib/newpat_scientific/plots.R"))



r_bamlist<-read.table(bamlist,header=F,col.names = "samples")
panel_names <- c("chr","pos1","pos2","REF","ALT")
r_DNPlist <- read.table(DNPlist, header=FALSE, colClasses="character",
                       na.strings=NULL, quote="", comment.char="")
if (ncol(r_DNPlist) != length(panel_names)) stop("DNP list requires chr, pos1, pos2, REF, ALT")
header <- tolower(unlist(r_DNPlist[1L,], use.names=FALSE))
if (setequal(header, tolower(panel_names))) {
  r_DNPlist <- r_DNPlist[-1L, match(tolower(panel_names), header), drop=FALSE]
}
names(r_DNPlist) <- panel_names
if (!nrow(r_DNPlist) || any(!grepl("^[0-9]+$", c(r_DNPlist$pos1, r_DNPlist$pos2))))
  stop("Invalid DNP coordinates")
r_DNPlist$pos1 <- as.integer(r_DNPlist$pos1)
r_DNPlist$pos2 <- as.integer(r_DNPlist$pos2)
r_DNPlist$REF <- toupper(r_DNPlist$REF)
r_DNPlist$ALT <- toupper(r_DNPlist$ALT)
if (anyNA(r_DNPlist) || any(r_DNPlist$pos1 < 2 | r_DNPlist$pos2 != as.double(r_DNPlist$pos1) + 1) ||
    any(!grepl("^[ACGT]{2}$", c(r_DNPlist$REF, r_DNPlist$ALT))) || any(r_DNPlist$REF == r_DNPlist$ALT))
  stop("DNP list requires adjacent coordinates and distinct two-base REF/ALT alleles")
reference_contigs <- read.table(paste0(reference, ".fai"), sep="\t", header=FALSE, quote="",
                               comment.char="", na.strings=NULL, colClasses=c("character", rep("NULL",4L)))[[1L]]
r_DNPlist <- newpat_panel_sites(r_DNPlist, c("pos1", "pos2"), c("REF", "ALT"), reference_contigs)

update_peak()

cat("Samples analyzed:\n")
print(r_bamlist)
cat("\n")

# make .bed file for calling
bedfile <- as.data.frame(cbind(r_DNPlist$chr, r_DNPlist$pos1-2, r_DNPlist$pos2+1))
write.table(bedfile,file = "bedfile_for_mpileup.bed",row.names = F,col.names = F,quote=F,sep="\t")

# make a df to assign a unique label for each DNP, necessary if there are very close DNPs falling in the same read
make_ForUniqReads1 <- function(r_DNPlist) {
  df <- data.frame(
    pos_before = paste0(r_DNPlist$chr, ":", r_DNPlist$pos1 - 1),
    pos1       = paste0(r_DNPlist$chr, ":", r_DNPlist$pos1),
    pos2       = paste0(r_DNPlist$chr, ":", r_DNPlist$pos2),
    pos_after  = paste0(r_DNPlist$chr, ":", r_DNPlist$pos2 + 1),
    orig_idx   = seq_len(nrow(r_DNPlist)),
    stringsAsFactors = FALSE
  )
  return(df)
}

ForUniqReads1 <- make_ForUniqReads1(r_DNPlist)

df_int <- gather(data=ForUniqReads1,key="col", value="pos", 1:4)
ForUniqReads <- df_int[,c(3,1)]
colnames(ForUniqReads) <- c("df.chr","uniq")

make_RefAltDNP <- function(r_DNPlist) {
  RefAltDNP <- data.frame(
    POS = paste0(r_DNPlist$chr, ":", r_DNPlist$pos1, "|", r_DNPlist$chr, ":", r_DNPlist$pos2),
    ref = gsub('^(.{1})(.*)$', '\\1|\\2', r_DNPlist$REF),
    alt = gsub('^(.{1})(.*)$', '\\1|\\2', r_DNPlist$ALT),
    stringsAsFactors = FALSE
  )
  return(RefAltDNP)
}
RefAltDNP <- make_RefAltDNP(r_DNPlist)



# Scientific formulas stay below; this helper only indexes and bounds input.
source(Sys.getenv("NEWPAT_DNP_BLOCKS_HELPER", unset = "/opt/newpat/lib/newpat_scientific/dnp_blocks.R"))
newpat_progress <- function(...) invisible(NULL)
progress_helper <- Sys.getenv("NEWPAT_PROGRESS_R_HELPER")
if (nzchar(progress_helper)) {
  tryCatch(source(progress_helper), error = function(error) invisible(NULL))
}

cat("\nMaking mpileup...\n")
dnp_scratch <- Sys.getenv("NEWPAT_DNP_SCRATCH")
if (!nzchar(dnp_scratch)) {
  dir.create("work", showWarnings = FALSE)
  dnp_scratch <- tempfile("dnp-", tmpdir = "work")
}
dir.create(dnp_scratch, recursive = TRUE, showWarnings = FALSE)
dnp_scratch <- normalizePath(dnp_scratch, mustWork = TRUE)
pileup_path <- file.path(dnp_scratch, if (nrow(r_bamlist) > 1L) "pileups" else "mpileup.txt")
pileup_helper <- Sys.getenv("NEWPAT_DNP_PILEUP_HELPER", unset = "/opt/newpat/lib/newpat_scientific/dnp_pileup.py")
# samtools finishes before R starts its block workers. Give the helper the acquisition
# budget so independent pools cannot overbook the same container.
# Independent samples share this pool. A single sample may instead use
# chromosome tasks when the acquisition policy admits regional processing.
acquisition_budget <- newpat_dnp_acquisition_budget(r_DNPlist$chr, nrow(r_bamlist), newpat_cfg, reference)
acquisition_budget_path <- file.path("work", "dnp-acquisition-budget.json")
dir.create(dirname(acquisition_budget_path), recursive = TRUE, showWarnings = FALSE)
jsonlite::write_json(c(list(schema_version = 1L, interface = "newpat-parallel-v1"),
                       acquisition_budget), acquisition_budget_path,
                     auto_unbox = TRUE, pretty = TRUE, digits = NA, null = "null")
acquisition_started <- proc.time()[["elapsed"]]
transfers <- newpat_dnp_acquire(c(shQuote(pileup_helper),
  "--bamlist", shQuote(bamlist), "--bed", "bedfile_for_mpileup.bed",
  "--reference", shQuote(reference), "--output", shQuote(pileup_path),
  "--scratch-dir", shQuote(dnp_scratch), "--metadata", "work/dnp-pileup.json",
  "--budget", shQuote(acquisition_budget_path), if (nrow(r_bamlist) > 1L) "--per-sample"),
  nrow(r_bamlist), acquisition_budget$workers)
acquisition_seconds <- unname(proc.time()[["elapsed"]] - acquisition_started)
# Derive the same stable sample ID for BAM and CRAM input.
read_samplelist <- function(bamlist_file) {
  list0<-scan(bamlist_file,character(),quiet=T)
  list <- basename(list0)
  samplelist<-sub("\\.(bam|cram)$", "", list, ignore.case=TRUE)
  return(samplelist)
}
samplelist <- read_samplelist(bamlist)

separate_pileups <- length(samplelist) > 1L
pileup_paths <- if (separate_pileups) file.path(pileup_path, sprintf("sample-%04d.pileup", seq_along(samplelist))) else pileup_path
if (identical(Sys.getenv("NEWPAT_DNP_KEEP_PILEUP"), "1")) {
  if (separate_pileups) {
    retain_pileups <- function(paths, names) {
      stage <- tempfile(".keep-pileups-", tmpdir = ".")
      if (!dir.create(stage)) stop("Cannot stage retained pileups")
      on.exit(unlink(stage, recursive = TRUE))
      if (file.exists("pileups") || !all(file.copy(paths, file.path(stage, paste0(names, ".pileup")))) ||
          !file.rename(stage, "pileups")) stop("Cannot retain individual pileups")
    }
    retain_pileups(pileup_paths, samplelist)
  } else if (!file.copy(pileup_path, "mpileup.txt", overwrite = FALSE)) stop("Cannot retain test pileup")
}
cat("\nReading mpileup...\n")
newpat_progress("start", "pileup-index")
indexes <- lapply(seq_along(pileup_paths), function(i) newpat_dnp_index(pileup_paths[[i]], 1L, transfers[[i]]))
rm(transfers)
panel_keys <- c(paste(r_DNPlist$chr, r_DNPlist$pos1, sep=":"),
                paste(r_DNPlist$chr, r_DNPlist$pos2, sep=":"))
expected <- c(substr(r_DNPlist$REF, 1L, 1L), substr(r_DNPlist$REF, 2L, 2L))
for (index in indexes) {
  keys <- paste(index$chromosomes[index$chromosome], index$positions, sep=":")
  bases <- toupper(index$reference[match(panel_keys, keys)])
  mismatch <- which(!is.na(bases) & bases != toupper(expected))
  if (length(mismatch)) stop("DNP panel REF differs from pileup at ", panel_keys[mismatch[[1L]]])
}
plans <- lapply(indexes, newpat_dnp_plan, labels=ForUniqReads, ref_alt=RefAltDNP)
qname_rows <- setNames(vapply(indexes, `[[`, numeric(1), "repeated_qname_rows"), samplelist)
for (name in names(qname_rows)[qname_rows > 0]) {
  message("DNP warning [output.repeated_qname] ", name, ": ", qname_rows[[name]],
          " pileup row(s) repeat a read name at one position. Evaluating each window independently.")
}
index_metrics <- list(
  index_seconds = sum(vapply(indexes, `[[`, numeric(1), "elapsed_seconds")),
  index_stream_scans = sum(vapply(indexes, function(x) identical(x$reader, "stream"), logical(1))),
  index_block_scans = sum(vapply(indexes, function(x) identical(x$reader, "blocks"), logical(1))),
  index_rows = sum(vapply(indexes, `[[`, numeric(1), "rows")),
  index_bytes = sum(vapply(indexes, `[[`, numeric(1), "bytes")),
  column_classes = indexes[[1L]]$classes,
  block_loci_limit = plans[[1L]]$max_loci,
  block_raw_bytes_limit = max(vapply(plans, `[[`, numeric(1), "max_bytes")),
  requested_block_raw_bytes_limit = plans[[1L]]$requested_max_bytes,
  compatibility_reasons = I(unique(as.character(unlist(lapply(plans, `[[`, "compatibility_reasons"))))),
  unmatched_coordinate_rows = sum(vapply(plans, `[[`, numeric(1), "unmatched_rows")),
  repeated_qname_rows = sum(qname_rows),
  qname_rows_by_sample = as.list(qname_rows),
  memory_limit_scope = "raw input proxy; complete windows and legacy compatibility groups are never split or truncated"
)
newpat_dnp_write_metrics("work/dnp-blocks.json", c(index_metrics, list(
  schema_version = 1L, status = "started", acquisition_seconds = acquisition_seconds)))
newpat_progress("end", "pileup-index", outcome = "succeeded")
final_merged_data <- NULL

update_peak()

prepare_individual <- function(i) {
  force(i)
  cat(paste0("\nProcessing sample: ", i, "\n"))

  start_ind_time <- Sys.time()
  start_ind_mem <- get_memory_usage_mb()
  peak_ind_mem <- start_ind_mem

  update_peak_ind <- function() {
    current_mem <- get_memory_usage_mb()
    if (current_mem > peak_ind_mem) {
      peak_ind_mem <<- current_mem  # use <<- to update the enclosing function's variable
    }
  }

  newpat_progress("start", "dnp-processing", sample_ids = i)
  final_df_elab <- function(dataframe_final2, df_grouped, dfIND_summary) {
    FINAL_df <- merge(dataframe_final2, df_grouped, by.x = "DNPs", by.y = "chr1", all = TRUE)

    FINAL_df2 <- separate(FINAL_df, col = "DNPs", into = c("pos1", "pos2"), sep = "\\|")
    FINAL_df3 <- separate(FINAL_df2, col = "pos1", into = c("chr", "pos1"), sep = "\\:")
    FINAL_df4 <- separate(FINAL_df3, col = "pos2", into = c("chr", "pos2"), sep = "\\:")

    final <- FINAL_df4[, c(2, 1, 3:ncol(FINAL_df4))]

    final$Reference <- gsub('\\|', '', final$Reference)
    final$Alternative <- gsub('\\|', '', final$Alternative)
    final$combined_bases <- gsub('\\|', '', final$combined_bases)

    final$.newpat_sort_key <- FINAL_df$DNPs
    final <- final %>%
      mutate(pos1 = as.numeric(pos1),
             pos2 = as.numeric(pos2)) %>%
      left_join(dfIND_summary, by = c("chr", "pos1", "pos2"))

    final <- final %>%
      relocate(indel_reads, indel_ratio, .after = total_count)
    sort_keys <- final$.newpat_sort_key
    final$.newpat_sort_key <- NULL

      colnames(final) <- c("chr", "pos1", "pos2",
                          "REF", "ALT", "N_REF",
                          "N_ALT", "N_Other",
                          "GL0", "GL1", "GL2", "GT",
                          "combined_bases",
                          "combined_counts", "total_count", "reads_discarded_for_indels", "ratio_reads_discarded_for_indels")

    indiv_final <- final[, c("chr", "pos1", "pos2", "REF", "ALT", "GT")]

    update_peak_ind()

    # final memory check in case the peak occurred at the end of the function
    final_mem <- get_memory_usage_mb()
    if (final_mem > peak_ind_mem) {
     peak_ind_mem <- final_mem
    }

    return(list(indiv_final = indiv_final, final = final, peak_mem = peak_ind_mem,
                sort_keys = sort_keys))

  }


  compute_block <- function(indiv_df, ForUniqReads, RefAltDNP) {
  # A zero-depth row has three placeholders, not an anonymous deletion.
  if (anyNA(indiv_df$V4) || any(indiv_df$V4 < 0L)) stop("Invalid DNP pileup depth")
  if (any(indiv_df$V4 == 0L)) indiv_df <- indiv_df[indiv_df$V4 > 0L, , drop = FALSE]
  empty_block <- function(events = NULL) {
    # An uncovered block still occurs in the whole-sample final merge. Supply
    # its missing counts/likelihoods to the unchanged final formatter.
    missing <- data.frame(
      DNPs = RefAltDNP$POS, Reference = RefAltDNP$ref, Alternative = RefAltDNP$alt,
      N_Reference = 0, N_Alternative = 0, N_Altro = 0,
      GL0 = 0, GL1 = 0, GL2 = 0, GT = NA, stringsAsFactors = FALSE)
    grouped <- data.frame(chr1 = character(), combined_bases = character(),
                          combined_counts = character(), total_count = integer())
    indels <- data.frame(chr = character(), pos1 = numeric(), pos2 = numeric(),
                         indel_reads = integer(), indel_ratio = numeric())
    result <- final_df_elab(missing, grouped, indels)
    result$has_likelihoods <- FALSE
    result$covered <- FALSE
    result$identity <- events
    return(result)
  }
  if (!nrow(indiv_df)) return(empty_block())
  update_peak_ind()

  # substitute . and , with reference base
  indiv_df$V5 <- mapply(function(v3, v5) gsub("[.,]", v3, v5), indiv_df$V3, indiv_df$V5)

  indiv_df$chr <- paste(indiv_df$V1, indiv_df$V2, sep = ":")

  df2 <- data.frame(df.chr = indiv_df$chr, df.V5 = indiv_df$V5, df.V7 = indiv_df$V7, df.qual = indiv_df$V6)
  depth <- indiv_df$V4
  rm(indiv_df)

  # substitution of characters to modify the df
  clean_df <- function(df2) {
    df2$df.V5 <- gsub("\\*", "@", df2$df.V5)
    df2$df.V5 <- gsub("[actgACTG]([+-]\\d+)+", "@", df2$df.V5)
    return(df2)
  }

  df2 <- clean_df(df2)

  update_peak_ind()

  # Fail closed on a malformed row. Recycling a single value would create
  # observations or attach bases to the wrong read before the identity check.
  fields <- df2[, c("df.V5", "df.V7", "df.qual")]
  if (anyNA(fields) ||
      any(vapply(fields, function(x) any(grepl("[[:space:]]", x)), logical(1))) ||
      any(grepl("(^,|,$|,,)", df2$df.V7)))
    stop("Invalid DNP pileup bases, QNAMEs or qualities")
  bases <- strsplit(as.character(df2$df.V5), "", fixed = TRUE)
  reads <- strsplit(as.character(df2$df.V7), ",", fixed = TRUE)
  qualities <- strsplit(as.character(df2$df.qual), "", fixed = TRUE)
  counts <- lengths(bases)
  if (any(counts < 1L | counts != lengths(reads) | counts != lengths(qualities)))
    stop("DNP pileup counts differ across observation fields")
  df4.1 <- tibble(
    df.V7 = unlist(reads, use.names = FALSE),
    df.chr = rep(df2$df.chr, counts),
    df.V5 = unlist(bases, use.names = FALSE),
    df.qual = unlist(qualities, use.names = FALSE)
  )
  rm(df2, fields, bases, qualities)
  update_peak_ind()

  # get unique label for each DNP
  # The index has already tested within-row uniqueness for this sample.
  # A missing name is checked separately, including on rows with depth one.
  if (any(counts != depth)) stop("DNP pileup depth differs from observations")
  repeated <- if (qname_rows[[i]] > 0L) newpat_repeated_names(reads) else character()
  rm(reads, counts, depth)
  df5 <- inner_join(df4.1, ForUniqReads, by = "df.chr", relationship = "many-to-many")
  rm(df4.1)
  resolved <- newpat_resolve_identity(df5, ForUniqReads, 4L, repeated)
  identity_events <- resolved$events
  df5 <- resolved$rows
  rm(resolved)
  if (!nrow(df5)) return(empty_block(identity_events))
  df6 <- transmute(df5, readUniq = paste(df.V7, uniq, sep = "_"), df.chr, df.V5, df.qual)
  rm(df5)

  # convert ASCII pred score to number
  # A single lookup replaces one R callback per observation for SAM quality
  # characters. Keep the original conversion for nonstandard direct R input.
  quality_codes <- match(df6$df.qual, intToUtf8(33:126, multiple = TRUE))
  if (is.character(df6$df.qual) && length(quality_codes) > 0L && !anyNA(quality_codes)) {
    quality_names <- if (is.null(names(df6$df.qual))) df6$df.qual else names(df6$df.qual)
    df6$df.qual <- setNames(quality_codes - 1, quality_names)
    rm(quality_names)
  } else {
    df6$df.qual <- sapply(df6$df.qual, function(x) as.integer(charToRaw(x)) - 33)
  }
  rm(quality_codes)


  # group by new read label
  DF <- df6 %>%
    group_by(readUniq) %>%
    summarise(
      chr = paste(df.chr, collapse = "|"),
      pos = paste(df.V5, collapse = "|"),
      qual = paste(df.qual, collapse = "|"),
      .groups = "drop"
    )
  # The original merges return a data.frame sorted using the current locale.
  DF <- as.data.frame(DF)
  names(DF)[1] <- "ID_DNP"
  DF <- DF[order(DF$ID_DNP), , drop = FALSE]
  rownames(DF) <- NULL
  rm(df6)

  # substitute characters strand specific characters (unecessary) with only uppercase letters
  UppLowSub <- function(DF) {
    DF$pos <- chartr("gact,", "GACT.", DF$pos)
    return(DF)
  }

  DF <- UppLowSub(DF)



  # count INDEL reads and their ratio over total reads per DNP
  compute_indel_summary <- function(DF) {
    DF_with_INDEL <- DF[nchar(DF$pos) > 6, ]

    DF_INDEL <- DF_with_INDEL %>%
      mutate(
        pos2 = substr(pos, 3, 5)
      ) %>%
      select(-pos)

    dfIND_count <- DF_INDEL %>%
      group_by(chr, pos2) %>%
      summarise(n = n(), .groups = "drop")

    dfIND_count$chr <- str_extract(dfIND_count$chr, "\\|.*\\|")
    dfIND_count$chr <- substr(dfIND_count$chr, 2, nchar(dfIND_count$chr) - 1)

    dfIND_count <- dfIND_count %>%
      mutate(is_indel = grepl("@", pos2))

    dfIND_summary <- dfIND_count %>%
      group_by(chr) %>%
      summarise(
        total_reads = sum(n),
        indel_reads = sum(n[is_indel]),
        indel_ratio = indel_reads / total_reads,
        .groups = "drop"
      )

    dfIND_summary <- dfIND_summary %>%
      rename(chr_full = chr) %>%
      separate(chr_full, into = c("part1", "part2"), sep = "\\|") %>%
      separate(part1, into = c("chr", "pos1"), sep = ":") %>%
      separate(part2, into = c("chr2", "pos2"), sep = ":") %>%
      select(-chr2) %>%
      mutate(
        pos1 = as.numeric(pos1),
        pos2 = as.numeric(pos2)
      )

    dfIND_summary_min <- dfIND_summary %>%
      select(chr, pos1, pos2, indel_reads, indel_ratio)

    return(dfIND_summary_min)
  }


  dfIND_summary <- compute_indel_summary(DF)



  # eliminate reads with "@", indicating reads with INDELs
  DFnoINDEL <- DF %>%
    filter(!grepl("@", pos, fixed = TRUE))
  rm(DF)

  # keep only micro haplotype
  righe_modificate <- DFnoINDEL[nchar(DFnoINDEL$pos)>6,]
  rm(DFnoINDEL)

  # Coordinates and quality patterns recur across reads. Extract each distinct
  # pattern once; preserve the original strsplit handling of short/empty values
  # and the names produced by sapply on character vectors.
  extract_middle_pair <- function(values) {
    extract <- function(x) {
      parts <- strsplit(x, "\\|")[[1]]
      paste(parts[2:3], collapse = "|")
    }
    if (!length(values)) return(character())
    patterns <- unique(values)
    pairs <- vapply(patterns, extract, character(1), USE.NAMES = FALSE)
    result <- pairs[match(values, patterns)]
    names(result) <- if (is.null(names(values))) values else names(values)
    return(result)
  }

  # Retain only the three columns used downstream, avoiding a wider copy of all
  # per-read data merely to select these columns immediately afterwards.
  good_reads <- righe_modificate[, c("chr", "pos", "qual"), drop = FALSE]
  names(good_reads) <- c("chr1", "pos2", "qual1")
  good_reads <- good_reads %>%
    mutate(chr1 = extract_middle_pair(chr1),
           pos2 = substr(pos2, 3, 5),
           qual1 = extract_middle_pair(qual1))
  rm(righe_modificate)

  # Compute each distinct pair once with the original mean(), including its
  # missing-value behavior, then restore the exact per-read order.
  quality_pairs <- unique(good_reads$qual1)
  pair_means <- sapply(quality_pairs, function(x) {
    values <- as.numeric(strsplit(x, "\\|")[[1]])
    mean(values)
  })
  mean_quality <- pair_means[match(good_reads$qual1, quality_pairs)]
  if (length(good_reads$qual1)) {
    names(mean_quality) <- if (is.null(names(good_reads$qual1))) {
      good_reads$qual1
    } else {
      names(good_reads$qual1)
    }
  }
  good_reads <- good_reads %>% mutate(mean_quality = mean_quality)
  rm(quality_pairs, pair_means, mean_quality)


  # for full* dataset final
  group_reads <- function(good_reads) {
    df_count <- good_reads %>%
      group_by(chr1, pos2) %>%
      summarise(n = n(), .groups = 'drop')

    df_grouped <- df_count %>%
      group_by(chr1) %>%
      summarise(
        combined_bases = paste(unique(pos2), collapse = "-"),
        combined_counts = paste(n, collapse = "-"),
        total_count = sum(n),
        .groups = 'drop'
      )

    return(df_grouped)
  }

  df_grouped <- group_reads(good_reads)

  # merge with ref alt data
  data_info <- merge(good_reads, RefAltDNP, by.x = "chr1", by.y = "POS")
  rm(good_reads)

  # create df for other (error) alleles
  make_df_other <- function(data_info) {
    altro_dt <- subset(data_info, pos2 != ref & pos2 != alt)

    altro_dt_grouped <- altro_dt %>%
      group_by(chr1, pos2) %>%
      summarise(n = n(), .groups = 'drop')

    altro_dt2 <- data.frame(DNPs = altro_dt_grouped$chr1, n = altro_dt_grouped$n)

    altro_dt3 <- altro_dt2 %>%
      group_by(DNPs) %>%
      summarise(n_altro = sum(n), .groups = 'drop')

    return(altro_dt3)
  }

  altro_dt3 <- make_df_other(data_info)


  # create df only for alleles ref or alt
  ref_alt_dt <- subset(data_info, pos2 == ref | pos2 == alt)


  # likelihood function
  computeGL_dinuc_safe <- function(haps, Qavg, ref_hap, ploidy = 2) {
    n <- length(haps)
    if (length(Qavg) != n) stop("haps e Qavg need to be of the same length")

    # eps_j for every read
    eps   <- 10^(-Qavg/10)
    isRef <- (haps == ref_hap)

    logL <- numeric(ploidy + 1)
    names(logL) <- 0:ploidy

    for (g in 0:ploidy) {
      # P(obs|g) for read
      p_ref <- (ploidy - g)/ploidy * (1 - eps) + (g)/ploidy * eps
      p_alt <- (ploidy - g)/ploidy * eps       + (g)/ploidy * (1 - eps)
      pj    <- ifelse(isRef, p_ref, p_alt)
      logL[as.character(g)] <- sum(log(pj))
    }
    logL
  }

  positions <- unique(ref_alt_dt$chr1)
  out <- vector("list", length(positions))
  # Build row indices once, preserving both locus and within-locus read order.
  # Retain the native logical-subset behavior for missing keys in direct R input.
  position_rows <- if (anyNA(ref_alt_dt$chr1)) {
    NULL
  } else {
    split(seq_len(nrow(ref_alt_dt)), match(ref_alt_dt$chr1, positions))
  }

  for (k in seq_along(positions)) {
    pos <- positions[k]
    sub <- if (is.null(position_rows)) {
      ref_alt_dt[ref_alt_dt$chr1 == pos, ]
    } else {
      ref_alt_dt[position_rows[[k]], , drop = FALSE]
    }

    haps <- gsub("\\|", "", sub$pos2)
    Qavg <- sub$mean_quality

    ref_hap <- gsub("\\|", "", sub$ref[1])
    alt_hap <- gsub("\\|", "", sub$alt[1])

    logL <- computeGL_dinuc_safe(haps, Qavg, ref_hap, ploidy = 2)

    gt   <- c("0/0","0/1","1/1")[which.max(logL)]

    out[[k]] <- data.frame(
      chr_pos = pos,
      ref_hap = ref_hap,
      alt_hap = alt_hap,
      GL0     = logL["0"],
      GL1     = logL["1"],
      GL2     = logL["2"],
      GT      = gt,
      stringsAsFactors = FALSE
    )
  }

  res <- do.call(rbind, out)
  rm(ref_alt_dt, position_rows)

  update_peak_ind()




  # create df for reference alleles
  make_df_ref <- function(data_info) {
    ref_dt <- subset(data_info, pos2 == ref)

    ref_dt_grouped <- ref_dt %>%
      group_by(chr1, pos2, ref, alt) %>%
      summarise(n = n(), .groups = 'drop')

    colnames(ref_dt_grouped) <- c("DNPs", "geno", "ref", "alt", "n_ref")

    return(ref_dt_grouped)
  }

  ref_dt_grouped <- make_df_ref(data_info)


  make_df_alt <- function(data_info) {
    alt_dt <- subset(data_info, pos2 == alt)

    alt_dt_grouped <- alt_dt %>%
      group_by(chr1, pos2, ref, alt) %>%
      summarise(n = n(), .groups = 'drop')

    colnames(alt_dt_grouped) <- c("DNPs", "geno", "ref", "alt", "n_alt")

    return(alt_dt_grouped)
  }

  alt_dt_grouped <- make_df_alt(data_info)
  rm(data_info)


  merge_3_dfs <- function(ref_dt_grouped, alt_dt_grouped, altro_dt3, RefAltDNP, res) {
    # A complete block can lack retained ref/alt reads although other blocks
    # have them. Preserve the whole-sample merge's empty likelihood schema.
    if (is.null(res)) res <- data.frame(
      chr_pos = character(), ref_hap = character(), alt_hap = character(),
      GL0 = numeric(), GL1 = numeric(), GL2 = numeric(), GT = character(),
      stringsAsFactors = FALSE)
    merged1 <- merge(ref_dt_grouped, alt_dt_grouped, by = "DNPs", all = TRUE)
    merged2 <- merge(merged1, altro_dt3, by = "DNPs", all = TRUE)
    merged3 <- merge(merged2, RefAltDNP, by.x = "DNPs", by.y = "POS", all = TRUE)
    merged4 <- merge(merged3, res, by.x = "DNPs", by.y = "chr_pos", all = TRUE)
    return(merged4)
  }

  merged4 <- merge_3_dfs(ref_dt_grouped, alt_dt_grouped, altro_dt3, RefAltDNP, res)

  # substitute NA with 0
  merged4[is.na(merged4)] <- 0

  dataframe_final <- merged4[, c(1, 11, 12, 5,9,10, 15,16,17,18)]
  colnames(dataframe_final) <- c("DNPs", "Reference", "Alternative",
                                 "N_Reference", "N_Alternative", "N_Altro",
                                 "GL0", "GL1", "GL2", "GT")

  # Mark GT as NA when Other reaches the configured fraction of all reads.
  dataframe_final2 <- dataframe_final %>%
    mutate(GT=ifelse(N_Altro/(N_Altro+N_Reference+N_Alternative) >= newpat_cfg$other_fraction_max, NA, GT))

  result <- final_df_elab(dataframe_final2, df_grouped, dfIND_summary)
  result$has_likelihoods <- !is.null(res) && nrow(res) > 0L
  result$covered <- TRUE
  result$identity <- identity_events
  result
  }

  finish_individual <- function(processed) {
  block_results <- processed$results
  block_metrics <- processed$metrics
  block_workers <- processed$workers
  observed_block_workers <- processed$observed_workers
  processing_seconds <- processed$elapsed_seconds
  peak_ind_mem <<- max(peak_ind_mem,
                       vapply(block_results, function(value) value$peak_mem, numeric(1)))
  rm(processed)
  # Distinguish a sample with zero coverage from a covered sample for which
  # the likelihood calculation failed to yield any usable allele.
  if (any(vapply(block_results, function(value) value$covered, logical(1))) &&
      !any(vapply(block_results, function(value) value$has_likelihoods, logical(1)))) {
    stop("DNP sample has no retained reference/alternative likelihoods")
  }
  events <- bind_rows(lapply(block_results, function(block) block$identity))
  if (nrow(events)) events <- mutate(events, sample = i, .before = 1L)
  final <- newpat_dnp_combine(block_results)
  indiv_final <- final[, c("chr", "pos1", "pos2", "REF", "ALT", "GT")]
  rm(block_results)
  colnames(indiv_final)[6] <- paste0("GT_", i)
  newpat_progress("end", "dnp-processing", sample_ids = i, outcome = "succeeded")
  newpat_progress("start", "plots", sample_ids = i)


  final_formatted <- newpat_portable_counts(format_df_decimals(final), events)
  write.table(final_formatted, file.path(output, "individual_outputs", paste0("full_output_", i, ".txt")), sep = "\t", row.names = FALSE, quote = FALSE)


  indiv_plot_dir <- file.path(output, "plots", i)
  dir.create(indiv_plot_dir, showWarnings = FALSE, recursive = TRUE)


  newpat_sample_plots(final, indiv_plot_dir, i, locus_kind = "DNP")

  end_ind_time <- Sys.time()
  end_ind_mem <- get_memory_usage_mb()

  ind_mem_delta <- end_ind_mem - start_ind_mem
  ind_exec_time <- round(difftime(end_ind_time, start_ind_time, units = "secs"), 2)

  cat(paste0("\n>>> Summary for ", i, ":\n"))
  cat(paste0("Execution Time (seconds): ", ind_exec_time, "\n"))
  cat(paste0("Maximum observed R-process RSS (MiB): ", peak_ind_mem, "\n"))
  newpat_progress("end", "plots", sample_ids = i, outcome = "succeeded")
  return(list(indiv_final = indiv_final, final = final, peak_mem = peak_ind_mem,
              identity = events, block_metrics = block_metrics, block_workers = block_workers,
              observed_block_workers = observed_block_workers,
              processing_seconds = processing_seconds))
  }
  list(compute = compute_block, finish = finish_individual)
}

update_peak()

processors <- lapply(samplelist, prepare_individual)
processed_samples <- newpat_dnp_process_samples(indexes, plans, ForUniqReads,
  RefAltDNP, lapply(processors, function(processor) processor$compute), per_sample = TRUE,
  progress = function(sample_number, completed, total) {
    newpat_progress("progress", "dnp-processing", sample_ids = samplelist[[sample_number]],
                   completed = completed, total = total, unit = "loci")
  })
ncores <- processed_samples$workers
observed_workers <- processed_samples$observed_workers
observed_sample_workers <- processed_samples$observed_samples
processing_seconds <- processed_samples$elapsed_seconds
processing_tasks <- processed_samples$task_count
processing_totals <- processed_samples$totals
processing_memory_mib <- processed_samples$memory_mib
cat(paste0("\nDNP shared sample/block pool: ", ncores, " worker(s), ",
           processing_tasks, " task(s) across ", length(samplelist), " sample(s)\n"))
results <- vector("list", length(samplelist))
for (number in seq_along(samplelist)) {
  results[[number]] <- processors[[number]]$finish(processed_samples$samples[[number]])
  # Scientific tables are retained for the final merge; release intermediate
  # block objects before formatting and plotting the following sample.
  processed_samples$samples[number] <- list(NULL)
}
rm(processed_samples, processors)
newpat_write_identity(bind_rows(lapply(results, function(result) result$identity)), output)


# combine GT columns from all individuals into a single dataframe
final_merged_data <- Reduce(function(x, y) merge(x, y,
                                                 by = c("chr", "pos1", "pos2", "REF", "ALT"),
                                                 all = TRUE),
                            lapply(results, function(res) res$indiv_final))

# These are discrete observations of individual R-process RSS, not the peak
# concurrent memory of all workers. The container observer records that measure.
all_peak_mems <- sapply(results, function(x) x$peak_mem)
global_peak <- max(all_peak_mems, na.rm = TRUE)
mean_peak <- round(mean(all_peak_mems, na.rm = TRUE), 2)


# format numeric columns before saving output table (simil-VCF)
final_merged_data_formatted <- format_df_decimals(final_merged_data)
write.table(final_merged_data_formatted,
            file.path(output, "summary", paste0(output, "_AllGenotypes.txt")),
            sep = "\t", row.names = FALSE, quote = FALSE)


# Print observed per-process memory and time without implying a container peak.
end_time <- Sys.time()
total_time <- round(difftime(end_time, start_time, units = "mins"), 2)
cat(paste0("\nTotal execution time: ", total_time, " minutes\n"))
cat(paste0("Maximum observed R-process RSS (MiB): ", global_peak, "\n"))
cat(paste0("Average per-sample maximum observed R-process RSS (MiB): ", mean_peak, "\n"))
cat("Per-process RSS observations are not the combined memory peak; see the container performance diagnostics.\n")
cat(paste0("Number of individuals processed: ", length(samplelist), "\n"))



# Plot only copies of the final genotype table; retain every scientific row.
newpat_genotype_summary(final_merged_data, file.path(output, "summary"), locus_kind = "DNP")

newpat_dnp_write_metrics("work/dnp-blocks.json", c(processing_totals, index_metrics, list(
  schema_version = 1L, status = "succeeded", acquisition_seconds = acquisition_seconds,
  scheduling_strategy = "global-sample-blocks",
  worker_scope = "one shared pool across all samples and blocks; no nested pools",
  workers = ncores, observed_workers = observed_workers, task_count = processing_tasks,
  processing_seconds = processing_seconds,
  sample_processing_seconds_scope = "first block start to last block finish; sample intervals may overlap",
  sample_workers = observed_sample_workers,
  block_workers = max(vapply(results, function(result) result$observed_block_workers, integer(1))),
  estimated_worker_memory_mib = processing_memory_mib,
  samples = setNames(lapply(results, function(result) list(
    processing_seconds = result$processing_seconds, block_workers = result$block_workers,
    observed_block_workers = result$observed_block_workers, blocks = result$block_metrics)), samplelist),
  elapsed_seconds_including_acquisition_and_index = as.numeric(difftime(Sys.time(), start_time, units = "secs"))
)))

# remove now useless files; the retained test copy is separate from scratch.
unlink(pileup_path, recursive = separate_pileups)
unlink("bedfile_for_mpileup.bed")

cat("\nAll done!\n")
