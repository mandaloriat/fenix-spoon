"""Geometry schema — the pydantic source of truth for the wire protocol (docs/04-wire-protocol.md).

Geometry payloads are parametric descriptions; meshing always happens server-side
(NumPy masking for the mock solver, Gmsh for FEniCSx adapters).
"""

import math
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

Point2D = tuple[float, float]
Point3D = tuple[float, float, float]

#: Bounding box of a solid, as `[xmin, ymin, zmin, xmax, ymax, zmax]`.
#:
#: Minima before maxima, which is the 2-D order (`[xmin, ymin, xmax, ymax]`) continued rather
#: than the interleaving `[xmin, xmax, ymin, ymax]` a reader might expect from a mesher. One
#: convention across the kinds is worth more than agreeing with any particular external tool.
Bounds3D = tuple[float, float, float, float, float, float]


def _properly_intersect(p1: Point2D, p2: Point2D, p3: Point2D, p4: Point2D) -> bool:
    """True if segments p1-p2 and p3-p4 cross at an interior point of both."""

    def orient(a: Point2D, b: Point2D, c: Point2D) -> float:
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    d1, d2 = orient(p3, p4, p1), orient(p3, p4, p2)
    d3, d4 = orient(p1, p2, p3), orient(p1, p2, p4)
    return ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0))


class Polygon2D(BaseModel):
    """A closed *simple* polygon; the last point connects back to the first implicitly.

    Self-intersecting outlines are rejected at validation time: downstream meshers
    (Gmsh boolean operations in particular) can hang or produce garbage on them, so
    they must never reach a solver.
    """

    type: Literal["polygon2d"] = "polygon2d"
    points: Annotated[
        list[Point2D],
        Field(
            min_length=3,
            description=(
                "Outline vertices in order, as [x, y] pairs. The closing edge is implicit; "
                "do not repeat the first point."
            ),
        ),
    ]
    point_ids: list[str] | None = Field(
        default=None,
        description=(
            "Stable identifiers for the vertices, one per point, in the same order. Optional "
            "and absent by default — a geometry that never names a boundary has no use for "
            "them (protocol 1.8, #85).\n\n"
            "They exist because *indices* cannot survive editing: insert a control point and "
            "every index after it shifts, moving a named boundary onto a different edge with "
            "nothing to notice. An id follows the point it was given to, which is what makes "
            "`select: {type: points}` mean the same edge after a shape change. The same idea "
            "the workspace already applies to objects, one level down."
        ),
    )

    @model_validator(mode="after")
    def _check_point_ids(self) -> "Polygon2D":
        """One id per point, all distinct — the two properties a selector relies on.

        Length is not a formality: an id list that has fallen out of step with the points is
        worse than none at all, because a selector would resolve to the wrong vertex rather
        than failing. Distinctness matters for the same reason.
        """
        if self.point_ids is None:
            return self
        if len(self.point_ids) != len(self.points):
            raise ValueError(
                f"point_ids has {len(self.point_ids)} entries for {len(self.points)} points; "
                "there must be exactly one per point, in the same order"
            )
        if len(set(self.point_ids)) != len(self.point_ids):
            raise ValueError("point_ids must be unique within one polygon")
        return self

    @model_validator(mode="after")
    def _check_simple(self) -> "Polygon2D":
        pts = self.points
        n = len(pts)
        for i in range(n):
            if pts[i] == pts[(i + 1) % n]:
                raise ValueError(f"duplicate consecutive points at index {i}")
        for i in range(n):
            for j in range(i + 1, n):
                if j == i + 1 or (i == 0 and j == n - 1):
                    continue  # adjacent edges share a vertex, never a proper crossing
                if _properly_intersect(pts[i], pts[(i + 1) % n], pts[j], pts[(j + 1) % n]):
                    raise ValueError(
                        f"polygon must not self-intersect (edges {i} and {j} cross)"
                    )
        return self


class PartSelector(BaseModel):
    """A named piece of the geometry's topology: the outer boundary, the hole, a region.

    The cheapest of the three and the one that needed no invention — it is what the existing
    adapters already do implicitly. Potential flow puts the free stream on the outer boundary
    and a streamline on the obstacle; heat convects from every exposed face. Writing that down
    costs nothing and makes it addressable.
    """

    type: Literal["part"] = "part"
    of: str = Field(
        description=(
            "`outer` for the bounding rectangle, `obstacle` for a `domain2d` hole, or "
            "`region:<name>` for the boundary of a named `regions2d` region."
        )
    )


class PointsSelector(BaseModel):
    """The edges spanned by named vertices — the selector that survives editing.

    Vertex *indices* would not: insert a control point and every index after it shifts. An id
    follows the point it was given to, so a clamped root stays on the same physical edge after
    the profile changes. Requires the polygon to carry `point_ids`; a geometry without them
    cannot be selected this way, and says so rather than guessing.
    """

    type: Literal["points"] = "points"
    ids: Annotated[
        list[str],
        Field(
            min_length=2,
            description=(
                "Point ids, from the polygon's `point_ids`. At least two, and at least two of "
                "them adjacent in the outline: this selects the *edges* they span, and one "
                "vertex spans none. The geometry checks the adjacency, since ids can be two "
                "apart and satisfy a length rule while selecting nothing."
            ),
        ),
    ]


