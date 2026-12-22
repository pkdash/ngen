"""The hydrofabric files ngen is given, and the catchment ids they hold."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Union

__all__ = ["Hydrofabric", "nexus_ids"]

PathLike = Union[str, Path]


@dataclass(frozen=True)
class Hydrofabric:
    """Catchment and nexus data: one GeoPackage for both, or two GeoJSON files."""

    catchments: Path
    nexus: Path

    @classmethod
    def from_args(cls, hydrofabric: Optional[PathLike] = None, catchments: Optional[PathLike] = None,
                  nexus: Optional[PathLike] = None) -> "Hydrofabric":
        if hydrofabric is not None:
            if catchments is not None or nexus is not None:
                raise ValueError("pass either hydrofabric= (a GeoPackage) or catchments= and nexus=, "
                                 "not both")
            path = Path(hydrofabric).resolve()
            return cls(path, path)
        if catchments is None or nexus is None:
            raise ValueError("a hydrofabric is needed: hydrofabric= (a GeoPackage) or "
                             "catchments= and nexus= (GeoJSON)")
        return cls(Path(catchments).resolve(), Path(nexus).resolve())

    def catchment_ids(self) -> List[str]:
        """Catchment ids in file order, read the way ngen reads them."""
        path = self.catchments
        if not path.is_file():
            raise FileNotFoundError(f"hydrofabric file not found: {path}")
        if path.suffix.lower() == ".gpkg":
            return _gpkg_divide_ids(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        ids = []
        for feature in data.get("features", []):
            fid = feature.get("id") or (feature.get("properties") or {}).get("id")
            if fid is None:
                raise ValueError(f"{path}: a feature has no id")
            ids.append(str(fid))
        return ids


def _connect_ro(path: Path) -> sqlite3.Connection:
    # as_uri() percent-encodes '#', '?' and '%', which a hand-built file: URI would not.
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def _gpkg_divide_ids(path: Path) -> List[str]:
    # ngen (src/geopackage/read.cpp) uses divide_id and falls back to the legacy id column.
    try:
        con = _connect_ro(path)
        try:
            try:
                rows = con.execute("SELECT divide_id FROM divides").fetchall()
            except sqlite3.OperationalError:
                rows = con.execute("SELECT id FROM divides").fetchall()
        finally:
            con.close()
    except sqlite3.Error as e:
        raise ValueError(f"{path}: cannot read its divides table: {e}") from None
    return [str(r[0]) for r in rows]


def _gpkg_toids(path: Path, catchments: Sequence[str], layer: str) -> Dict[str, Optional[str]]:
    try:
        return _gpkg_toids_query(path, catchments, layer)
    except sqlite3.Error as e:
        raise ValueError(f"{path}: cannot read toid from its {layer} table: {e}") from None


def _gpkg_toids_query(path: Path, catchments: Sequence[str], layer: str) -> Dict[str, Optional[str]]:
    con = _connect_ro(path)
    found: Dict[str, Optional[str]] = {}
    try:
        try:
            con.execute(f"SELECT divide_id FROM {layer} LIMIT 0")
            column = "divide_id"
        except sqlite3.OperationalError:
            column = "id"
        ids = list(catchments)
        for start in range(0, len(ids), 500):   # SQLite limits the number of ? variables
            chunk = ids[start:start + 500]
            marks = ",".join("?" * len(chunk))
            for cat, toid in con.execute(
                    f"SELECT {column}, toid FROM {layer} WHERE {column} IN ({marks})", chunk):
                found[str(cat)] = None if toid is None else str(toid)
    finally:
        con.close()
    return found


def _geojson_toids(path: Path) -> Dict[str, Optional[str]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    found: Dict[str, Optional[str]] = {}
    for feature in data.get("features", []):
        props = feature.get("properties") or {}
        fid = feature.get("id") or props.get("id")
        if fid is not None:
            toid = props.get("toid")
            found[str(fid)] = None if toid is None else str(toid)
    return found


def nexus_ids(path: PathLike, catchments: Sequence[str], layer: str = "divides") -> List[str]:
    """The nexuses ``catchments`` drain to (their ``toid``), sorted, read from the hydrofabric.

    ngen needs them when it runs a subset of a larger hydrofabric. A GeoPackage
    is read from ``layer`` with the same ``divide_id``/legacy ``id`` choice as
    ngen; a GeoJSON from each feature's ``properties.toid``. A catchment that is
    not in the file is an error.
    """
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"hydrofabric file not found: {path}")
    if path.suffix.lower() == ".gpkg":
        found = _gpkg_toids(path, catchments, layer)
    else:
        found = _geojson_toids(path)
    missing = [c for c in catchments if c not in found]
    if missing:
        raise ValueError(f"{path}: no catchment " + ", ".join(missing[:10])
                         + (f" (and {len(missing) - 10} more)" if len(missing) > 10 else ""))
    return sorted({found[c] for c in catchments if found[c]})
