# Test only the positions that repeat a name. The DNP index already certifies
# samples without any repeated row. '*' still needs an independent check.
newpat_repeated_names <- function(parts) {
  repeated <- which(vapply(parts, anyDuplicated, integer(1)) > 0L)
  if (!length(repeated)) return(character())
  unique(unlist(lapply(parts[repeated], function(x) x[duplicated(x)]), use.names = FALSE))
}

# The caller has expanded each positive-depth observation into every panel
# window that owns it. Never remove a name at raw-coordinate or sample scope.
# 'uniq' is local to this invocation, and includes the two flanks in both callers.
newpat_resolve_identity <- function(rows, labels, width, repeated) {
  if (!length(repeated) && !any(rows$df.V7 == "*")) return(list(rows = rows))

  # One row per distinct coordinate of a name in a particular window. Count
  # support before any indel filtering: even a deletion can affect the denominator.
  # Limit grouping to suspect names. A repeat in another window cannot
  # trigger exclusion here unless it also occurs twice at one of our positions.
  support <- rows %>%
    filter(df.V7 %in% c(repeated, "*")) %>%
    count(uniq, df.V7, df.chr, name = "copies") %>%
    group_by(uniq, df.V7) %>%
    mutate(positions = n()) %>%
    ungroup() %>%
    filter(copies > 1L | df.V7 == "*")
  if (!nrow(support)) return(list(rows = rows))

  # A repeated name with a gap cannot possibly span the required window.
  # '*' at positive depth is never a usable identifier, even once per row.
  decisions <- support %>%
    mutate(reason = if_else(df.V7 == "*", "missing_qname", "repeated_qname"),
           action = if_else(df.V7 == "*" | positions == width,
                            "exclude_marker", "exclude_group"))
  unavailable <- unique(decisions$uniq[decisions$action == "exclude_marker"])
  incomplete <- decisions %>%
    filter(action == "exclude_group", !uniq %in% unavailable) %>%
    distinct(uniq, df.V7)
  if (length(unavailable)) rows <- rows[!rows$uniq %in% unavailable, , drop = FALSE]
  if (nrow(incomplete)) rows <- anti_join(rows, incomplete, by = c("uniq", "df.V7"))

  # Report the actual offending positions, never the names or internal block IDs.
  sites <- labels %>%
    filter(uniq %in% decisions$uniq) %>%
    group_by(uniq) %>%
    summarise(pos1 = min(as.integer(sub("^.*:", "", df.chr))) + 1L, .groups = "drop")
  events <- decisions %>%
    left_join(sites, by = "uniq") %>%
    transmute(chr = sub(":[0-9]+$", "", df.chr), pos1,
              pos2 = pos1 + (width - 3L), position = as.integer(sub("^.*:", "", df.chr)),
              reason, action) %>%
    distinct()
  list(rows = rows, events = events)
}

newpat_write_identity <- function(events, directory) {
  if (!nrow(events)) return(invisible(NULL))
  events <- arrange(events, sample, chr, pos1, pos2, position, reason, action)
  write.table(events, file.path(directory, "read_identity.tsv"),
              sep = "\t", quote = FALSE, row.names = FALSE)
}

# An exported count table must carry the decision without a neighbouring file.
# Leave unaffected samples and all in-memory scientific calculations unchanged.
newpat_portable_counts <- function(counts, events) {
  if (is.null(events) || !nrow(events)) return(counts)
  ordered <- arrange(events, position, reason, action)
  codes <- paste(as.integer(ordered$position), ordered$reason, ordered$action, sep = ":")
  by_site <- split(codes, paste(ordered$chr, as.integer(ordered$pos1), sep = ":"))
  position <- if ("pos1" %in% names(counts)) counts$pos1 else counts$pos
  site <- match(names(by_site), paste(counts$chr, as.integer(position), sep = ":"))
  if (anyNA(site)) stop("Read identity decision outside the count table")
  counts$read_identity <- NA_character_
  counts$read_identity[site] <- vapply(by_site, paste, collapse = "|", FUN.VALUE = character(1))
  counts
}
