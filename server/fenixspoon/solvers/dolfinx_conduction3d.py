"""FEniCSx adapter: steady DC conduction through a solid.

Same physics as ``mock.conduction3d``:

    div( sigma grad V ) = 0 ,     J = -sigma grad V ,     R = dV^2 / P ,

and the same part — a helically cut conductive sleeve on a dielectric core (#25). What
differs is the modelling, and that difference is the point of shipping both: the mock unrolls
the wall and takes the potential as uniform through it, while this one meshes the solid and
lets the potential vary radially. Two independent discretisations of one problem agreeing is
the only evidence either is right rather than merely self-consistent, and where they
*disagree* is the ``developed_wall`` assumption the mock declares.

## The helical cut, and why it is built from prisms

OCC sweeps a profile along a wire with ``addPipe``, and for a helical spine every trihedron
gmsh offers scales the profile as it goes: a 3 mm section comes back spanning 100 mm. So the
slot is built as a **chain of straight prisms**, one per sampled segment of the helix, each
one an ``extrude`` — a pure translation, which has no frame to get wrong — of a rectangle this
module orients itself. Consecutive prisms are lengthened to overlap, because a chain with
hairline gaps between its links is exactly what turns a boolean cut into a mesh full of
slivers.

The approximation is that the slot is a polyline rather than a curve, and it is bounded by
``segments_per_turn``: the chord of one segment departs from the helix by
``r * (1 - cos(pi/n))``, which for a 9 mm sleeve is 77 micrometres at the default 24 segments a
turn and 173 at the coarse 16 — an order of magnitude under the mesh sizes worth using here
(1.2 to 1.6 mm), which is the comparison that matters, since a geometry error well below one
element is one the mesh cannot express anyway.

Registers only when ``dolfinx``, ``gmsh`` and ``mpi4py`` import cleanly. Tests live in
``tests/test_dolfinx_conduction3d.py`` (``pytest -m fenics``).
"""

import math

import dolfinx
import gmsh  # noqa: F401  - availability gate, see solvers/__init__.py
import numpy as np
import ufl
from dolfinx import fem
from dolfinx.fem.petsc import LinearProblem
from mpi4py import MPI
from pydantic import BaseModel, Field

from ..boundaries import predicate
from ..geometry import Box3D, Cylinder3D, Helix3D, Regions3D, aabb
from ._gmsh import gmsh_session
from .base import (
    Assumption,
    CapabilityExample,
    ProgressEvent,
    Solver,
    SolverContext,
    SolverResult,
)
from .declarations import (
    CONDUCTION_ASSUMPTIONS,
    CONDUCTION_CONDITIONS,
    CONDUCTION_METRICS,
    VTK_ARTIFACT,
)

# Shared with the mock half rather than written twice, the way `dolfinx_elasticity` shares the
# stress post-processing and `dolfinx_electrostatics` shares `EPS0`. It is the rule that decides
# *whether* a resistance exists to report, and a pair that answered that question two ways would
# be two capabilities pretending to be one.
from .mock_conduction3d import _two_terminal
from .registry import register

#: Fraction of a segment's length each prism is extended at both ends.
#:
#: The links of the chain have to overlap. Butting them end to end leaves a hairline gap on
#: the outside of every bend — geometrically tiny and fatal to the mesher, which sees a sliver
#: face rather than nothing at all.
_PRISM_OVERLAP = 0.25

def _conducting(geometry: Regions3D) -> list:
    """Regions this capability meshes: filled, and carrying a conductivity.

    A region without `sigma` — the dielectric core — is carried by the geometry and not
    meshed, which is the same decision ``dolfinx.heat2d`` makes about the fluid around a heat
    sink: it is not a material with a small coefficient, it is outside the problem. Meshing it
    would put a near-singular block in the matrix to describe a region no current enters.
    """
    regions = [
        region
        for region in geometry.regions
        if not region.void and float(region.material.get("sigma", 0.0)) > 0.0
    ]
    if not regions:
        raise ValueError(
            "no conducting region: this capability meshes the regions whose material declares "
            "`sigma` (S/m), and this geometry declares it nowhere. A dielectric core alone has "
            "nothing to conduct through"
        )
    return regions


