"""Bounded queries over a result's field data (roadmap M2.5, issue #46).

A `grid2d` result is tens of thousands of floats. That is the right payload for a viewer
widget, which draws every one of them, and the wrong one for any caller that has to *reason*
about the answer — an agent, a CI check, a convergence script. This module is how such a
caller asks a question of a field without receiving it.

Every function here returns a bounded payload. The input is unbounded — answering "where is
the peak" does mean reading the array — but the array never leaves the process. That
asymmetry is the whole design: the cost of reading a field is a file read on the machine that
already has it, and the cost of *sending* one is a context window.

Three result kinds, one set of operations. `grid2d` is a regular lattice with a `mask` marking
points outside the solved domain (the obstacle for potential flow, the fluid for the heat
sink); `mesh2d` is an unstructured triangulation with one value per node; `mesh3d` is the same
thing a dimension up, tetrahedra instead of triangles. Where they need different mathematics —
an area-weighted mean is a plain mean on a uniform grid, a dual-area weighting on a
triangulation and a dual-*volume* weighting on a tet mesh — they get it, rather than one of
them getting an answer that is merely close.

**Three dimensions is where this module stops being a convenience.** A `mesh3d` is megabytes;
asking it for a number is not an optimisation over receiving it, it is the only affordable way
to read it. The one operation here that returns something large — :func:`_slice` — is the
exception that proves it: it returns a *picture* rather than a number, and it returns it as a
`grid2d`, the kind `<fs-viewer>` has drawn since 1.0, so the browser story for a solid costs no
rendering code at all. See ADR 0006 decision 6.

Deliberately scalar-only. A vector field has no single extremum until somebody picks a norm,
and picking one silently is how a caller ends up comparing magnitudes with components. The
adapters that emit `velocity` also emit `speed` beside it for exactly this reason.

This module knows nothing about jobs, stores or transports: it takes a payload dict and a
kind, and returns numbers. :mod:`fenixspoon.core.results` is the service around it.
"""

from dataclasses import dataclass
from typing import Any, Literal

import numpy as np

Reduction = Literal["max", "min", "mean", "integral"]

#: Operations :func:`query` accepts. `max`/`min` carry a location, which is usually the
#: point of asking — "how hot" is half an answer without "where".
OPERATIONS: tuple[str, ...] = (
    "max",
    "min",
    "mean",
    "integral",
    "at_point",
    "over_region",
    "section",
    "sample",
    "hotspots",
    "slice",
)

#: Hard ceiling on how many samples any one query may return. A caller asks for a budget and
#: the server caps it here, because an uncapped `sample` is "the whole field, spelled
#: differently" — the exact thing this module exists to prevent. 512 doubles is about 12 kB
#: of JSON, which is already generous for something billed as compact.
MAX_SAMPLES = 512

#: What `section` and `sample` return when the caller does not say.
DEFAULT_SAMPLES = 64

#: Ceiling on `hotspots`. Small on purpose: past a handful, a list of extrema is a field.
MAX_HOTSPOTS = 32

#: Ceiling on a `slice`'s resolution, per side. Deliberately its own number rather than
#: :data:`MAX_SAMPLES`, because a slice is the one operation here whose answer is meant to be
#: *drawn* rather than reasoned about: 96 x 96 is ~9k values, far past the "fits in a log line"
#: rule the rest of the module keeps, and still two orders of magnitude below the mesh it was
#: cut from. Bounding it by area rather than by count is what keeps that trade explicit.
MAX_SLICE = 96

#: Resolution per side when a `slice` caller does not say.
DEFAULT_SLICE = 48


class FieldError(ValueError):
    """A query that cannot be answered as asked. Carries prose a caller can act on."""


