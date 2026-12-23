from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath

from newpat.environment import setting
from newpat.errors import ValidationError
from newpat.storage import resolve_storage_path, validate_managed_directories


_SAFE_RUN_NAME = re.compile(r"[^A-Za-z0-9._-]+")
ARCHIVE_INTERNAL_DIRECTORIES = frozenset({"output", "work", "inputs", ".git"})
IMPORTED_RUN_PREFIX = "imported-"


def inside_experiment(directory: Path) -> bool:
    """Check a resolved destination, including ancestors of not-yet-created folders."""
    return any((base / "run.json").is_file() for base in (directory, *directory.parents))


class ExperimentStorageError(ValidationError):
    code = "storage_in_experiment"


@dataclass(frozen=True)
class ProjectLayout:
    project_dir: Path
    workspace_dir: Path
    data_dir: Path
    runs_dir: Path
    compose_file: Path

    @classmethod
    def discover(
        cls, *, data_dir: Path | str | None = None, runs_dir: Path | str | None = None
    ) -> "ProjectLayout":
        project_dir = Path(
            setting("PROJECT_DIR", Path(__file__).resolve().parents[2])
        ).expanduser().resolve()
        workspace_dir = Path(
            setting("WORKSPACE_DIR", project_dir.parent)
        ).expanduser().resolve()
        layout = cls(
            project_dir=project_dir,
            workspace_dir=workspace_dir,
            data_dir=resolve_storage_path(
                data_dir if data_dir is not None else setting("DATA_DIR", workspace_dir / "data")
            ),
            runs_dir=resolve_storage_path(
                runs_dir if runs_dir is not None else setting("RUNS_DIR", workspace_dir / "runs")
            ),
            compose_file=project_dir / "compose.yaml",
        )
        layout.validate_storage_roots()
        return layout

    def validate_storage_roots(self, *, reading_archive=False) -> None:
        roots = {
            "progetto": self.project_dir.resolve(),
            "dati": resolve_storage_path(self.data_dir),
            "risultati": resolve_storage_path(self.runs_dir),
        }
        for label, path in roots.items():
            if path == Path(path.anchor):
                raise ValidationError(f"La cartella {label} non può essere la radice di un disco: {path}")
            if path.exists() and not path.is_dir():
                raise ValidationError(f"Il percorso {label} non è una cartella: {path}")
        items = list(roots.items())
        for index, (label, path) in enumerate(items):
            for other_label, other in items[index + 1:]:
                if path.is_relative_to(other) or other.is_relative_to(path):
                    raise ValidationError(
                        f"Le cartelle {label} e {other_label} devono essere separate, "
                        f"senza sovrapporsi: {path}; {other}"
                    )
        validate_managed_directories(self)
        # Keep older installations readable so users can repair their preferences.
        # Saving preferences and starting new runs still check both trees.
        if not reading_archive:
            for path in (roots["dati"], roots["risultati"]):
                if inside_experiment(path):
                    raise ExperimentStorageError(
                        f"Scegli cartelle per dati e risultati esterne agli esperimenti esistenti: {path}"
                    )

    def ensure_storage_dirs(self) -> None:
        self.validate_storage_roots()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.runs_dir.mkdir(parents=True, exist_ok=True)

    def container_path(self, host_path: Path) -> PurePosixPath:
        resolved = host_path.expanduser().resolve()
        mounts = (
            (self.project_dir, PurePosixPath("/workspace/newpat-desktop")),
            (self.data_dir, PurePosixPath("/workspace/data")),
            (self.runs_dir, PurePosixPath("/workspace/runs")),
        )
        for host_root, container_root in mounts:
            try:
                relative = resolved.relative_to(host_root.resolve())
            except ValueError:
                continue
            return container_root.joinpath(*relative.parts)
        raise ValidationError(
            "Percorso interno non presente nel progetto o nelle cartelle data/runs "
            f"configurate: {resolved}. Dati: {self.data_dir}; risultati: {self.runs_dir}."
        )

    def new_run_dir(self, workflow: str, requested_name: str | None = None) -> Path:
        self.ensure_storage_dirs()
        if requested_name:
            clean_name = _SAFE_RUN_NAME.sub("-", requested_name.strip()).strip("-.")
            if not clean_name:
                raise ValidationError("Il nome dell'esecuzione non contiene caratteri validi.")
            if (clean_name.casefold() in ARCHIVE_INTERNAL_DIRECTORIES
                    or clean_name.casefold().startswith(IMPORTED_RUN_PREFIX)):
                raise ValidationError(f"Nome riservato all'archivio: {clean_name}. Scegliere un altro nome.")
        else:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            clean_name = f"{workflow}-{stamp}"

        run_dir = self.runs_dir / clean_name
        try:
            run_dir.mkdir()
        except FileExistsError as exc:
            raise ValidationError(f"La cartella dell'esecuzione esiste già: {run_dir}") from exc
        (run_dir / "work").mkdir()
        (run_dir / "output").mkdir()
        return run_dir
