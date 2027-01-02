# The DNP comparison ends with the production row map ready to plan blocks.
args <- commandArgs(TRUE)
source(args[[1L]])
newpat_dnp_index_library <- args[[2L]]
helper <- args[[3L]]
fixture <- args[[4L]]
tools <- args[[5L]]
callers <- args[[6L]]
mode <- args[[7L]]
destination <- args[[8L]]
Sys.unsetenv("NEWPAT_DNP_STREAM_INDEX")
started <- proc.time()[["elapsed"]]
transfer <- newpat_dnp_acquire(shQuote(c(helper, fixture, tools, callers, mode, destination)), 1L, 4L)
index <- newpat_dnp_index(file.path(destination, "dnp.pileup"), 1L, transfer[[1L]])
elapsed <- proc.time()[["elapsed"]] - started
# Emit only aggregate measurements. Keep coordinates and identifiers in memory.
cat(jsonlite::toJSON(list(reader = index$reader, rows = index$rows, bytes = index$bytes,
                         repeated = index$repeated_qname_rows, through_map = elapsed),
                     auto_unbox = TRUE, digits = NA))