class NearSelector(BaseModel):
    """Everything within `tol` of a coordinate value — the dolfinx idiom, as data.

    `np.isclose(x[0], 0.0)` is how a FEniCSx user says "the left edge", and it is the right
    tool when the boundary is a statement about *space* rather than about the shape: a
    symmetry plane stays the symmetry plane whatever profile is put on it.
    """

    type: Literal["near"] = "near"
    axis: Literal["x", "y", "z"] = Field(
        description=(
            "Which coordinate slot is being tested. `z` is only meaningful on a solid "
            "geometry and is **refused** on the plane kinds (protocol 1.17): a selector "
            "naming a coordinate the geometry does not have would resolve to a predicate "
            "false everywhere, which is a condition applied to nothing.\n\n"
            "The name is the *slot*, not a physical axis — for an `axisymmetric2d` section "
            "`x` is the radius. See ADR 0003."
        )
    )
    value: float = Field(description="The value it must be near.")
    tol: float = Field(default=1e-9, gt=0.0, description="Half-width of the band, in metres.")


class BoxSelector(BaseModel):
    """Everything inside an axis-aligned rectangle. `near` for a strip, this for a corner.

    Plane geometries only. The solid kinds take :class:`Box3DSelector` instead, and refuse
    this one rather than reading a rectangle as a column unbounded in z — see ADR 0006
    decision 1.
    """

    type: Literal["box"] = "box"
    bounds: tuple[float, float, float, float] = Field(
        description="Inclusive `[xmin, ymin, xmax, ymax]`."
    )

    @model_validator(mode="after")
    def _check(self) -> "BoxSelector":
        _check_bounds(self.bounds)
        return self


class Box3DSelector(BaseModel):
    """Everything inside an axis-aligned box — the solid counterpart of :class:`BoxSelector`.

    A separate member rather than letting `BoxSelector.bounds` be four entries or six. Two
    shapes in one field is the thing a typed client cannot describe, which is the argument
    that already kept `?level=` off `/result`; here it would also mean a payload could be
    valid for a geometry of the wrong dimension, which is the refusal the pair exists to
    make.
    """

    type: Literal["box3d"] = "box3d"
    bounds: Bounds3D = Field(description="Inclusive `[xmin, ymin, zmin, xmax, ymax, zmax]`.")

    @model_validator(mode="after")
    def _check(self) -> "Box3DSelector":
        _check_bounds_3d(self.bounds)
        return self


class AllOfSelector(BaseModel):
    """Intersection of the selectors it holds: the loaded edge *and* only its upper half.

    An intersection rather than an expression language, and the difference is the point.
    Accepting arbitrary predicates would be the UFL-over-the-wire argument again in
    miniature — a small closed set of primitives says what the cases here need and nothing a
    client could turn into code.
    """

    type: Literal["all_of"] = "all_of"
    of: Annotated[
        list["BoundarySelector"],
        Field(min_length=2, description="Selectors that must all hold."),
    ]


#: How a boundary is picked out. Three families, deliberately: `part` follows the topology,
#: `points` follows the *shape* through an edit, and `near`/`box` follow the *space*. Neither
#: of the last two can express the other honestly — a clamped root should stay on the same
#: physical edge when the profile changes, while a symmetry plane is a statement about
#: position — which is why both are here rather than one of them being the winner.
BoundarySelector = Annotated[
    PartSelector | PointsSelector | NearSelector | BoxSelector | Box3DSelector | AllOfSelector,
    Field(discriminator="type"),
]


class BoundarySpec(BaseModel):
    """A named piece of a geometry's boundary (protocol 1.8, #85).

    The geometry says *where*; a load case says what happens there. That split is what lets
    three load cases share one shape — putting the conditions here would mint a new geometry
    revision for every load change, and turn comparing two load cases into comparing two
    shapes.
    """

    name: str = Field(
        min_length=1,
        description=(
            "What a load case refers to. Unique within one geometry, and worth choosing as a "
            "convention — `root`/`tip` across a family of shapes is what makes one load case "
            "reusable on all of them."
        ),
    )
    select: BoundarySelector = Field(description="Which part of the boundary this names.")
    description: str | None = Field(
        default=None, description="What this boundary is, for a caller reading the geometry."
    )


def spanned_edges(polygon: Polygon2D, ids: list[str]) -> list[tuple[int, int]]:
    """Vertex-index pairs for the edges the named points span, in outline order.

    The single definition of what a `points` selector *means*, used by validation here and by
    the resolver in :mod:`fenixspoon.boundaries`. Sharing it is the point: if the check and
    the resolution computed adjacency separately they could disagree, and the disagreement
    would take the shape this design is trying to make impossible — a boundary that validates
    and then matches nothing.

    Two vertices are adjacent when they are consecutive in the outline, and the outline wraps,
    so the last and the first are neighbours like any other pair.
    """
    if not polygon.point_ids:
        return []
    index = {pid: position for position, pid in enumerate(polygon.point_ids)}
    chosen = sorted(index[pid] for pid in ids if pid in index)
    edges = [
        (first, second)
        for first, second in zip(chosen, chosen[1:], strict=False)
        if second == first + 1
    ]
    last = len(polygon.points) - 1
    if last in chosen and 0 in chosen:
        edges.append((last, 0))
    return edges


