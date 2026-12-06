"""Host file identity and compatibility exports for scientific input validation."""

from pathlib import Path

from newpat_scientific.files import (
    CONTAMINATION_COLUMNS, DNP_OUTPUT_COLUMNS, require_columns,
    require_contamination_input, require_directory, require_file, require_sidecar,
    require_snp_pileup, tabular_header,
)

__all__ = [
    "CONTAMINATION_COLUMNS", "DNP_OUTPUT_COLUMNS", "FileIdentities", "require_columns",
    "require_contamination_input", "require_directory", "require_file",
    "require_sidecar", "require_snp_pileup", "tabular_header",
]


class FileIdentities:
    def __init__(self):
        self._fallback_paths: list[Path] = []

    def key(self, path: Path) -> tuple[int, int] | int:
        """Follow links, like samefile. Keep its comparison on less capable filesystems."""
        info = path.stat()
        if (info.st_dev or 0) > 0 and (info.st_ino or 0) > 0:
            return info.st_dev, info.st_ino
        for number, previous in enumerate(self._fallback_paths):
            if path.samefile(previous):
                return number
        self._fallback_paths.append(path)
        return len(self._fallback_paths) - 1
