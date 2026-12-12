# Strict R-value comparison: numeric values, types, attributes and row order.
args <- commandArgs(trailingOnly = TRUE)
stopifnot(length(args) >= 2)
reference <- readRDS(args[1])
candidate <- readRDS(args[2])
if (length(args) > 2L) {
  # The joint oracle supplies the combined GT matrix in the original sample order.
  # Each unchanged single-BAM run supplies the entire per-sample table, including
  # its unrounded likelihoods and indel statistics at loci covered by other samples.
  singles <- lapply(args[-c(1L, 2L)], readRDS)
  stopifnot(length(reference$samples) == length(singles), length(candidate$samples) == length(singles))
  for (i in seq_along(singles)) {
    stopifnot(length(singles[[i]]$samples) == 1L)
    observed <- singles[[i]]$samples[[1L]]
    stopifnot(identical(observed$genotypes, reference$samples[[i]]$genotypes))
    reference$samples[[i]] <- observed
  }
}
if (!identical(reference, candidate)) {
  print(all.equal(reference, candidate, tolerance = 0, check.attributes = TRUE))
  stop("Unrounded scientific R values differ from the pinned module reference")
}
cat("PASS: exact unrounded R values, types, attributes and ordering.\n")