def _check_boundaries(
    boundaries: list[BoundarySpec], polygons: list[Polygon2D], *, dimension: int = 2
) -> None:
    """Names are unique, the selectors suit the geometry's dimension, and a `points`
    selector actually picks something out.

    The last is the one that earns its keep. Ids existing is not enough:
    `["a", "c"]` names two real vertices that are not adjacent, spans no edge, and would
    resolve to a predicate that is false everywhere. A boundary that matches nothing is a
    condition applied to nothing, on a solve that runs and answers a different problem — the
    exact failure this design exists to prevent, so it is refused rather than tested for.

    ``dimension`` is the same argument one step up (protocol 1.17). A selector naming a
    coordinate the geometry does not have fails in exactly that way, silently, which is why
    widening `near` to `z` had to come with the refusal rather than after it.
    """
    names = [entry.name for entry in boundaries]
    if len(set(names)) != len(names):
        raise ValueError("boundary names must be unique within one geometry")
    for entry in boundaries:
        _check_selector_dimension(entry.select, entry.name, dimension)
    if dimension == 3:
        return
    known = {pid for polygon in polygons if polygon.point_ids for pid in polygon.point_ids}
    for entry in boundaries:
        for selector in _point_selectors(entry.select):
            for wanted in selector.ids:
                if wanted not in known:
                    raise ValueError(
                        f"boundary {entry.name!r} selects point id {wanted!r}, which no polygon "
                        f"in this geometry declares"
                        + ("" if known else " (no polygon carries `point_ids` at all)")
                    )
            if not any(spanned_edges(polygon, selector.ids) for polygon in polygons):
                raise ValueError(
                    f"boundary {entry.name!r} selects points {selector.ids} that span no edge; "
                    "a `points` selector names the edges *between* consecutive vertices, so at "
                    "least two of them must be adjacent in one polygon's outline"
                )


def _check_selector_dimension(selector, name: str, dimension: int) -> None:
    """Refuse a selector that names coordinates the geometry does not have (protocol 1.17).

    Four refusals, and each replaces a predicate that would have been false everywhere or
    true over more than the caller meant:

    - `near` on `z` against a plane section — the coordinate is not there;
    - `box3d` against a plane section, and `box` against a solid — a four-entry box on a
      solid would have to mean "unbounded in z", which is an invention rather than a reading;
    - `points` against a solid — :class:`PointsSelector` is defined over the vertices of a
      :class:`Polygon2D`, and a cylinder has no vertex list. Naming the selectors that *do*
      work beats resolving to nothing.

    Recurses through `all_of`, since a nested selector fails the same way as a top-level one.
    """
    if isinstance(selector, AllOfSelector):
        for inner in selector.of:
            _check_selector_dimension(inner, name, dimension)
        return
    if dimension == 2:
        if isinstance(selector, NearSelector) and selector.axis == "z":
            raise ValueError(
                f"boundary {name!r} selects `near` on axis 'z', but this geometry is a plane "
                "section and has no third coordinate; the selector would match nothing and "
                "leave the condition out of the assembly. Use 'x' or 'y', or send the body "
                "as a `regions3d` solid"
            )
        if isinstance(selector, Box3DSelector):
            raise ValueError(
                f"boundary {name!r} uses a `box3d` selector on a plane geometry; use `box` "
                "with `[xmin, ymin, xmax, ymax]`"
            )
        return
    if isinstance(selector, BoxSelector):
        raise ValueError(
            f"boundary {name!r} uses a plane `box` selector on a solid geometry; use `box3d` "
            "with `[xmin, ymin, zmin, xmax, ymax, zmax]`. A four-entry box here would have to "
            "mean 'unbounded in z', which is a guess rather than a reading"
        )
    if isinstance(selector, PointsSelector):
        raise ValueError(
            f"boundary {name!r} uses a `points` selector on a solid geometry. Point ids name "
            "vertices of a `polygon2d` outline, and a parametric solid has none — select a "
            "solid boundary with `part` (`outer` or `region:<name>`), `near` or `box3d`"
        )


def _point_selectors(selector) -> list["PointsSelector"]:
    """Every `points` selector inside one, including within an `all_of`."""
    if isinstance(selector, PointsSelector):
        return [selector]
    if isinstance(selector, AllOfSelector):
        return [found for inner in selector.of for found in _point_selectors(inner)]
    return []


def _check_bounds(bounds: tuple[float, float, float, float]) -> None:
    xmin, ymin, xmax, ymax = bounds
    if xmax <= xmin or ymax <= ymin:
        raise ValueError("bounds must satisfy xmin < xmax and ymin < ymax")


