"""``RunSpec``: what ngen is run on — a run folder's ``ngen-run.json``, or files the user has."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence, Union

from ..hydrofabric import nexus_ids
from .schema import RUN_FILE, PluginError, load_run_file

__all__ = ["RunSpec"]

PathLike = Union[str, Path]
Ids = Union[str, Sequence[str], None]


def _ids(value: Ids) -> Optional[List[str]]:
    """``None`` / ``"all"`` / ``""`` -> None (all); ``"a,b"`` or a list -> a list.

    An empty list is an error: it would make ngen run nothing.
    """
    if value is None or value == "all":
        return None
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()] or None
    ids = [str(v) for v in value]
    if not ids:
        raise ValueError("empty catchment list; pass None (or \"all\") for all catchments")
    return ids


def _under(folder: Path, path: PathLike) -> Path:
    return (folder / Path(path).expanduser()).resolve()


@dataclass
class RunSpec:
    """A run of ngen: the run folder (ngen's working directory) and its input files.

    All paths are absolute. ``catchments``/``nexus`` of None mean all of them;
    when only ``catchments`` is a list, ``nexus`` is the nexuses they drain to.
    A ``nexus`` list without a ``catchments`` list is refused (``ValueError``).
    """

    folder: Path
    realization: Path
    catchment_data: Path
    nexus_data: Path
    catchments: Optional[List[str]] = None
    nexus: Optional[List[str]] = None

    def __post_init__(self):
        if self.catchments is None and self.nexus is not None:
            # ngen would get every catchment and only these nexuses, which no run defines.
            raise ValueError("a nexus list needs a catchments list: give the catchments (their "
                             "nexuses are then read from the hydrofabric), or use \"all\" for "
                             "both")
        if self.catchments is not None and self.nexus is None:
            self.nexus = nexus_ids(self.catchment_data, self.catchments)

    @classmethod
    def load(cls, path: PathLike) -> "RunSpec":
        """From a run folder (holding ``ngen-run.json``) or the run file itself."""
        path = Path(path).expanduser().resolve()
        file = path / RUN_FILE if path.is_dir() else path
        run = load_run_file(file)
        folder = file.parent
        try:
            return cls(folder=folder, realization=_under(folder, run.realization),
                       catchment_data=_under(folder, run.catchment_data),
                       nexus_data=_under(folder, run.nexus_data),
                       catchments=_ids(run.catchments), nexus=_ids(run.nexus))
        except (OSError, ValueError) as e:
            raise PluginError(f"{file}: {e}") from None

    @classmethod
    def from_files(cls, *, realization: PathLike, gpkg: Optional[PathLike] = None,
                   catchment_data: Optional[PathLike] = None, nexus_data: Optional[PathLike] = None,
                   ids: Ids = None, nexus: Ids = None, root: Optional[PathLike] = None) -> "RunSpec":
        """The same run, for files the user already has (no ``ngen-run.json`` needed).

        Relative paths are taken from the current directory. ``gpkg`` gives both
        hydrofabric files; otherwise ``catchment_data`` and ``nexus_data``. The run
        folder is ``root``, else the folder holding the realization (prep scripts
        write it into the folder they ran in).
        """
        if gpkg is not None:
            if catchment_data is not None or nexus_data is not None:
                raise ValueError("pass gpkg= or catchment_data= and nexus_data=, not both")
            catchment_data = nexus_data = gpkg
        if catchment_data is None or nexus_data is None:
            raise ValueError("a hydrofabric is needed: gpkg= or catchment_data= and nexus_data=")
        real = Path(realization).expanduser().resolve()
        folder = Path(root).expanduser().resolve() if root is not None else real.parent
        return cls(folder=folder, realization=real,
                   catchment_data=Path(catchment_data).expanduser().resolve(),
                   nexus_data=Path(nexus_data).expanduser().resolve(),
                   catchments=_ids(ids), nexus=_ids(nexus))