def _add_solid(occ, shape, segments_per_turn: int) -> list[tuple[int, int]]:
    """One primitive as OCC dim-tags. A helix comes back as many; everything else as one."""
    if isinstance(shape, Box3D):
        span = [hi - lo for lo, hi in zip(shape.min, shape.max, strict=True)]
        return [(3, occ.addBox(*shape.min, *span))]
    if isinstance(shape, Cylinder3D):
        direction = _unit(shape.axis)
        vector = [component * shape.height for component in direction]
        outer = occ.addCylinder(*shape.base, *vector, shape.radius)
        if shape.inner_radius <= 0.0:
            return [(3, outer)]
        # The bore is lengthened at both ends so its end faces never land on the outer
        # cylinder's, which would leave two coincident faces for the mesher to reconcile.
        stretch = [component * 0.01 * shape.height for component in direction]
        bore = occ.addCylinder(
            *[base - reach for base, reach in zip(shape.base, stretch, strict=True)],
            *[component * 1.02 for component in vector],
            shape.inner_radius,
        )
        pieces, _ = occ.cut([(3, outer)], [(3, bore)])
        return pieces
    if isinstance(shape, Helix3D):
        return _helix_prisms(occ, shape, segments_per_turn)
    raise TypeError(f"not a solid primitive: {shape!r}")  # pragma: no cover - closed union


def _helix_prisms(occ, shape: Helix3D, segments_per_turn: int) -> list[tuple[int, int]]:
    """The helical band, as a chain of overlapping straight prisms.

    Each is a rectangle perpendicular to its own chord, extruded along it. The rectangle spans
    the radial band the cut passes through and the slot's width across the path — the same two
    numbers :func:`fenixspoon.boundaries.inside` tests against, so the meshed cut and the
    predicate that names its wall describe one solid.
    """
    direction = np.asarray(_unit(shape.axis))
    first, second = _frame(direction)
    base = np.asarray(shape.base, dtype=float)
    mean = shape.mean_radius
    half_radial = 0.5 * (shape.outer_radius - shape.inner_radius)

    segments = max(4, int(round(segments_per_turn * shape.turns)))

    def radial_at(fraction: float) -> np.ndarray:
        angle = 2.0 * math.pi * shape.turns * fraction
        return math.cos(angle) * first + math.sin(angle) * second

    def at(fraction: float) -> np.ndarray:
        return (
            base
            + mean * radial_at(fraction)
            + direction * (shape.turns * shape.pitch * fraction)
        )

    prisms: list[tuple[int, int]] = []
    for index in range(segments):
        start, end = at(index / segments), at((index + 1) / segments)
        chord = end - start
        length = float(np.linalg.norm(chord))
        along = chord / length
        # The radial direction at the segment's **midpoint**, and the midpoint is the whole of
        # why this needs no orthogonalisation: the chord's radial component is
        # `mean * (radial(f + df) - radial(f))`, and the midpoint radial is equally inclined to
        # both ends, so its dot product with the chord is exactly zero. Taken at either *end*
        # instead it is off by half the segment's turn — 13 degrees at the default 24 segments
        # a turn, which would come out as a slot a percent too narrow, since the width is
        # measured along the cross product below.
        radial = radial_at((index + 0.5) / segments)
        across = np.cross(along, radial)
        overlap = _PRISM_OVERLAP * length
        origin = start - overlap * along

        corners = [
            occ.addPoint(*(origin + sr * half_radial * radial + sa * 0.5 * shape.width * across))
            for sr, sa in ((1, 1), (1, -1), (-1, -1), (-1, 1))
        ]
        loop = occ.addCurveLoop(
            [occ.addLine(corners[i], corners[(i + 1) % 4]) for i in range(4)]
        )
        face = occ.addPlaneSurface([loop])
        extruded = occ.extrude([(2, face)], *(along * (length + 2.0 * overlap)))
        prisms += [entity for entity in extruded if entity[0] == 3]
    return prisms


def _unit(vector) -> list[float]:
    length = math.sqrt(sum(component * component for component in vector))
    return [component / length for component in vector]