def _check_bounds_3d(bounds: Bounds3D) -> None:
    xmin, ymin, zmin, xmax, ymax, zmax = bounds
    if xmax <= xmin or ymax <= ymin or zmax <= zmin:
        raise ValueError(
            "bounds must satisfy xmin < xmax, ymin < ymax and zmin < zmax; they are "
            "[xmin, ymin, zmin, xmax, ymax, zmax], minima before maxima"
        )


def _check_inside(
    polygon: Polygon2D,
    bounds: tuple[float, float, float, float],
    what: str,
    *,
    on_axis: bool = False,
) -> None:
    """Every vertex strictly inside `bounds` — except, for an axisymmetric section, the axis.

    ``on_axis`` is the one relaxation, and it exists because of what r = 0 *is*. A body of
    revolution that is solid on its own axis — the core of a solenoid, the shank of a
    fastener — has its meridian section bounded by the axis, so its outline lies *on* the
    left edge rather than inside it. Refusing that would make the commonest axisymmetric
    shape there is unrepresentable, and the workaround (a sliver of background between the
    material and the axis) is a lie about the geometry, not a nuisance.
    """
    xmin, ymin, xmax, ymax = bounds
    for x, y in polygon.points:
        if on_axis and x == xmin and ymin < y < ymax:
            continue
        if not (xmin < x < xmax and ymin < y < ymax):
            raise ValueError(
                f"{what} points must lie strictly inside the domain bounds"
                + (" (only the axis edge r = 0 may be touched)" if on_axis else "")
            )


class Domain2D(BaseModel):
    """A rectangular computational domain with a polygonal obstacle (hole) inside it."""

    type: Literal["domain2d"] = "domain2d"
    bounds: tuple[float, float, float, float] = Field(
        default=(-2.0, -1.5, 4.0, 1.5),
        description="Outer rectangle as [xmin, ymin, xmax, ymax], in metres.",
    )
    obstacle: Polygon2D = Field(
        description=(
            "The hole cut out of the domain. Its points must lie strictly inside `bounds`."
        )
    )
    boundaries: list[BoundarySpec] = Field(
        default=[],
        description=(
            "Named pieces of the boundary a load case can refer to (protocol 1.8, #85). "
            "Empty by default: every adapter shipped today puts its conditions where the "
            "outer/obstacle split implies them, and naming is for the physics where that is "
            "not enough."
        ),
    )

    @model_validator(mode="after")
    def _check(self) -> "Domain2D":
        _check_bounds(self.bounds)
        _check_inside(self.obstacle, self.bounds, "obstacle")
        _check_boundaries(self.boundaries, [self.obstacle])
        return self


class Region2D(BaseModel):
    """A named material region: a polygon plus solver-interpreted material properties.

    ``material`` is deliberately an open dict of scalars rather than a typed physics
    model — the protocol stays physics-agnostic and each solver documents the keys it
    reads (e.g. ``mu_r`` and ``current_density`` for magnetostatics). Unknown keys are
    ignored by solvers, so a payload can carry properties several solvers care about.
    """

    name: str = Field(
        min_length=1, description="Unique within one geometry; used to label results."
    )
    shape: Polygon2D = Field(description="The region outline, strictly inside `bounds`.")
    material: dict[str, float] = Field(
        default={},
        description=(
            "Solver-interpreted scalar properties, e.g. `mu_r` and `current_density` for "
            "magnetostatics. Keys a solver does not recognise are ignored."
        ),
    )


class Regions2D(BaseModel):
    """A rectangular domain filled with material regions over a background material.

    Unlike :class:`Domain2D` (one hole cut out of the domain), every region here is
    *filled*: the mesh covers the whole rectangle and the physics varies by region.
    This is what problems like a solenoid cross-section need — iron core, copper coil
    carrying a current density, air everywhere else.

    Regions may be nested (an iron core inside a coil): **later entries in the list win**
    where they overlap, like painter's order. Regions whose outlines properly cross are
    rejected, since that describes an ambiguous material assignment rather than nesting.
    """

    type: Literal["regions2d"] = "regions2d"
    bounds: tuple[float, float, float, float] = Field(
        default=(-0.1, -0.1, 0.1, 0.1),
        description="Outer rectangle as [xmin, ymin, xmax, ymax], in metres.",
    )
    regions: Annotated[
        list[Region2D],
        Field(
            min_length=1,
            description=(
                "Material regions in painter's order: where two nest, the later one wins. "
                "Partially overlapping outlines are rejected."
            ),
        ),
    ]
    background: dict[str, float] = Field(
        default={}, description="Material outside every region (typically air)"
    )
    boundaries: list[BoundarySpec] = Field(
        default=[],
        description=(
            "Named pieces of the boundary a load case can refer to (protocol 1.8, #85). "
            "Empty by default."
        ),
    )

    @model_validator(mode="after")
    def _check(self) -> "Regions2D":
        _check_region_map(self.bounds, self.regions, self.boundaries)
        return self