@dataclass(frozen=True)
class FieldData:
    """A result's field data, normalised so the two result kinds answer the same questions.

    ``values`` is one scalar per *sample point*, ``coords`` the coordinate of each — `(n, 2)`
    for a plane result and `(n, 3)` for a solid one — and ``valid`` which of them are inside
    the solved domain. Building this once per query means the operations below are written
    against one shape instead of three, and the places where the kinds genuinely differ — cell
    measure, interpolation — stay explicit rather than smeared through every operation.

    The array was called ``xy`` while every result was planar. It is ``coords`` now for the
    reason this repository renames anything: a name that says two when the thing holds three is
    the kind of quiet wrongness a reader trusts.
    """

    kind: str
    name: str
    values: np.ndarray
    coords: np.ndarray
    valid: np.ndarray
    payload: dict[str, Any]

    @property
    def live(self) -> np.ndarray:
        """Values inside the solved domain, in `coords[valid]` order."""
        return self.values[self.valid]

    @property
    def dimension(self) -> int:
        """How many coordinates each point has. 2 for a plane result, 3 for a solid one."""
        return int(self.coords.shape[1])

    @property
    def solid(self) -> bool:
        """Whether this result's cells are tetrahedra."""
        return self.kind == "mesh3d"


def _scalar_map(payload: dict[str, Any], kind: str) -> dict[str, Any]:
    return payload.get("fields" if kind == "grid2d" else "point_fields", {}) or {}


def field_names(payload: dict[str, Any], kind: str) -> list[str]:
    """Scalar fields this result carries, in payload order."""
    return list(_scalar_map(payload, kind))


def load(payload: dict[str, Any], kind: str, name: str) -> FieldData:
    """Normalise one named scalar field. Raises :class:`FieldError` if it is not there."""
    scalars = _scalar_map(payload, kind)
    if name not in scalars:
        vectors = payload.get(
            "vector_fields" if kind == "grid2d" else "point_vector_fields", {}
        ) or {}
        if name in vectors:
            raise FieldError(
                f"{name!r} is a vector field; these operations are scalar-only because an "
                f"extremum of a vector needs a norm nobody has chosen. Available scalar "
                f"fields: {sorted(scalars)}"
            )
        raise FieldError(f"no field {name!r} in this result; it has {sorted(scalars)}")

    values = np.asarray(scalars[name], dtype=float)
    if kind == "grid2d":
        ny, nx = payload["shape"]
        xmin, ymin, xmax, ymax = payload["bounds"]
        x = np.linspace(xmin, xmax, nx)
        y = np.linspace(ymin, ymax, ny)
        xx, yy = np.meshgrid(x, y)
        coords = np.column_stack([xx.ravel(), yy.ravel()])
        mask = np.asarray(payload.get("mask") or [], dtype=bool)
        # A mask entry of 1 means "not part of what was solved" in both senses the adapters
        # use it — the obstacle for potential flow, the fluid for the heat sink. Either way
        # those points carry a filler value and must not reach a reduction.
        valid = ~mask if mask.size == values.size else np.ones(values.size, dtype=bool)
    elif kind in ("mesh2d", "mesh3d"):
        coords = np.asarray(payload["points"], dtype=float)
        valid = np.ones(values.size, dtype=bool)
    else:  # pragma: no cover - the result kinds are a closed set on the wire
        raise FieldError(f"cannot query a result of kind {kind!r}")

    if values.size != len(coords):
        raise FieldError(
            f"field {name!r} has {values.size} values for {len(coords)} points; result is malformed"
        )
    return FieldData(
        kind=kind, name=name, values=values, coords=coords, valid=valid, payload=payload
    )


# ------------------------------------------------------------------ geometry helpers


def _cell_area(field: FieldData) -> float:
    """Area one grid point stands for. Uniform by construction — `linspace` on both axes."""
    ny, nx = field.payload["shape"]
    xmin, ymin, xmax, ymax = field.payload["bounds"]
    if nx < 2 or ny < 2:
        raise FieldError("grid is degenerate: an integral needs at least a 2x2 lattice")
    return ((xmax - xmin) / (nx - 1)) * ((ymax - ymin) / (ny - 1))


def _cells(field: FieldData) -> np.ndarray:
    """Element connectivity: `(ncell, 3)` triangles, or `(ncell, 4)` tetrahedra."""
    return np.asarray(field.payload["tets" if field.solid else "triangles"], dtype=int)