def _frame(direction: np.ndarray):
    helper = np.array([1.0, 0.0, 0.0]) if abs(direction[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    first = np.cross(helper, direction)
    first /= np.linalg.norm(first)
    return first, np.cross(direction, first)


def _build_solid_mesh(geometry: Regions3D, mesh_size: float, segments_per_turn: int):
    """Mesh the conducting regions, less every void, one physical group per region.

    Painter's order is applied the way ``dolfinx.heat2d`` applies it in two dimensions: the
    regions are fragmented against each other and attribution walks the map ``fragment``
    returns in order, so a later region overwrites an earlier one where they overlap. The
    voids are cut afterwards, which is what makes a `void` region's position in the list mean
    "after everything before it" rather than "before everything".
    """
    regions = _conducting(geometry)
    with gmsh_session():
        occ = gmsh.model.occ

        solids = [_add_solid(occ, region.shape, segments_per_turn) for region in regions]
        flat = [entity for group in solids for entity in group]
        if len(flat) == 1:
            occ.synchronize()
            tag_of = {flat[0][1]: 1}
        else:
            pieces, piece_map = occ.fragment(flat[:1], flat[1:])
            occ.synchronize()
            tag_of = {tag: 0 for dim, tag in pieces if dim == 3}
            position = 0
            for index, region_solids in enumerate(solids, start=1):
                for _ in region_solids:
                    for dim, tag in piece_map[position]:
                        if dim == 3:
                            tag_of[tag] = index
                    position += 1

        cuts = [
            entity
            for region in geometry.regions
            if region.void
            for entity in _add_solid(occ, region.shape, segments_per_turn)
        ]
        if cuts:
            # One ordered list, used for the call *and* for reading the map back. `cut`
            # returns one entry per input entity in the order they were passed, so anything
            # that re-derives that order separately — sorting the dict, say — silently pairs a
            # fragment with the wrong region, and the only symptom is a `sigma` from the
            # neighbouring material.
            targets = [(3, tag) for tag in tag_of]
            remaining, cut_map = occ.cut(targets, cuts, removeObject=True, removeTool=True)
            occ.synchronize()
            survivors: dict[int, int] = {}
            # The map covers tools as well as objects; only the leading slice is ours.
            for (_, source), children in zip(targets, cut_map[: len(targets)], strict=True):
                for dim, tag in children:
                    if dim == 3:
                        survivors[tag] = tag_of[source]
            tag_of = survivors or {tag: 1 for dim, tag in remaining if dim == 3}

        if not tag_of:
            raise ValueError(
                "the cuts remove every conducting region; nothing is left to carry current"
            )
        by_tag: dict[int, list[int]] = {}
        for tag, group in tag_of.items():
            by_tag.setdefault(group, []).append(tag)
        if 0 in by_tag:
            raise ValueError("internal: a meshed fragment belongs to no region")
        for group, members in sorted(by_tag.items()):
            gmsh.model.addPhysicalGroup(3, members, tag=group)

        gmsh.option.setNumber("Mesh.MeshSizeMax", mesh_size)
        gmsh.option.setNumber("Mesh.MeshSizeMin", mesh_size / 4.0)
        gmsh.model.mesh.generate(3)
        from dolfinx.io.gmsh import model_to_mesh

        data = model_to_mesh(gmsh.model, MPI.COMM_WORLD, 0, gdim=3)
        if hasattr(data, "mesh"):
            return data.mesh, data.cell_tags, regions
        return data[0], data[1], regions


@register
class DolfinxConduction3D(Solver):
    """Steady DC conduction through a meshed solid, on a `regions3d` geometry."""

    name = "dolfinx.conduction3d"
    title = "DC conduction (3-D, FEniCSx)"
    description = (
        "Steady conduction through the conducting regions of a `regions3d` geometry, with "
        "helical and other voids cut away. Solved with dolfinx (P1 tetrahedra, LU) on a Gmsh "
        "mesh of the solid. Reports end-to-end resistance."
    )
    geometry_types = ["regions3d"]
    physics = "electrical-conduction"
    availability = "fenicsx"
    requires = ["dolfinx", "gmsh", "mpi4py", "petsc4py"]
    version = "1"
    deterministic = True

    metrics = CONDUCTION_METRICS
    assumptions = [
        *CONDUCTION_ASSUMPTIONS,
        # The counterpart of the mock's `developed_wall`, and the reason this pair does not
        # declare identical assumptions: the difference between them *is* a modelling claim,
        # so it is declared on both sides rather than mentioned in one prose docstring.
        Assumption(
            name="developed_wall",
            statement=(
                "Not assumed. The solid is meshed and the potential varies through the wall, "
                "so current crowding at a slot corner and any radial variation are in the "
                "answer. `mock.conduction3d` solves the same part on its unrolled surface "
                "and is the faster approximation to this."
            ),
        ),
    ]
    conditions = CONDUCTION_CONDITIONS
    artifacts = [VTK_ARTIFACT]

    class Params(BaseModel):
        mesh_size: float = Field(
            default=1.2e-3,
            gt=0.0,
            description=(
                "Target element size in metres. **This is the parameter that decides whether "
                "the answer is right**: a slot narrower than one element is a slot the mesh "
                "does not separate, so it must be comfortably below the slot width."
            ),
        )
        segments_per_turn: int = Field(
            default=24,
            ge=6,
            le=180,
            description=(
                "Straight prisms per turn of a helical cut. The chord departs from the true "
                "helix by `r * (1 - cos(pi/n))` — 77 micrometres at the default for a 9 mm "
                "mean radius, against a mesh size of about 1.2 mm — so this is a geometry "
                "tolerance rather than a mesh density, and raising it past the point where "
                "the deviation is well under one element buys nothing."
            ),
        )
        voltage: float = Field(
            default=1.0,
            description=(
                "Potential difference across the automatic terminals, in volts. Ignored when "
                "a load case names the boundaries itself."
            ),
        )
        degree: int = Field(
            default=1, ge=1, le=2, description="Lagrange element degree for the potential."
        )
        write_vtk: bool = Field(
            default=False, description="Also write `solution.vtk` for ParaView."
        )

    examples = [
        CapabilityExample(
            title="spiral-cut sleeve",
            description="The part this capability was written for; a minute or two of meshing.",
            params={"mesh_size": 1.2e-3, "segments_per_turn": 24},
        ),
        CapabilityExample(
            title="coarse mesh",
            description=(
                "The coarsest mesh that still separates a half-millimetre slot. Below this "
                "the resistance falls toward the uncut tube's, which is a wrong answer rather "
                "than an imprecise one."
            ),
            params={"mesh_size": 1.6e-3, "segments_per_turn": 16},
        ),
    ]

    @classmethod
    def estimate_cells(cls, geometry, params: "DolfinxConduction3D.Params") -> int | None:
        """Bounding-box volume over element volume, which errs high on both counts.

        The box is bigger than the solid and a regular tetrahedron of edge `h` has volume
        `h^3 / (6 sqrt 2)`, so this over-counts — the direction :meth:`Solver.estimate_cells`
        asks for, and the direction that matters most for the first result kind whose inline
        payload can be tens of megabytes (ADR 0006).
        """
        volume = 0.0
        for region in geometry.regions:
            if region.void or "sigma" not in region.material:
                continue
            box = aabb(region.shape)
            volume += abs(
                (box[3] - box[0]) * (box[4] - box[1]) * (box[5] - box[2])
            )
        if volume <= 0.0:
            return None
        return int(volume * 6.0 * math.sqrt(2.0) / params.mesh_size**3)

    def solve(
        self, geometry: Regions3D, params: "DolfinxConduction3D.Params", ctx: SolverContext
    ) -> SolverResult:
        ctx.progress(ProgressEvent(iteration=0, total=4, message="meshing with Gmsh"))
        msh, cell_tags, regions = _build_solid_mesh(
            geometry, params.mesh_size, params.segments_per_turn
        )
        ctx.check_cancelled()

        space = fem.functionspace(msh, ("Lagrange", params.degree))
        conductivity = _cell_conductivity(msh, cell_tags, regions)

        ctx.progress(ProgressEvent(iteration=1, total=4, message="applying the terminals"))
        held, levels = _dirichlet(geometry, msh, space, params, ctx)
        span = (max(levels) - min(levels)) if levels else 0.0
        if len(held) < 2 or span <= 0.0:
            raise ValueError(
                "the terminals are all at one potential, so no current flows. A conduction "
                "solve needs two different potentials — name a second boundary in the load "
                "case, or leave the load case out and the two ends of the body are used"
            )

        ctx.progress(ProgressEvent(iteration=2, total=4, message="solving"))
        trial = ufl.TrialFunction(space)
        test = ufl.TestFunction(space)
        # The scalar type rather than a bare float: dolfinx builds against real or complex
        # PETSc, and a raw Python float is not accepted in a complex build.
        weak = conductivity * ufl.inner(ufl.grad(trial), ufl.grad(test)) * ufl.dx
        load = fem.Constant(msh, dolfinx.default_scalar_type(0.0)) * test * ufl.dx
        petsc_options = {"ksp_type": "preonly", "pc_type": "lu"}
        try:
            problem = LinearProblem(
                weak, load, bcs=held,
                petsc_options=petsc_options,
                petsc_options_prefix="fenixspoon_conduction3d_",
            )
        except TypeError:  # older dolfinx without the prefix keyword
            problem = LinearProblem(weak, load, bcs=held, petsc_options=petsc_options)
        solved = problem.solve()
        # Newer dolfinx returns `(uh, converged_reason, iterations)`; older ones the function.
        potential = solved[0] if isinstance(solved, tuple) else solved

        ctx.progress(ProgressEvent(iteration=3, total=4, message="reducing"))
        power = float(
            fem.assemble_scalar(
                fem.form(
                    conductivity
                    * ufl.inner(ufl.grad(potential), ufl.grad(potential))
                    * ufl.dx
                )
            )
        )
        metrics, warnings = _two_terminal(power, np.asarray(levels, dtype=float))
        metrics["power"] = power

        # The P1 view of the solution: the nodes a `mesh3d` payload carries. On a degree-2
        # space this discards the mid-edge values, which is a serialisation decision rather
        # than a loss — `mesh3d` cells are four-node tetrahedra, the protocol has no quadratic
        # result kind, and every metric above was taken from the quadratic solution before
        # this point.
        #
        # Reading the payload off the *solve* space instead is the bug this replaces: it emits
        # one coordinate per dof, so a degree-2 run carries six nodes per cell that no
        # tetrahedron references, and a `current_density` array shorter than `points` — which
        # `Mesh3DData` refuses outright. Raised by review on #110.
        linear = fem.functionspace(msh, ("Lagrange", 1))
        points, tets, _ = _p1_solid_data(linear, fem.Function(linear))
        nodal = fem.Function(linear)
        nodal.interpolate(potential)
        values = np.asarray(nodal.x.array.real, dtype=float)[: len(points)]
        density = _nodal_current_density(msh, potential, conductivity, len(points))

        if params.write_vtk:
            _write_vtk_tets(
                ctx.artifact("solution.vtk"),
                points,
                tets,
                {"V": values, "current_density": density},
            )

        low = points.min(axis=0)
        high = points.max(axis=0)
        data = {
            "bounds": [*(float(v) for v in low), *(float(v) for v in high)],
            "points": points.tolist(),
            "tets": tets.tolist(),
            "point_fields": {
                "V": values.tolist(),
                "current_density": density.tolist(),
            },
        }
        ctx.progress(ProgressEvent(iteration=4, total=4, message="done"))
        return SolverResult(
            kind="mesh3d",
            data=data,
            stats={
                "cells": float(msh.topology.index_map(msh.topology.dim).size_local),
                "dofs": float(space.dofmap.index_map.size_local),
            },
            metrics=metrics,
            warnings=warnings,
            # A direct LU factorisation does not iterate toward a tolerance, so `converged`
            # is True by construction and there is no residual to report.
            converged=True,
        )


def _cell_conductivity(msh, cell_tags, regions):
    """A DG0 field holding each region's `sigma` on its own cells.

    DG0 has one degree of freedom per cell in cell order, so a cell index from `cell_tags` is
    the dof index — which is why this needs no dofmap walk, and why it would be wrong for any
    other element.
    """
    space = fem.functionspace(msh, ("DG", 0))
    field = fem.Function(space)
    # The first region's value as the floor rather than zero: a cell the tags somehow missed
    # then conducts like the bulk instead of turning the matrix singular, and a mis-tagged
    # mesh shows up as a wrong number in a cross-validation rather than as a solver crash
    # nobody can read.
    field.x.array[:] = float(regions[0].material["sigma"])
    if cell_tags is None:
        return field
    for index, region in enumerate(regions, start=1):
        cells = cell_tags.find(index)
        if cells.size:
            field.x.array[cells] = float(region.material["sigma"])
    return field


def _dirichlet(geometry: Regions3D, msh, space, params, ctx):
    """The held boundaries, as dolfinx conditions, and the potentials they impose.

    A load case wins outright when it names any boundary carrying `voltage`; mixing it with
    the automatic ends would hand a caller who named one terminal a second one they did not
    ask for, silently closing a circuit they meant to leave open. Same rule as the mock, and
    stated in both places because a pair that disagreed about it would answer two problems.
    """
    named = [
        (name, applied["voltage"])
        for name, applied in ctx.conditions.items()
        if "voltage" in applied
    ]
    if not named:
        named = _automatic_terminals(geometry, msh, params)

    conditions = []
    values = []
    for locator, value in named:
        facets = _locate(msh, locator, geometry)
        dofs = fem.locate_dofs_topological(space, msh.topology.dim - 1, facets)
        conditions.append(fem.dirichletbc(dolfinx.default_scalar_type(value), dofs, space))
        values.append(float(value))
    return conditions, values


def _locate(msh, locator, geometry):
    from dolfinx import mesh as dmesh

    test = locator if callable(locator) else predicate(geometry, locator)
    return dmesh.locate_entities_boundary(msh, msh.topology.dim - 1, test)


def _automatic_terminals(geometry: Regions3D, msh, params):
    """The two extreme faces of the meshed solid along the conductor's own axis.

    Read off the mesh rather than off the geometry, so a body whose ends the cuts reshaped
    still gets terminals on the metal that is actually there.
    """
    shape = _conducting(geometry)[0].shape
    direction = np.asarray(_unit(getattr(shape, "axis", (0.0, 0.0, 1.0))))
    coordinates = msh.geometry.x
    along = coordinates @ direction
    low, high = float(along.min()), float(along.max())
    tolerance = 1e-6 * max(high - low, 1e-12)

    def at_low(x):
        return np.abs(direction @ np.asarray(x, dtype=float) - low) <= tolerance

    def at_high(x):
        return np.abs(direction @ np.asarray(x, dtype=float) - high) <= tolerance

    return [(at_low, params.voltage), (at_high, 0.0)]


def _p1_solid_data(space, potential):
    """Extract the P1 tetrahedral mesh in dof ordering: points (N,3), tets (M,4), V (N,).

    ``space`` must be a **P1** space: `mesh3d` cells are four-node tetrahedra, so the
    connectivity and the coordinates have to come from the space that has exactly those four
    dofs per cell. Handed a higher-order space it would silently emit the interior dofs as
    unreferenced nodes.
    """
    points = space.tabulate_dof_coordinates()[:, :3].copy()
    msh = space.mesh
    cells = msh.topology.index_map(msh.topology.dim).size_local
    tets = np.asarray([space.dofmap.cell_dofs(c)[:4] for c in range(cells)], dtype=np.int64)
    values = np.asarray(potential.x.array.real, dtype=float)[: len(points)]
    return points, tets, values


def _nodal_current_density(msh, potential, conductivity, count):
    """`|J| = sigma |grad V|` interpolated to the nodes.

    The gradient of a P1 field is constant per cell, so it is projected into a P1 space to get
    a nodal value — the 3-D counterpart of the area-weighted averaging ``_nodal_speed`` does
    on a triangulation, done by dolfinx rather than by hand because in three dimensions the
    hand-rolled version is where a sign error would hide.
    """
    target = fem.functionspace(msh, ("Lagrange", 1))
    magnitude = fem.Function(target)
    expression = fem.Expression(
        conductivity * ufl.sqrt(ufl.inner(ufl.grad(potential), ufl.grad(potential))),
        target.element.interpolation_points,
    )
    magnitude.interpolate(expression)
    return np.asarray(magnitude.x.array.real, dtype=float)[:count]


def _write_vtk_tets(path, points, tets, fields) -> None:
    """Legacy-VTK UNSTRUCTURED_GRID of tetrahedra (opens directly in ParaView)."""
    with open(path, "w") as handle:
        handle.write("# vtk DataFile Version 3.0\nfenixspoon mesh3d result\nASCII\n")
        handle.write("DATASET UNSTRUCTURED_GRID\n")
        handle.write(f"POINTS {len(points)} double\n")
        np.savetxt(handle, points, fmt="%.9g")
        handle.write(f"CELLS {len(tets)} {len(tets) * 5}\n")
        np.savetxt(handle, np.column_stack([np.full(len(tets), 4), tets]), fmt="%d")
        handle.write(f"CELL_TYPES {len(tets)}\n")
        np.savetxt(handle, np.full(len(tets), 10), fmt="%d")  # 10 = VTK_TETRA
        handle.write(f"POINT_DATA {len(points)}\n")
        for name, values in fields.items():
            handle.write(f"SCALARS {name} double 1\nLOOKUP_TABLE default\n")
            np.savetxt(handle, np.asarray(values), fmt="%.9g")