def _check_region_map(
    bounds: tuple[float, float, float, float],
    regions: list[Region2D],
    boundaries: list[BoundarySpec],
    *,
    on_axis: bool = False,
) -> None:
    """The rules a *filled region map* obeys, in one place for every kind that is one.

    :class:`Regions2D` and :class:`Axisymmetric2D` are the same map of materials over a
    rectangle read against different physics, and the rules — unique names, regions inside
    the bounds, no partially overlapping outlines, boundary names that resolve — are the
    same rules. Sharing the function rather than the prose is what keeps them so: two copies
    would let a payload be legal as a plane section and illegal as a meridian one for no
    reason a caller could see.
    """
    _check_bounds(bounds)
    names = [r.name for r in regions]
    if len(set(names)) != len(names):
        raise ValueError("region names must be unique")
    for region in regions:
        _check_inside(region.shape, bounds, f"region {region.name!r}", on_axis=on_axis)
    for i, a in enumerate(regions):
        for b in regions[i + 1 :]:
            if _outlines_cross(a.shape.points, b.shape.points):
                raise ValueError(
                    f"regions {a.name!r} and {b.name!r} overlap partially; regions must be "
                    "disjoint or fully nested"
                )
    _check_boundaries(boundaries, [region.shape for region in regions])


class Axisymmetric2D(BaseModel):
    """A meridian (r, z) half-section of a body of revolution (protocol 1.13, #100).

    The same *filled region map* as :class:`Regions2D` — every region is material, the mesh
    covers the whole rectangle, later regions win where they nest — read against different
    physics: the horizontal coordinate is a **radius**, and a solver integrates with the `r`
    weight the cylindrical volume element carries, so one section stands for the whole
    revolved body rather than for a slice per unit depth.

    **What the kind buys is a refusal.** The same shape could always be sent as `regions2d`
    with bounds starting at x = 0, meaning r — and a plane solver would accept it and quietly
    solve a slice. The failure mode there is a wrong number, not an error. A discriminator of
    its own is what lets `geometry_types` say which solvers read it that way, and the `422`
    for the rest is the protection that was missing.

    Two rules are specific to what these coordinates mean:

    - **`rmin >= 0`**, checked here. A negative radius is not a domain a body of revolution
      has; it is a payload that was authored as a plane section and mislabelled, and this is
      the one place that can be caught cheaply.
    - **A region may touch the axis** when the section reaches it. A solid shaft is bounded
      by r = 0, and see :func:`_check_inside` for why refusing that would be worse than the
      strictness it preserves elsewhere.

    **A section that does not reach the axis is legitimate**, which a solver must not assume
    away: the capacitive sensor that motivated this kind is an annular electrode a long way
    out from the centreline, and its section starts at r = 20 mm. :attr:`reaches_axis` is how
    an adapter asks, and the answer changes nothing about the weak form — only whether the
    r = 0 edge is part of the boundary at all.

    **The axis needs no mechanism of its own.** In an r-weighted weak form the boundary term
    carries the same `r`, so at r = 0 it vanishes identically: the natural symmetry condition
    is what an adapter gets by doing nothing there, and the only rule is not to put a
    Dirichlet condition on it. A caller that wants to *name* the axis — to talk about it in a
    load case — already can, with the `near` selector protocol 1.8 shipped:
    `{"type": "near", "axis": "x", "value": 0.0}`.

    Why the axis is *labelled* by the kind rather than by a field on it is
    [ADR 0003](../../docs/adr/0003-axisymmetric-axis-label.md).
    """

    type: Literal["axisymmetric2d"] = "axisymmetric2d"
    bounds: tuple[float, float, float, float] = Field(
        default=(0.0, -0.05, 0.05, 0.05),
        description=(
            "Meridian window as [rmin, zmin, rmax, zmax], in metres. **The first and third "
            "entries are radii**, not x — `rmin >= 0` is enforced, and `rmin = 0` is what "
            "puts the axis of revolution in the domain. A section that starts further out is "
            "legitimate and common: an annular electrode has no reason to model the "
            "centreline."
        ),
    )
    regions: Annotated[
        list[Region2D],
        Field(
            min_length=1,
            description=(
                "Material regions in painter's order, exactly as in `regions2d`: where two "
                "nest, the later one wins, and partially overlapping outlines are rejected. "
                "Points are (r, z), and may sit on r = 0 when the section reaches the axis."
            ),
        ),
    ]
    background: dict[str, float] = Field(
        default={}, description="Material outside every region (typically air or vacuum)."
    )
    boundaries: list[BoundarySpec] = Field(
        default=[],
        description=(
            "Named pieces of the boundary a load case can refer to (protocol 1.8, #85). "
            "Empty by default. The axis needs no entry to be treated as one — it is the "
            "natural condition — but naming it costs nothing new: `near` on axis `x` at 0.0."
        ),
    )

    @property
    def reaches_axis(self) -> bool:
        """Whether r = 0 is part of this section.

        A plain property rather than a computed field: it is a *reading* of `bounds` that an
        adapter wants, not a second thing on the wire that could disagree with the first.
        """
        return self.bounds[0] == 0.0

    @model_validator(mode="after")
    def _check(self) -> "Axisymmetric2D":
        if self.bounds[0] < 0.0:
            raise ValueError(
                f"rmin must be >= 0 for an axisymmetric section; got {self.bounds[0]}. The "
                "first coordinate is a radius — a payload with a negative one is a plane "
                "section that has been mislabelled, and solving it as a body of revolution "
                "would return a number rather than an error"
            )
        _check_region_map(
            self.bounds, self.regions, self.boundaries, on_axis=self.reaches_axis
        )
        return self