def _cell_measures(field: FieldData) -> tuple[np.ndarray, np.ndarray]:
    """``(cells, measure per cell)`` — area for triangles, volume for tetrahedra.

    Shoelace one dimension down, the scalar triple product one dimension up; both take the
    absolute value, so neither cares which way round the mesher wound its cells.
    """
    cells = _cells(field)
    p = field.coords[cells]  # (ncell, 3 or 4, dim)
    a = p[:, 1] - p[:, 0]
    b = p[:, 2] - p[:, 0]
    if not field.solid:
        return cells, 0.5 * np.abs(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0])
    c = p[:, 3] - p[:, 0]
    return cells, np.abs(np.einsum("ij,ij->i", np.cross(a, b), c)) / 6.0


def _nodal_weights(field: FieldData) -> np.ndarray:
    """Dual measure per node: each cell gives an equal share of itself to each of its corners.

    This is what makes `mean` on a mesh an *area*- (or volume-) weighted average rather than an
    average over nodes. On a graded mesh the two differ substantially — refinement puts
    many nodes where the field varies fastest, so a nodal mean is biased toward exactly
    the region the mesher decided was interesting.
    """
    cells, measures = _cell_measures(field)
    corners = cells.shape[1]
    weights = np.zeros(len(field.coords))
    for corner in range(corners):
        np.add.at(weights, cells[:, corner], measures / corners)
    return weights


# ---------------------------------------------------------------------- operations


def _extremum(field: FieldData, which: str) -> dict[str, Any]:
    if not field.valid.any():
        raise FieldError(f"field {field.name!r} has no points inside the solved domain")
    indices = np.flatnonzero(field.valid)
    values = field.values[indices]
    pick = indices[int(np.argmax(values) if which == "max" else np.argmin(values))]
    return {"value": float(field.values[pick]), "at": _point(field.coords[pick])}


def _mean(field: FieldData) -> dict[str, Any]:
    if field.kind == "grid2d":
        live = field.live
        if live.size == 0:
            raise FieldError(f"field {field.name!r} has no points inside the solved domain")
        # Uniform lattice, so every live point stands for the same area and the plain mean
        # already *is* the area-weighted one.
        return {"value": float(live.mean()), "weighting": "uniform-cell"}
    weights = _nodal_weights(field)
    total = weights.sum()
    if total <= 0:
        raise FieldError(
            f"mesh has zero {'volume' if field.solid else 'area'}; nothing to average over"
        )
    return {
        "value": float((field.values * weights).sum() / total),
        "weighting": "nodal-dual-volume" if field.solid else "nodal-dual-area",
    }


def _point(coords: np.ndarray) -> list[float]:
    """One coordinate as a plain list — two entries for a plane result, three for a solid.

    Every `at` in this module goes through here, so a consumer reading a location always gets
    as many numbers as the result has dimensions and never a silently truncated pair.
    """
    return [float(value) for value in coords]


def _grid_quadrature_weights(field: FieldData) -> np.ndarray:
    """Trapezoidal weights per grid point, in cell-area units.

    Summing values and multiplying by the cell area treats every *point* as owning a whole
    cell, which over-counts by `(n/(n-1))^2` because the lattice has one more point per axis
    than it has intervals — 10% on a 21-point grid, which is not a rounding difference.
    Halving the edges and quartering the corners is the trapezoidal rule, and it is exact
    for any field that is linear within a cell.

    With a mask this is still approximate: the boundary of the solved region is a staircase
    through the middle of cells, and no weighting of lattice points fixes that. It is the
    smaller error of the two, and it is the one that does not also affect the unmasked case.
    """
    ny, nx = field.payload["shape"]
    wy = np.ones(ny)
    wx = np.ones(nx)
    if ny > 1:
        wy[0] = wy[-1] = 0.5
    if nx > 1:
        wx[0] = wx[-1] = 0.5
    return np.outer(wy, wx).ravel()


def _integral(field: FieldData) -> dict[str, Any]:
    if field.kind == "grid2d":
        weights = _grid_quadrature_weights(field) * field.valid
        cell = _cell_area(field)
        return {
            "value": float((field.values * weights).sum() * cell),
            "area": float(weights.sum() * cell),
        }
    cells, measures = _cell_measures(field)
    per_cell = field.values[cells].mean(axis=1)
    # `area` keeps its name on a plane result and gains a sibling on a solid one, rather than
    # one key whose meaning a consumer has to infer from the result kind it asked about.
    measure = "volume" if field.solid else "area"
    return {"value": float((per_cell * measures).sum()), measure: float(measures.sum())}


