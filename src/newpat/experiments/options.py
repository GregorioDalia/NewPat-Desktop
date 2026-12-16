"""Execution policy shared by the CLI and guided client."""

from __future__ import annotations

from dataclasses import asdict, dataclass

from newpat.errors import ValidationError

# Docker Engine stores byte counts in int64. Its Linux CFS conversion
# multiplies the nanocpu quota by the 100,000 µs period before dividing.
_INT64_MAX = (1 << 63) - 1
MAX_CPUS = (_INT64_MAX // 100_000) / 1_000_000_000
MIN_MEMORY_MIB = 128
MAX_MEMORY_MIB = _INT64_MAX // (1 << 20)
MAX_WORKERS = (1 << 31) - 1  # Worker counts cross the R integer interface.


class ExecutionOptionError(ValidationError):
    """Identify the invalid field independently of the CLI diagnostic."""

    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.code = "execution." + field


@dataclass(frozen=True)
class ExecutionOptions:
    input_hashes: str = "auto"
    cpus: float | None = None
    memory_mb: int | None = None
    pids_limit: int | None = None
    performance_diagnostics: bool = False
    execution_mode: str = "auto"
    max_workers: int | None = None
    dnp_block_mib: int = 32
    dnp_block_loci: int = 64
    dnp_pileup_workers: int | None = None
    dnp_r_workers: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.execution_mode, str) or self.execution_mode not in {"auto", "serial"}:
            raise ExecutionOptionError(
                "execution_mode", "La modalita' di esecuzione deve essere auto oppure serial."
            )
        for name in ("max_workers", "dnp_pileup_workers", "dnp_r_workers"):
            workers = getattr(self, name)
            if workers is not None and (type(workers) is not int or not 1 <= workers <= MAX_WORKERS):
                raise ExecutionOptionError(
                    name,
                    f"{name}: il massimo di processi di calcolo deve essere un intero fra 1 e {MAX_WORKERS}.",
                )
        if type(self.dnp_block_mib) is not int or not 1 <= self.dnp_block_mib <= 4096:
            raise ExecutionOptionError(
                "dnp_block_mib",
                "La dimensione dei blocchi DNP deve essere un intero fra 1 e 4096 MiB.",
            )
        if type(self.dnp_block_loci) is not int or not 1 <= self.dnp_block_loci <= 1_000_000:
            raise ExecutionOptionError(
                "dnp_block_loci",
                "Il massimo di loci per blocco DNP deve essere un intero fra 1 e 1000000.",
            )
        if type(self.performance_diagnostics) is not bool:
            raise ExecutionOptionError(
                "performance_diagnostics",
                "La diagnostica delle prestazioni deve essere attiva o disattiva.",
            )
        if not isinstance(self.input_hashes, str) or self.input_hashes not in {"auto", "full"}:
            raise ExecutionOptionError(
                "input_hashes", "La provenienza degli input deve essere auto oppure full."
            )
        if self.cpus is not None and (
            type(self.cpus) not in (int, float) or not 1e-9 <= self.cpus <= MAX_CPUS
        ):
            raise ExecutionOptionError(
                "cpus", f"Il limite CPU deve essere compreso fra 0.000000001 e {MAX_CPUS}."
            )
        if self.memory_mb is not None and (
            type(self.memory_mb) is not int or not MIN_MEMORY_MIB <= self.memory_mb <= MAX_MEMORY_MIB
        ):
            raise ExecutionOptionError(
                "memory_mb",
                f"Il limite memoria deve essere un intero fra {MIN_MEMORY_MIB} e {MAX_MEMORY_MIB} MiB.",
            )
        if self.pids_limit is not None and (
            type(self.pids_limit) is not int or not 16 <= self.pids_limit <= 1_048_576
        ):
            raise ExecutionOptionError(
                "pids_limit", "Il limite processi deve essere un intero fra 16 e 1048576."
            )

    def as_dict(self) -> dict:
        return asdict(self)

    def compose_limits(self) -> dict:
        limits = {}
        if self.cpus is not None:
            limits["cpus"] = self.cpus
        if self.memory_mb is not None:
            limits["mem_limit"] = self.memory_mb * 1024 * 1024
            # Avoid an implicit additional swap allowance beyond the selected budget.
            limits["memswap_limit"] = limits["mem_limit"]
        if self.pids_limit is not None:
            limits["pids_limit"] = self.pids_limit
        return limits