class Box3D(BaseModel):
    """An axis-aligned rectangular solid — the general filler."""

    type: Literal["box3d"] = "box3d"
    min: Point3D = Field(description="Lower corner as [x, y, z], in metres.")
    max: Point3D = Field(description="Upper corner as [x, y, z], in metres.")

    @model_validator(mode="after")
    def _check(self) -> "Box3D":
        if any(hi <= lo for lo, hi in zip(self.min, self.max, strict=True)):
            raise ValueError("box3d needs max strictly greater than min on every axis")
        return self


class Cylinder3D(BaseModel):
    """A circular cylinder, hollow when `inner_radius` is set.

    One member rather than a `cylinder3d` and a `tube3d`, because the difference between them
    is a number that has to be validated either way (`0 <= inner_radius < radius`) and not a
    different thing to say. A solid core and the wall around it are the same shape twice with
    that number changed, which is exactly the reading the helically-cut tube needs.
    """

    type: Literal["cylinder3d"] = "cylinder3d"
    base: Point3D = Field(description="Centre of the base face, as [x, y, z] in metres.")
    axis: Point3D = Field(
        default=(0.0, 0.0, 1.0),
        description="Direction of the axis; normalised on use, so only its direction matters.",
    )
    height: float = Field(gt=0.0, description="Length along `axis`, in metres.")
    radius: float = Field(gt=0.0, description="Outer radius, in metres.")
    inner_radius: float = Field(
        default=0.0,
        ge=0.0,
        description=(
            "Inner radius, in metres. Zero — the default — is a solid cylinder; anything "
            "larger makes a tube whose wall thickness is `radius - inner_radius`."
        ),
    )

    @model_validator(mode="after")
    def _check(self) -> "Cylinder3D":
        if self.inner_radius >= self.radius:
            raise ValueError(
                f"inner_radius ({self.inner_radius}) must be less than radius ({self.radius}); "
                "a tube whose bore reaches its outer surface has no wall"
            )
        _check_axis(self.axis, "cylinder3d")
        return self

    @property
    def thickness(self) -> float:
        """Wall thickness — a reading of the two radii, not a third number that could disagree."""
        return self.radius - self.inner_radius


class Helix3D(BaseModel):
    """A helical slot: a rectangular profile swept along a helix, meant to be cut away.

    The parameters are the ones a drawing of a spiral-cut tube carries — width, pitch and turn
    count — plus the radial band the cut passes through. It is almost always a `void` region:
    a helix as *material* is a spring, which is a legitimate thing to mesh and not what this
    was added for.

    ``width`` is measured **perpendicular to the helical path**, which is what the width of a
    cut is. That choice is load-bearing rather than cosmetic: it is what makes
    :attr:`land_width` — the conducting strip left between consecutive turns — computable
    here, and therefore what lets a slot that severs the body be refused at validation instead
    of discovered as a singular matrix.
    """

    type: Literal["helix3d"] = "helix3d"
    base: Point3D = Field(
        description="Point on the axis where the helix starts, as [x, y, z] in metres."
    )
    axis: Point3D = Field(
        default=(0.0, 0.0, 1.0),
        description="Direction the helix advances along; normalised on use.",
    )
    inner_radius: float = Field(
        ge=0.0, description="Inner radius of the radial band the cut sweeps through, in metres."
    )
    outer_radius: float = Field(
        gt=0.0, description="Outer radius of that band, in metres."
    )
    width: float = Field(
        gt=0.0,
        description=(
            "Slot width **perpendicular to the path**, in metres — the kerf of the cut, not "
            "its axial footprint."
        ),
    )
    pitch: float = Field(gt=0.0, description="Axial advance per full turn, in metres.")
    turns: float = Field(gt=0.0, description="Number of turns; fractional turns are allowed.")

    @model_validator(mode="after")
    def _check(self) -> "Helix3D":
        if self.inner_radius >= self.outer_radius:
            raise ValueError(
                f"helix3d inner_radius ({self.inner_radius}) must be less than outer_radius "
                f"({self.outer_radius})"
            )
        _check_axis(self.axis, "helix3d")
        if self.land_width <= 0.0:
            raise ValueError(
                f"a slot {self.width} m wide at pitch {self.pitch} m leaves no material "
                f"between consecutive turns (perpendicular turn spacing is "
                f"{self.turn_spacing:.6g} m): the cut severs the body into disconnected "
                "pieces. Narrow the slot, or open the pitch"
            )
        return self

    @property
    def mean_radius(self) -> float:
        """Radius of the helical path itself — the middle of the band the cut sweeps."""
        return 0.5 * (self.inner_radius + self.outer_radius)

    @property
    def path_length(self) -> float:
        """Length of one full turn, unrolled: the hypotenuse of circumference and pitch."""
        return math.hypot(2.0 * math.pi * self.mean_radius, self.pitch)

    @property
    def turn_spacing(self) -> float:
        """Perpendicular distance between consecutive turns of the path.

        An axial offset of one pitch, projected onto the in-surface direction normal to the
        path. Shorter than the pitch itself, and the difference is what makes a slot that
        looks comfortably narrower than the pitch still able to sever the body.
        """
        return self.pitch * 2.0 * math.pi * self.mean_radius / self.path_length

    @property
    def land_width(self) -> float:
        """Width of the material strip left between consecutive turns."""
        return self.turn_spacing - self.width