def _at_point(field: FieldData, at: list[float]) -> dict[str, Any]:
    """Interpolate the field at one coordinate. Bilinear on a grid, barycentric on a mesh."""
    if field.kind == "grid2d":
        return _grid_at_point(field, at[0], at[1])
    if field.solid:
        return _tet_at_point(field, np.asarray(at, dtype=float))
    return _mesh_at_point(field, at[0], at[1])


def _grid_at_point(field: FieldData, x: float, y: float) -> dict[str, Any]:
    ny, nx = field.payload["shape"]
    xmin, ymin, xmax, ymax = field.payload["bounds"]
    if not (xmin <= x <= xmax and ymin <= y <= ymax):
        raise FieldError(
            f"({x:g}, {y:g}) is outside the result bounds "
            f"[{xmin:g}, {ymin:g}, {xmax:g}, {ymax:g}]"
        )
    dx = (xmax - xmin) / (nx - 1) if nx > 1 else 1.0
    dy = (ymax - ymin) / (ny - 1) if ny > 1 else 1.0
    fx = (x - xmin) / dx
    fy = (y - ymin) / dy
    ix = min(int(fx), nx - 2) if nx > 1 else 0
    iy = min(int(fy), ny - 2) if ny > 1 else 0
    tx, ty = fx - ix, fy - iy

    corners = [(iy, ix), (iy, ix + 1), (iy + 1, ix), (iy + 1, ix + 1)]
    weights = [(1 - tx) * (1 - ty), tx * (1 - ty), (1 - tx) * ty, tx * ty]
    values = field.values.reshape(ny, nx)
    valid = field.valid.reshape(ny, nx)

    total, accumulated = 0.0, 0.0
    for (cy, cx), weight in zip(corners, weights, strict=True):
        cy, cx = min(cy, ny - 1), min(cx, nx - 1)
        if valid[cy, cx]:
            accumulated += weight * values[cy, cx]
            total += weight
    if total <= 0:
        raise FieldError(
            f"({x:g}, {y:g}) falls inside the masked region — no solved values surround it"
        )
    # Renormalising by the live weight rather than returning a blend with filler in it:
    # near the obstacle boundary some corners are masked, and averaging their placeholder
    # into the answer would report a value the solver never computed.
    return {"value": float(accumulated / total), "at": [float(x), float(y)]}


def _tet_barycentric(corners: np.ndarray, targets: np.ndarray) -> np.ndarray:
    """Barycentric coordinates of each target in each tetrahedron.

    ``corners`` is `(ncell, 4, 3)` and ``targets`` `(ntarget, 3)`; the result is
    `(ntarget, ncell, 4)`. Written to broadcast because both callers — a single probe and a
    whole slice — want the same arithmetic over different fan-outs, and a per-cell Python loop
    is what makes a slice of a real mesh unusable.

    Solved with Cramer's rule on the three edge vectors rather than by inverting a stack of
    3x3 matrices: a degenerate (flat) tetrahedron makes the determinant zero rather than
    raising, and it should be *skipped*, not fatal — a mesher occasionally emits one and it
    contains no points anyway.
    """
    origin = corners[:, 0]  # (ncell, 3)
    edges = corners[:, 1:] - origin[:, None]  # (ncell, 3, 3)
    determinant = np.einsum(
        "cj,cj->c", np.cross(edges[:, 0], edges[:, 1]), edges[:, 2]
    )  # (ncell,)
    safe = np.where(np.abs(determinant) < 1e-300, 1e-300, determinant)
    offset = targets[:, None, :] - origin[None, :, :]  # (ntarget, ncell, 3)
    # Each weight is the signed volume of the tetrahedron formed by replacing one edge with
    # the offset, over the whole volume — Cramer's rule, three cross products deep.
    cofactors = np.stack(
        [
            np.cross(edges[:, 1], edges[:, 2]),
            np.cross(edges[:, 2], edges[:, 0]),
            np.cross(edges[:, 0], edges[:, 1]),
        ],
        axis=1,
    )  # (ncell, 3, 3)
    weights = np.einsum("tcj,ckj->tck", offset, cofactors) / safe[None, :, None]
    first = 1.0 - weights.sum(axis=2)
    return np.concatenate([first[:, :, None], weights], axis=2)


def _tet_at_point(field: FieldData, target: np.ndarray) -> dict[str, Any]:
    cells = _cells(field)
    weights = _tet_barycentric(field.coords[cells], target[None, :])[0]  # (ncell, 4)
    tolerance = -1e-9  # a point exactly on a face belongs to both cells; take either
    hits = np.flatnonzero(np.all(weights >= tolerance, axis=1))
    if hits.size == 0:
        raise FieldError(
            f"({', '.join(f'{v:g}' for v in target)}) is not inside any element of this mesh"
        )
    index = int(hits[0])
    return {
        "value": float((field.values[cells[index]] * weights[index]).sum()),
        "at": _point(target),
    }


def _mesh_at_point(field: FieldData, x: float, y: float) -> dict[str, Any]:
    tri = _cells(field)
    p = field.coords[tri]
    v0 = p[:, 1] - p[:, 0]
    v1 = p[:, 2] - p[:, 0]
    v2 = np.array([x, y]) - p[:, 0]
    denominator = v0[:, 0] * v1[:, 1] - v1[:, 0] * v0[:, 1]
    safe = np.where(np.abs(denominator) < 1e-300, 1e-300, denominator)
    a = (v2[:, 0] * v1[:, 1] - v1[:, 0] * v2[:, 1]) / safe
    b = (v0[:, 0] * v2[:, 1] - v2[:, 0] * v0[:, 1]) / safe
    c = 1.0 - a - b
    tolerance = -1e-9  # a point exactly on an edge belongs to both triangles; take either
    inside = np.flatnonzero((a >= tolerance) & (b >= tolerance) & (c >= tolerance))
    if inside.size == 0:
        raise FieldError(f"({x:g}, {y:g}) is not inside any element of this mesh")
    index = int(inside[0])
    nodes = tri[index]
    weights = np.array([c[index], a[index], b[index]])
    return {
        "value": float((field.values[nodes] * weights).sum()),
        "at": [float(x), float(y)],
    }


def _section(
    field: FieldData, start: list[float], end: list[float], samples: int
) -> dict[str, Any]:
    count = _budget(samples, MAX_SAMPLES, "samples")
    first = np.asarray(start, dtype=float)
    last = np.asarray(end, dtype=float)
    # One line of arithmetic for both dimensions: a section was always a walk along a
    # straight line, and the only thing three coordinates change is how many terms the
    # distance has.
    walk = first + np.outer(np.linspace(0.0, 1.0, count), last - first)
    distances, values, points = [], [], []
    skipped = 0
    for target in walk:
        try:
            values.append(_at_point(field, [float(v) for v in target])["value"])
        except FieldError:
            # A section across an airfoil crosses the body. Dropping those samples and
            # saying how many beats interpolating filler into the profile, and beats
            # failing the whole query because one end of the line left the domain.
            skipped += 1
            continue
        distances.append(float(np.linalg.norm(target - first)))
        points.append(_point(target))
    if not values:
        raise FieldError("no point on that section falls inside the solved domain")
    return {
        "distance": distances,
        "value": values,
        "at": points,
        "requested": count,
        "skipped": skipped,
    }


def _sample(field: FieldData, samples: int) -> dict[str, Any]:
    """Evenly decimated points, for a caller that wants a feel for the field cheaply."""
    count = _budget(samples, MAX_SAMPLES, "samples")
    indices = np.flatnonzero(field.valid)
    if indices.size == 0:
        raise FieldError(f"field {field.name!r} has no points inside the solved domain")
    if indices.size > count:
        indices = indices[np.linspace(0, indices.size - 1, count).astype(int)]
    return {
        "value": [float(v) for v in field.values[indices]],
        "at": [_point(point) for point in field.coords[indices]],
        "of": int(field.valid.sum()),
    }