#: Discriminated union of the parametric solids a `regions3d` region can be.
#:
#: Parametric rather than a boundary representation, and that is what keeps protocol 1.8 and
#: 1.9 working in three dimensions: a face of a primitive is addressable *because* the protocol
#: constructed it. See [ADR 0006](../../docs/adr/0006-three-dimensions.md) decision 7 for why
#: an imported solid is not here.
Shape3D = Annotated[Box3D | Cylinder3D | Helix3D, Field(discriminator="type")]


class Region3D(BaseModel):
    """A named solid: a primitive, material properties, and whether it is filled or cut.

    :class:`Region2D` with one field added. ``material`` stays an open dict of scalars for the
    same reason it is one in two dimensions — the protocol names no physics, and one payload
    can carry the keys several solvers read.
    """

    name: str = Field(
        min_length=1, description="Unique within one geometry; used to label results."
    )
    shape: Shape3D = Field(description="The solid, with its bounding box inside `bounds`.")
    material: dict[str, float] = Field(
        default={},
        description=(
            "Solver-interpreted scalar properties, e.g. `sigma` (S/m) for conduction. Keys a "
            "solver does not recognise are ignored. Must be empty when `void` is set."
        ),
    )
    void: bool = Field(
        default=False,
        description=(
            "Cut this solid away instead of filling it (protocol 1.17). The precedent is "
            "`domain2d`, which cuts its obstacle out while `regions2d` fills — a helically "
            "cut tube needs both readings in one geometry, so it becomes a flag on the "
            "ordered list rather than a second list. Where in painter's order the cut sits "
            "is what the order is *for*."
        ),
    )

    @model_validator(mode="after")
    def _check(self) -> "Region3D":
        if self.void and self.material:
            raise ValueError(
                f"region {self.name!r} is void and also carries material "
                f"{sorted(self.material)}; properties on an absence describe nothing, and a "
                "payload with both was authored meaning one of the two"
            )
        return self


class Regions3D(BaseModel):
    """A box filled with solid material regions (protocol 1.17, #25).

    The third reading of the *filled region map* :class:`Regions2D` and
    :class:`Axisymmetric2D` already are — painter's order, later wins, unique names, an open
    scalar `material` dict, and a `background` whose meaning is the solver's choice rather
    than the protocol's.

    **What the kind buys is a refusal**, and it is depth. Every plane kind carries an unwritten
    "per unit depth" — unwritten because in two dimensions there is nowhere to write it — so a
    conduction solve over a `regions2d` returns a *sheet* resistance and a caller who meant a
    real body is neither able to say so nor told. A plane solver receiving this kind returns
    `422` instead. See [ADR 0006](../../docs/adr/0006-three-dimensions.md).

    Two rules of the plane map do **not** carry over, both deliberately:

    - regions are checked against `bounds` by their **bounding box**, not vertex by vertex,
      since a primitive has no vertices;
    - **partially overlapping solids are allowed.** In 2-D that is refused because meshers hang
      on the configuration and because the material assignment is ambiguous; in 3-D OCC's
      `fragment` resolves it deterministically and painter's order says which material wins.
      The rule lapsed on purpose — ADR 0006 decision 4.
    """

    type: Literal["regions3d"] = "regions3d"
    bounds: Bounds3D = Field(
        default=(-0.05, -0.05, 0.0, 0.05, 0.05, 0.1),
        description=(
            "Outer box as [xmin, ymin, zmin, xmax, ymax, zmax], in metres. Minima before "
            "maxima, continuing the 2-D order."
        ),
    )
    regions: Annotated[
        list[Region3D],
        Field(
            min_length=1,
            description=(
                "Solid regions in painter's order: where two overlap, the later one wins, and "
                "a `void` region cuts away everything placed before it."
            ),
        ),
    ]
    background: dict[str, float] = Field(
        default={},
        description=(
            "Material outside every region. What that means is the solver's choice, exactly "
            "as for `regions2d`: a conduction adapter does not solve it at all."
        ),
    )
    boundaries: list[BoundarySpec] = Field(
        default=[],
        description=(
            "Named pieces of the boundary a load case can refer to (protocol 1.8, #85). "
            "`part` (`outer`, `region:<name>`), `near` — including on `z` — and `box3d` "
            "resolve here; `points` and the plane `box` are refused."
        ),
    )

    @model_validator(mode="after")
    def _check(self) -> "Regions3D":
        _check_bounds_3d(self.bounds)
        names = [region.name for region in self.regions]
        if len(set(names)) != len(names):
            raise ValueError("region names must be unique")
        for region in self.regions:
            _check_inside_3d(region.shape, self.bounds, f"region {region.name!r}")
        if all(region.void for region in self.regions):
            raise ValueError(
                "every region in this geometry is void, so nothing is left to mesh; a solid "
                "needs at least one filled region for the cuts to be taken out of"
            )
        _check_boundaries(self.boundaries, [], dimension=3)
        return self