def _hotspots(field: FieldData, count: int, minimum: bool = False) -> dict[str, Any]:
    """The N most extreme points, spread out rather than clustered on one peak.

    Sorting by value and taking the top N returns N neighbours of the same maximum, which
    answers nothing a plain `max` did not. Suppressing everything within a radius of each
    pick gives the *distinct* hot regions, which is the question somebody deciding where to
    add a fin is actually asking.
    """
    wanted = _budget(count, MAX_HOTSPOTS, "hotspots")
    indices = np.flatnonzero(field.valid)
    if indices.size == 0:
        raise FieldError(f"field {field.name!r} has no points inside the solved domain")
    order = indices[np.argsort(field.values[indices])]
    if not minimum:
        order = order[::-1]

    # A tenth of the diagonal: large enough that two picks are visibly different places,
    # small enough that a real second hotspot is not swallowed by the first. The diagonal is
    # taken over however many coordinates the result has, so the radius keeps meaning the same
    # fraction of the body rather than of its shadow.
    spans = np.asarray(_span(field), dtype=float)
    radius = 0.1 * float(np.linalg.norm(spans))
    picks: list[int] = []
    chosen: list[np.ndarray] = []
    for index in order:
        if len(picks) >= wanted:
            break
        point = field.coords[index]
        if any(float(np.linalg.norm(point - other)) < radius for other in chosen):
            continue
        picks.append(int(index))
        chosen.append(point)
    return {
        "value": [float(field.values[i]) for i in picks],
        "at": [_point(field.coords[i]) for i in picks],
        "radius": radius,
    }


def _span(field: FieldData) -> tuple[float, ...]:
    """Extent of the result's bounding box along each coordinate.

    Read from `bounds`, which every kind carries as minima-then-maxima, so one slice handles
    the four-entry and six-entry forms without branching on the kind.
    """
    bounds = np.asarray(field.payload["bounds"], dtype=float)
    half = len(bounds) // 2
    return tuple(bounds[half:] - bounds[:half])


def _over_region(field: FieldData, inside: np.ndarray) -> dict[str, Any]:
    """Statistics restricted to a boolean point selection, supplied by the caller.

    The selection comes from the geometry rather than from the result — a result carries no
    region names — so resolving "the region called `core`" happens a layer up, in
    :mod:`fenixspoon.core.results`, which is the layer that can reach the workspace.
    """
    selected = inside & field.valid
    if not selected.any():
        raise FieldError("no solved points fall inside that region")
    values = field.values[selected]
    peak = int(np.flatnonzero(selected)[int(np.argmax(values))])
    return {
        "count": int(selected.sum()),
        "min": float(values.min()),
        "max": float(values.max()),
        "mean": float(values.mean()),
        "max_at": _point(field.coords[peak]),
    }


def _slice(field: FieldData, axis: str, value: float, samples: int | None) -> dict[str, Any]:
    """An axis-aligned plane through a solid result, as a `grid2d` payload.

    The one operation in this module that returns something to *look at*. It returns it in the
    shape `<fs-viewer>` has drawn since protocol 1.0, which is the whole trick: a slice of a
    3-D result is a 2-D result, so a browser sees a solid without a line of new rendering code
    and without the renderer becoming protocol (ADR 0006 decision 6).

    Samples that miss the mesh — outside the body, or inside a helical slot — come back marked
    in `mask`, which is exactly what a `grid2d` mask has always meant, so the widget skips them
    the way it skips an obstacle.
    """
    if not field.solid:
        raise FieldError(
            f"`slice` cuts a plane through a solid result; this one is {field.kind!r}. For a "
            "plane result the line through it is `section`"
        )
    if axis not in ("x", "y", "z"):
        raise FieldError(f"slice `axis` must be 'x', 'y' or 'z', got {axis!r}")
    normal = {"x": 0, "y": 1, "z": 2}[axis]
    # The two coordinates left over, in their natural order: a z-slice is drawn on (x, y), a
    # y-slice on (x, z), an x-slice on (y, z). Never reordered to keep some axis "horizontal" —
    # a picture whose axes are silently swapped is the failure ADR 0003 is about.
    across = [index for index in (0, 1, 2) if index != normal]

    bounds = np.asarray(field.payload["bounds"], dtype=float)
    low, high = bounds[:3], bounds[3:]
    if not (low[normal] <= value <= high[normal]):
        raise FieldError(
            f"{axis} = {value:g} is outside the result bounds "
            f"[{low[normal]:g}, {high[normal]:g}]"
        )

    count = _budget(samples, MAX_SLICE, "slice resolution", default=DEFAULT_SLICE)
    first = np.linspace(low[across[0]], high[across[0]], count)
    second = np.linspace(low[across[1]], high[across[1]], count)
    grid_first, grid_second = np.meshgrid(first, second)
    targets = np.empty((count * count, 3))
    targets[:, normal] = value
    targets[:, across[0]] = grid_first.ravel()
    targets[:, across[1]] = grid_second.ravel()

    values, hit = _interpolate_many(field, targets, normal, value)
    return {
        "kind": "grid2d",
        "data": {
            "bounds": [
                float(low[across[0]]),
                float(low[across[1]]),
                float(high[across[0]]),
                float(high[across[1]]),
            ],
            "shape": [count, count],
            "fields": {field.name: [float(v) for v in values]},
            "mask": [0 if inside else 1 for inside in hit],
        },
        "plane": {"axis": axis, "value": float(value)},
        "axes": [("x", "y", "z")[across[0]], ("x", "y", "z")[across[1]]],
        "missed": int((~hit).sum()),
    }


def _interpolate_many(
    field: FieldData, targets: np.ndarray, normal: int, value: float
) -> tuple[np.ndarray, np.ndarray]:
    """Interpolate a whole plane of points at once, in two stages.

    Testing every target against every tetrahedron is the obvious implementation and it is
    quadratic: a 48x48 slice of a 200k-cell mesh is 460 million barycentric evaluations. Two
    filters make it linear enough to be ordinary.

    First, only cells the plane actually cuts can contain any target, and that is a comparison
    on their bounding boxes — typically the two-thirds power of the mesh, so thousands rather
    than hundreds of thousands. Second, those survivors are binned by their in-plane bounding
    box, so each target is tested against the handful sharing its bin.

    The bins are built with a Python loop over the survivors, which is the part that would be
    worth rewriting if a slice ever became slow. It is a few thousand iterations against a
    solve measured in seconds.
    """
    cells = _cells(field)
    corners = field.coords[cells]  # (ncell, 4, 3)
    low = corners.min(axis=1)
    high = corners.max(axis=1)

    cut = np.flatnonzero((low[:, normal] <= value) & (high[:, normal] >= value))
    values = np.zeros(len(targets))
    hit = np.zeros(len(targets), dtype=bool)
    if cut.size == 0:
        return values, hit

    across = [index for index in (0, 1, 2) if index != normal]
    origin = low[cut][:, across].min(axis=0)
    extent = np.maximum(high[cut][:, across].max(axis=0) - origin, 1e-300)
    divisions = max(1, int(np.sqrt(cut.size)))
    scale = divisions / extent

    def bin_of(points: np.ndarray) -> np.ndarray:
        return np.clip(((points - origin) * scale).astype(int), 0, divisions - 1)

    buckets: dict[tuple[int, int], list[int]] = {}
    lower = bin_of(low[cut][:, across])
    upper = bin_of(high[cut][:, across])
    for position, cell in enumerate(cut):
        for i in range(lower[position, 0], upper[position, 0] + 1):
            for j in range(lower[position, 1], upper[position, 1] + 1):
                buckets.setdefault((i, j), []).append(int(cell))

    tolerance = -1e-9
    target_bins = bin_of(targets[:, across])
    for index, target in enumerate(targets):
        candidates = buckets.get((int(target_bins[index, 0]), int(target_bins[index, 1])))
        if not candidates:
            continue
        weights = _tet_barycentric(field.coords[cells[candidates]], target[None, :])[0]
        inside = np.flatnonzero(np.all(weights >= tolerance, axis=1))
        if inside.size == 0:
            continue
        pick = int(inside[0])
        values[index] = float((field.values[cells[candidates[pick]]] * weights[pick]).sum())
        hit[index] = True
    return values, hit