def _check_axis(axis: Point3D, what: str) -> None:
    """A direction has to have one. Zero length is the only way to fail."""
    if math.isclose(math.sqrt(sum(component * component for component in axis)), 0.0):
        raise ValueError(f"{what} axis must not be the zero vector; it names a direction")


def aabb(shape) -> Bounds3D:
    """Axis-aligned bounding box of a solid primitive, as `[xmin, ymin, zmin, xmax, ...]`.

    Used by validation here and by the adapters when sizing a mesh, so the answer to "how big
    is this thing" has one definition. Conservative for a helix — the swept profile is padded
    by its own width rather than projected — because a box that is slightly too large refuses
    nothing that should be accepted, while one that is slightly too small would.
    """
    if isinstance(shape, Box3D):
        return (*shape.min, *shape.max)
    direction = _normalised(shape.axis)
    if isinstance(shape, Cylinder3D):
        span, radius = shape.height, shape.radius
    else:  # Helix3D
        span, radius = shape.turns * shape.pitch + shape.width, shape.outer_radius
    end = tuple(
        start + component * span
        for start, component in zip(shape.base, direction, strict=True)
    )
    # The extent of a circle of radius r about an axis d, seen along coordinate i, is
    # r * sqrt(1 - d_i^2): zero when the axis points along i, full radius when perpendicular.
    swell = [radius * math.sqrt(max(0.0, 1.0 - component * component)) for component in direction]
    lower = tuple(min(a, b) - s for a, b, s in zip(shape.base, end, swell, strict=True))
    upper = tuple(max(a, b) + s for a, b, s in zip(shape.base, end, swell, strict=True))
    return (*lower, *upper)


def _normalised(axis: Point3D) -> Point3D:
    length = math.sqrt(sum(component * component for component in axis))
    return tuple(component / length for component in axis)


def _check_inside_3d(shape, bounds: Bounds3D, what: str) -> None:
    """The solid's bounding box lies strictly inside the domain box.

    By bounding box rather than by surface, which is the 3-D reading of the vertex rule the
    plane kinds apply: a primitive has no vertices to test, and its box is the thing both this
    check and a mesher can agree on. Slightly stricter than necessary for a cylinder placed in
    a corner, and that is the direction to err — background has to fit somewhere.
    """
    low = aabb(shape)[:3]
    high = aabb(shape)[3:]
    for index, name in enumerate("xyz"):
        if not (bounds[index] < low[index] and high[index] < bounds[index + 3]):
            raise ValueError(
                f"{what} extends to {name} = [{low[index]:g}, {high[index]:g}], outside the "
                f"domain bounds [{bounds[index]:g}, {bounds[index + 3]:g}]; a region's "
                "bounding box must lie strictly inside them"
            )


def _outlines_cross(a: list[Point2D], b: list[Point2D]) -> bool:
    """True if two polygon outlines properly cross (partial overlap, not nesting)."""
    for i in range(len(a)):
        for j in range(len(b)):
            if _properly_intersect(
                a[i], a[(i + 1) % len(a)], b[j], b[(j + 1) % len(b)]
            ):
                return True
    return False


#: Discriminated union of every geometry kind the protocol knows about.
#:
#: The horizontal coordinate means something different in the third member, and nothing but
#: the discriminator says so — which is exactly why it is a member rather than a convention
#: layered over `regions2d`. See :class:`Axisymmetric2D`.
#:
#: The fourth is the first with three coordinates, and the discriminator is again what carries
#: the claim: the first three members each stand for a body the payload cannot describe — a
#: slice per unit depth, or a revolution — and `regions3d` stands for the body itself. See
#: :class:`Regions3D` and [ADR 0006](../../docs/adr/0006-three-dimensions.md).
Geometry = Annotated[
    Domain2D | Regions2D | Axisymmetric2D | Regions3D, Field(discriminator="type")
]

#: How many coordinates a geometry's points have. One reading of the discriminator, so a
#: consumer never infers dimension from the presence of a field.
GEOMETRY_DIMENSION: dict[str, int] = {
    "domain2d": 2,
    "regions2d": 2,
    "axisymmetric2d": 2,
    "regions3d": 3,
}


def dimension_of(geometry) -> int:
    """Coordinate count for a geometry payload — 2 for every plane kind, 3 for a solid."""
    return GEOMETRY_DIMENSION[geometry.type]