def points_in_polygon(coords: np.ndarray, polygon: np.ndarray) -> np.ndarray:
    """Vectorised even-odd rule (PNPOLY) over a flat array of points.

    The same test ``mock_laplace.polygon_mask`` runs on a meshgrid, written against `(n, 2)`
    points so it works for a `mesh2d`'s nodes as well as a grid's. Duplicated rather than
    shared because importing a solver module into the query path would make a query depend
    on which adapters happen to be installed.
    """
    inside = np.zeros(len(coords), dtype=bool)
    px, py = polygon[:, 0], polygon[:, 1]
    x, y = coords[:, 0], coords[:, 1]
    j = len(polygon) - 1
    for i in range(len(polygon)):
        denominator = py[j] - py[i] or 1e-30
        crosses = (py[i] > y) != (py[j] > y)
        intercept = (px[j] - px[i]) * (y - py[i]) / denominator + px[i]
        inside ^= crosses & (x < intercept)
        j = i
    return inside


def _coordinate_hint(span: int) -> str:
    """`[x, y]` or `[x, y, z]` — so a refusal names the shape it wanted."""
    return "[x, y, z]" if span == 3 else "[x, y]"


def _budget(
    requested: int | None, ceiling: int, what: str, *, default: int = DEFAULT_SAMPLES
) -> int:
    if requested is None:
        return min(default, ceiling)
    if requested < 1:
        raise FieldError(f"{what} must be at least 1, got {requested}")
    # Capped rather than refused: a caller asking for 10,000 samples wants "a lot", and
    # giving it the most this server will send beats an error it has to guess a number for.
    return min(int(requested), ceiling)


# --------------------------------------------------------------------------- reduce


def reduce_field(payload: dict[str, Any], kind: str, name: str, reduction: Reduction) -> float:
    """Apply one of the four declared reductions. The bridge from a `MetricSpec` to a number.

    Issue #43 let a capability declare that `t_max` is the `max` of the field `T`; this is
    what turns that declaration into a value, once, in a place both the solve path and a
    later query can call.
    """
    field = load(payload, kind, name)
    if reduction == "max":
        return float(_extremum(field, "max")["value"])
    if reduction == "min":
        return float(_extremum(field, "min")["value"])
    if reduction == "mean":
        return float(_mean(field)["value"])
    if reduction == "integral":
        return float(_integral(field)["value"])
    raise FieldError(f"unknown reduction {reduction!r}")


def query(
    payload: dict[str, Any],
    kind: str,
    field_name: str,
    operation: str,
    *,
    at: list[float] | None = None,
    start: list[float] | None = None,
    end: list[float] | None = None,
    samples: int | None = None,
    count: int | None = None,
    minimum: bool = False,
    inside: np.ndarray | None = None,
    axis: str | None = None,
    value: float | None = None,
) -> dict[str, Any]:
    """Run one bounded operation. Every return value fits in a log line or close to it.

    The exception is `slice`, which returns a picture; see :func:`_slice` for why it is here
    and why its budget is its own.
    """
    if operation not in OPERATIONS:
        raise FieldError(f"unknown operation {operation!r}: expected one of {list(OPERATIONS)}")
    field = load(payload, kind, field_name)
    # Coordinates come in as many numbers as the result has dimensions. Checking it here, once,
    # means a caller that sends [x, y] to a solid gets told so rather than having the third
    # coordinate default to zero and the query miss the body entirely.
    span = field.dimension

    if operation in ("max", "min"):
        return _extremum(field, operation)
    if operation == "mean":
        return _mean(field)
    if operation == "integral":
        return _integral(field)
    if operation == "at_point":
        if at is None or len(at) != span:
            raise FieldError(f"at_point needs `at` as {_coordinate_hint(span)}")
        return _at_point(field, [float(v) for v in at])
    if operation == "section":
        if start is None or end is None or len(start) != span or len(end) != span:
            raise FieldError(
                f"section needs `start` and `end`, each {_coordinate_hint(span)}"
            )
        return _section(field, [float(v) for v in start], [float(v) for v in end], samples)
    if operation == "slice":
        if axis is None or value is None:
            raise FieldError("slice needs `axis` ('x', 'y' or 'z') and `value`")
        return _slice(field, axis, float(value), samples)
    if operation == "sample":
        return _sample(field, samples)
    if operation == "hotspots":
        return _hotspots(field, count, minimum=minimum)
    if operation == "over_region":
        if inside is None:  # pragma: no cover - the service always resolves this first
            raise FieldError("over_region needs a resolved region selection")
        return _over_region(field, inside)
    raise FieldError(f"unhandled operation {operation!r}")  # pragma: no cover
