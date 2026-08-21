"""Mock solver: steady DC conduction through a solid, on the developed wall of a tube.

Solves the conduction equation for the electric potential,

    div( sigma grad V ) = 0 ,     J = -sigma grad V ,     R = dV^2 / P ,

on the ``regions3d`` geometry kind (#25, protocol 1.17). The motivating part is a
**helically cut conductive sleeve**: a tube of known radius, wall thickness and length with a
spiral slot of known width, pitch and turn count taken out of it, wrapped around a dielectric
core. Its end-to-end resistance is the number it is designed to hit.

## What makes this a mock, stated plainly

A cylinder is a *developable* surface: unroll the wall flat and the geometry is undistorted,
the helical slot becomes a family of parallel straight lines, and the conduction problem on
the unrolled rectangle is the same problem — provided the seam is treated as periodic, which
it is here. That is exact.

What is **not** exact is that the potential is taken to be uniform through the wall
thickness, so the solve is two-dimensional and the third dimension enters only as a factor in
the conductance. That is the ``developed_wall`` assumption below, and it is the whole
difference between this adapter and ``dolfinx.conduction3d``: the FEniCSx one meshes the
solid and lets the potential vary radially. The two agree to a fraction of a percent while
the wall is thin against the radius, which is what the cross-validation test asserts and what
makes the comparison worth running rather than tautological.

The result is nonetheless a real ``mesh3d``: the unrolled lattice is wrapped back onto the
cylinder and extruded through the wall, so what comes back is a tetrahedral mesh of the
actual part, with the slot genuinely absent from it rather than masked.

## Where the geometry is read

Region membership goes through :func:`fenixspoon.boundaries.inside` — the same function that
resolves a named boundary and the same one ``over_region`` uses. Three consumers, one
definition of what "inside the slot" means, for the reason ``spanned_edges`` is one function
in two dimensions: two implementations of one containment rule is how they come to disagree,
and the disagreement would be a picture with metal where the answer had a gap.

Material keys read from the geometry (everything else ignored):

- ``sigma`` — electrical conductivity in S/m. **Its presence is what marks a region as the
  conductor.** A region without it — the dielectric core — is carried in the geometry and not
  solved, exactly as ``mock.heat2d`` carries a background it does not solve.

Where the potential is held, in precedence order:

- **A named boundary with a ``voltage`` condition** (#85), which is the general answer and the
  one a load case gives.
- Failing that, the two **end faces of the conductor** along its own axis, at ``voltage`` and
  zero. Not a guess about an ambiguous geometry: a tube has exactly two ends, and refusing to
  run without a load case would make the capability undemonstrable.

**One consequence of solving on the developed wall is worth knowing before writing a load
case.** The lattice lives on the *mid-surface* of the wall, not through it, so a `part:
region:<name>` selector bites only where that surface meets the region's boundary — which for a
tube is the two end caps. A tap partway along wants `near` on the axial coordinate rather than
an intersection with `part`, which would select nothing and leave the condition out of the
assembly. `dolfinx.conduction3d` meshes the solid and has no such restriction.
"""

import numpy as np
from pydantic import BaseModel, Field

from ..boundaries import inside, predicate
from ..geometry import Cylinder3D, Helix3D, Regions3D
from .base import (
    Assumption,
    CapabilityExample,
    ConvergenceSpec,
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
from .registry import register

#: Conjugate gradients rather than the red-black relaxation the plane mocks use, and the
#: geometry is the reason. A helically cut sleeve is a conductor whose length along the
#: current path is hundreds of times its width; relaxation spreads information one cell per
#: sweep, so it would need tens of thousands of sweeps to notice that the two ends are
#: connected. CG walks the whole path in an iteration.
#:
#: ``on_failure="fail"``, which is the harder of the two choices 1.16 offers and the right one
#: here: the operator is linear, so an unconverged iterate is not a coarse answer, it is a
#: potential field that does not satisfy the equation — and a resistance read off one would be
#: a plausible number with nothing behind it.
CONDUCTION_CONVERGENCE = ConvergenceSpec(
    method="conjugate-gradient",
    measures="residual of the discrete conduction operator, relative to the terminal load",
    unit="1",
    default_tolerance=1e-10,
    on_failure="fail",
)


def _tube(geometry: Regions3D) -> tuple[object, dict[str, float]]:
    """The conducting region, and its material. Raises if the geometry has none.

    A `sigma` key is what makes a region the conductor, so a geometry that declares none is
    refused rather than solved as a dielectric brick — the answer to "what is the resistance
    of a part with no conductor in it" is a question, not infinity.
    """
    for region in geometry.regions:
        if not region.void and "sigma" in region.material:
            return region, region.material
    raise ValueError(
        "no conducting region: this capability solves for the potential in the region whose "
        "material declares `sigma` (S/m), and this geometry declares it nowhere. The "
        "dielectric core is carried and not solved, so a geometry of core alone has nothing "
        "to conduct through"
    )


def _voids(geometry: Regions3D) -> list:
    return [region.shape for region in geometry.regions if region.void]


def _frame(direction: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Two unit vectors completing `direction` into a right-handed frame."""
    helper = np.array([1.0, 0.0, 0.0]) if abs(direction[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    first = np.cross(helper, direction)
    first /= np.linalg.norm(first)
    return first, np.cross(direction, first)


def wrap(
    shape: Cylinder3D, arc: np.ndarray, axial: np.ndarray, radius: np.ndarray
) -> np.ndarray:
    """Unrolled coordinates back onto the cylinder, as a `(3, N)` array of real points.

    ``arc`` is the circumferential coordinate as a *length*, so the unrolled rectangle has
    the same metric as the surface it came from and a slot's width means the same thing in
    both pictures. That is the whole reason the developed problem is the right one, and
    dividing by the radius here is where it is cashed in.
    """
    direction = np.asarray(shape.axis, dtype=float)
    direction = direction / np.linalg.norm(direction)
    first, second = _frame(direction)
    angle = arc / shape.radius
    base = np.asarray(shape.base, dtype=float)[:, None]
    return (
        base
        + direction[:, None] * axial
        + radius * (first[:, None] * np.cos(angle) + second[:, None] * np.sin(angle))
    )


@register
class MockConduction3D(Solver):
    """Steady DC conduction through a helically cut tube, solved on its developed wall."""

    name = "mock.conduction3d"
    title = "DC conduction (3-D, mock)"
    description = (
        "Steady conduction through a solid of revolution with helical cuts, solved on the "
        "developed (unrolled) wall in pure NumPy. Reports end-to-end resistance."
    )
    geometry_types = ["regions3d"]
    physics = "electrical-conduction"
    availability = "mock"
    requires = ["numpy"]
    version = "1"
    deterministic = True

    metrics = CONDUCTION_METRICS
    assumptions = [
        *CONDUCTION_ASSUMPTIONS,
        # The one assumption that is this adapter's alone, and the one that separates it from
        # the FEniCSx solve of the same name. Declared rather than mentioned in prose because
        # a caller comparing the pair needs to be able to read *why* they differ.
        Assumption(
            name="developed_wall",
            statement=(
                "The potential is taken as uniform through the wall thickness, so the solve "
                "runs on the unrolled cylindrical surface rather than through the solid. "
                "Exact for the geometry — a cylinder is developable — and an approximation "
                "for the physics, good while the wall is thin against the radius. Radial "
                "variation of the current, and any crowding through the thickness at a slot "
                "corner, is absent. `dolfinx.conduction3d` solves the same part without it."
            ),
            quantity="wall_thickness_over_radius",
            limit=0.2,
            comparator="<",
        ),
    ]
    conditions = CONDUCTION_CONDITIONS
    artifacts = [VTK_ARTIFACT]
    convergence = CONDUCTION_CONVERGENCE

    class Params(BaseModel):
        around: int = Field(
            default=64,
            ge=8,
            le=2048,
            description=(
                "Lattice points around the circumference. Usually the *cheap* direction: a "
                "helix of any ordinary pitch is nearly circumferential, so its slot is wide "
                "here and the structure that needs resolving is axial."
            ),
        )
        along: int = Field(
            default=480,
            ge=8,
            le=4096,
            description=(
                "Lattice points along the axis, from one terminal to the other. This is the "
                "direction a helical slot is narrow in, and too few is refused rather than "
                "solved — see the message, which computes the minimum for the geometry sent."
            ),
        )
        layers: int = Field(
            default=2,
            ge=1,
            le=8,
            description=(
                "Element layers through the wall thickness. The solve does not use them — "
                "the potential is uniform through the wall here — so they buy a mesh a "
                "viewer can cut, not accuracy. One is honest; two looks like a wall."
            ),
        )
        voltage: float = Field(
            default=1.0,
            description=(
                "Potential difference applied across the automatic terminals, in volts. "
                "Ignored when a load case names the boundaries itself."
            ),
        )
        tolerance: float = Field(
            default=1e-10, gt=0.0, description="Relative residual the iteration stops at."
        )
        max_iterations: int = Field(
            default=20000, ge=1, description="Iteration cap; reaching it is a failed solve."
        )
        write_vtk: bool = Field(
            default=False, description="Also write `solution.vtk` for ParaView."
        )

    examples = [
        CapabilityExample(
            title="spiral-cut sleeve",
            description=(
                "The part this capability was written for: a 24-turn slot in a 2 mm wall. "
                "Runs in a few seconds."
            ),
            params={"around": 180, "along": 140, "voltage": 1.0},
        ),
        CapabilityExample(
            title="fast preview",
            description="Coarse lattice for wiring up a page; the resistance is within a percent.",
            params={"around": 96, "along": 72, "layers": 1},
        ),
    ]

    @classmethod
    def estimate_cells(cls, geometry, params: "MockConduction3D.Params") -> int | None:
        """Six tetrahedra per lattice cell, before the slot removes any.

        A deliberate over-estimate, which is the direction :meth:`Solver.estimate_cells` asks
        for: the slot only ever takes cells away. It matters more here than it has for any
        previous adapter, because `FENIXSPOON_MAX_CELLS` is the only thing standing between a
        caller and a multi-megabyte inline payload (ADR 0006).
        """
        return params.around * (params.along - 1) * params.layers * 6

    def solve(
        self, geometry: Regions3D, params: "MockConduction3D.Params", ctx: SolverContext
    ) -> SolverResult:
        region, material = _tube(geometry)
        shape = region.shape
        if not isinstance(shape, Cylinder3D):
            raise ValueError(
                f"the conducting region {region.name!r} is a {shape.type!r}; this mock unrolls "
                "a cylindrical wall, so it solves a `cylinder3d` conductor. "
                "`dolfinx.conduction3d` meshes the solid and takes any of them"
            )
        sigma = float(material["sigma"])
        if sigma <= 0.0:
            raise ValueError(
                f"region {region.name!r} declares sigma = {sigma}; a conductivity must be "
                "positive, and zero describes the dielectric this capability does not solve"
            )

        ctx.progress(ProgressEvent(iteration=0, message="developing the wall"))
        mid = 0.5 * (shape.inner_radius + shape.radius)
        arc = np.linspace(0.0, 2.0 * np.pi * mid, params.around, endpoint=False)
        axial = np.linspace(0.0, shape.height, params.along)
        grid_arc, grid_axial = np.meshgrid(arc, axial)  # (along, around)

        surface = wrap(
            shape,
            grid_arc.ravel()[None, :],
            grid_axial.ravel()[None, :],
            np.full((1, grid_arc.size), mid),
        )
        conducting = inside(shape, surface)
        for void in _voids(geometry):
            conducting &= ~inside(void, surface)
        conducting = conducting.reshape(grid_arc.shape)
        if not conducting.any():
            raise ValueError(
                "the cuts remove every point of the conductor's wall; nothing is left to "
                "carry current"
            )

        held, potential = self._terminals(geometry, shape, params, ctx, surface, grid_arc.shape)
        held &= conducting
        if len(np.unique(potential[held])) < 2:
            raise ValueError(
                "the terminals are all at one potential, so no current flows. A conduction "
                "solve needs two different potentials — name a second boundary in the load "
                "case, or leave the load case out and the two ends of the tube are used"
            )

        ctx.progress(ProgressEvent(iteration=0, message="solving the potential"))
        spacing_arc = float(arc[1] - arc[0])
        spacing_axial = float(axial[1] - axial[0])
        self._check_resolves_cuts(geometry, shape, spacing_arc, spacing_axial)
        values, iterations, residual, converged = _solve_potential(
            conducting,
            held,
            potential,
            spacing_arc,
            spacing_axial,
            params.tolerance,
            params.max_iterations,
            ctx,
        )

        thickness = shape.thickness
        power = sigma * thickness * _dirichlet_energy(
            values, conducting, spacing_arc, spacing_axial
        )
        metrics, warnings = _two_terminal(power, potential[held])
        metrics["power"] = power

        ctx.progress(ProgressEvent(iteration=iterations, message="wrapping the mesh"))
        density = _current_density(values, conducting, spacing_arc, spacing_axial, sigma)
        data = _wrap_mesh(shape, arc, axial, conducting, values, density, params.layers)

        if params.write_vtk:
            _write_vtk(ctx.artifact("solution.vtk"), data)

        return SolverResult(
            kind="mesh3d",
            data=data,
            stats={
                "cells": float(len(data["tets"])),
                "dofs": float(int(conducting.sum())),
                "iterations": float(iterations),
            },
            metrics={**metrics, "current_density_max": float(max(density.max(), 0.0))},
            warnings=warnings,
            converged=converged,
            residual=residual,
            iterations=iterations,
        )

    @staticmethod
    def _check_resolves_cuts(geometry, shape, spacing_arc, spacing_axial) -> None:
        """Refuse a lattice too coarse to block the cut it is meant to be interrupted by.

        **This is the refusal this adapter exists to make.** A five-point stencil carries
        current along lattice lines, so a slot thinner than the spacing has nodes on both
        sides of it that are directly connected: the solve runs, converges, and reports the
        resistance of a *tube* rather than of a spiral — 60x low on the part that motivated
        this capability, with nothing in the output to say so.

        A slot is a band of a given width measured perpendicular to its path; unrolled, its
        extent along each lattice axis is that width divided by the direction cosine, which
        for a helix is the pitch and the circumference over the path length. Both directions
        have to be blocked, since a lattice path crossing the band uses an edge of one or the
        other.

        Two intervals rather than one: at one, whether a node lands inside the band depends on
        where the band happens to start.
        """
        for void in _voids(geometry):
            if not isinstance(void, Helix3D):
                continue
            circumference = 2.0 * np.pi * void.mean_radius
            across_axial = void.width * void.path_length / circumference
            across_arc = void.width * void.path_length / void.pitch
            needed_along = int(np.ceil(2.0 * shape.height / across_axial)) + 1
            needed_around = int(np.ceil(2.0 * circumference / across_arc))
            if across_axial < 2.0 * spacing_axial or across_arc < 2.0 * spacing_arc:
                raise ValueError(
                    f"the lattice cannot resolve the slot {void.type!r} cuts: it spans "
                    f"{across_axial * 1e3:.3g} mm axially and {across_arc * 1e3:.3g} mm "
                    f"around, against a spacing of {spacing_axial * 1e3:.3g} mm and "
                    f"{spacing_arc * 1e3:.3g} mm. Current would cross the gap along lattice "
                    f"lines and the resistance would come back far too low, with nothing in "
                    f"the answer to say so. Use at least along={needed_along}, "
                    f"around={needed_around} — note they need not be equal: a helix of this "
                    f"pitch is nearly circumferential, so almost all of the structure is in "
                    f"the axial direction"
                )

    def _terminals(self, geometry, shape, params, ctx, surface, grid_shape):
        """Which lattice points are held, and at what potential.

        A load case wins outright when it names any boundary carrying `voltage`: mixing it
        with the automatic ends would let a caller who named one terminal get a second one
        they did not ask for, silently completing a circuit they meant to leave open.
        """
        held = np.zeros(grid_shape, dtype=bool)
        potential = np.zeros(grid_shape)
        named = [
            (name, applied["voltage"])
            for name, applied in ctx.conditions.items()
            if "voltage" in applied
        ]
        if named:
            for name, value in named:
                mask = predicate(geometry, name)(surface).reshape(grid_shape)
                potential[mask] = float(value)
                held |= mask
            return held, potential

        direction = np.asarray(shape.axis, dtype=float)
        direction = direction / np.linalg.norm(direction)
        along = direction @ (surface - np.asarray(shape.base, dtype=float)[:, None])
        tolerance = 1e-9 * shape.height
        low = (along <= tolerance).reshape(grid_shape)
        high = (along >= shape.height - tolerance).reshape(grid_shape)
        potential[low] = float(params.voltage)
        potential[high] = 0.0
        return low | high, potential


def _two_terminal(power: float, held: np.ndarray) -> tuple[dict[str, float], list[str]]:
    """`resistance`, `current` and `voltage_drop` — but only where they mean something.

    `R = dV^2 / P` is the resistance **between two terminals**. Hold a third node at a third
    potential and the same arithmetic still produces a number, and that number is not the
    resistance of anything: the power is the sum over every path in the network, while
    `max - min` describes only the outermost pair.

    So a model with more than two distinct potentials gets the field, the dissipation, and a
    sentence saying why the other three are absent. That is the shape `mock.electrostatics_axi2d`
    already uses for a capacitance it cannot report, and it is the same argument
    `Assumption.excludes` makes: a definite *no* a caller can act on beats a plausible number.
    """
    levels = np.unique(held)
    drop = float(levels.max() - levels.min())
    if len(levels) > 2:
        return {}, [
            f"{len(levels)} distinct potentials are held in this model, so there is no "
            "end-to-end resistance to report: `R = dV^2 / P` describes a two-terminal part, "
            "and here the dissipation is spread over more paths than that span. The field and "
            "`power` are unaffected"
        ]
    if drop <= 0.0 or power <= 0.0:  # pragma: no cover - refused before the solve
        return {}, ["no current flows in this model, so there is no resistance to report"]
    current = power / drop
    return {"resistance": drop / current, "current": current, "voltage_drop": drop}, []


def _neighbours(conducting: np.ndarray) -> tuple[np.ndarray, ...]:
    """Which of the four in-surface neighbours of each point also conducts.

    The circumferential axis wraps — that is the seam of the unrolled wall, and treating it as
    an edge would leave the tube slit lengthwise and report a resistance for a different part.
    The axial axis does not wrap, and a missing neighbour there is a free surface: no flux,
    which is what a slot wall and the two ends between the terminals both need.
    """
    up = np.roll(conducting, -1, axis=0) & conducting
    up[-1] = False
    down = np.roll(conducting, 1, axis=0) & conducting
    down[0] = False
    right = np.roll(conducting, -1, axis=1) & conducting
    left = np.roll(conducting, 1, axis=1) & conducting
    return up, down, left, right


def _apply(
    values: np.ndarray, conducting: np.ndarray, spacing_arc: float, spacing_axial: float
) -> np.ndarray:
    """The discrete conduction operator: a five-point Laplacian that stops at a free surface.

    Written as an operator rather than assembled as a matrix because that is all conjugate
    gradients needs, and because a matrix for a 180 x 140 lattice is 25k x 25k of mostly
    nothing.
    """
    up, down, left, right = _neighbours(conducting)
    inverse_arc = 1.0 / (spacing_arc * spacing_arc)
    inverse_axial = 1.0 / (spacing_axial * spacing_axial)
    out = np.zeros_like(values)
    out += up * (values - np.roll(values, -1, axis=0)) * inverse_axial
    out += down * (values - np.roll(values, 1, axis=0)) * inverse_axial
    out += right * (values - np.roll(values, -1, axis=1)) * inverse_arc
    out += left * (values - np.roll(values, 1, axis=1)) * inverse_arc
    return out * conducting


def _solve_potential(
    conducting, held, potential, spacing_arc, spacing_axial, tolerance, cap, ctx
):
    """Preconditioned conjugate gradients on the free (non-held) points."""
    free = conducting & ~held
    values = potential.copy()
    values[free] = potential[held].mean() if held.any() else 0.0

    # The load: what the held points push into the free ones. Solving for the correction
    # rather than the potential is what keeps the operator symmetric with the Dirichlet rows
    # removed instead of merely zeroed.
    rhs = -_apply(values, conducting, spacing_arc, spacing_axial) * free
    diagonal = _diagonal(conducting, spacing_arc, spacing_axial)
    diagonal = np.where(diagonal > 0, diagonal, 1.0)

    residual = rhs.copy()
    scale = float(np.sqrt((residual * residual).sum()))
    if scale == 0.0:
        return values, 0, 0.0, True
    preconditioned = residual / diagonal * free
    direction = preconditioned.copy()
    rz = float((residual * preconditioned).sum())

    correction = np.zeros_like(values)
    iteration = 0
    relative = 1.0
    for iteration in range(1, cap + 1):
        operator = _apply(direction, conducting, spacing_arc, spacing_axial) * free
        denominator = float((direction * operator).sum())
        if denominator == 0.0:
            break
        step = rz / denominator
        correction += step * direction
        residual -= step * operator
        relative = float(np.sqrt((residual * residual).sum())) / scale
        if relative <= tolerance:
            break
        preconditioned = residual / diagonal * free
        rz_next = float((residual * preconditioned).sum())
        direction = preconditioned + (rz_next / rz) * direction
        rz = rz_next
        if iteration % 200 == 0:
            ctx.check_cancelled()
            ctx.progress(ProgressEvent(iteration=iteration, total=cap, residual=relative))

    values = values + correction * free
    return values, iteration, relative, bool(relative <= tolerance)


def _diagonal(conducting: np.ndarray, spacing_arc: float, spacing_axial: float) -> np.ndarray:
    up, down, left, right = _neighbours(conducting)
    return (up + down) / (spacing_axial * spacing_axial) + (left + right) / (
        spacing_arc * spacing_arc
    )


def _dirichlet_energy(
    values: np.ndarray, conducting: np.ndarray, spacing_arc: float, spacing_axial: float
) -> float:
    """`integral |grad V|^2 dA` over the developed wall, per unit thickness.

    Summed over the same edges the operator uses, so the power is the *discrete* problem's
    power exactly rather than a second approximation of the continuous one. That is what makes
    `R = dV^2 / P` consistent with the field it came from: a resistance read from the boundary
    flux instead would disagree with it by the discretisation error, and there would be no
    saying which of the two was the answer.
    """
    up, _, _, right = _neighbours(conducting)
    cell = spacing_arc * spacing_axial
    axial_drop = (np.roll(values, -1, axis=0) - values) / spacing_axial
    arc_drop = (np.roll(values, -1, axis=1) - values) / spacing_arc
    return float(
        ((axial_drop * axial_drop) * up).sum() * cell
        + ((arc_drop * arc_drop) * right).sum() * cell
    )


def _current_density(values, conducting, spacing_arc, spacing_axial, sigma) -> np.ndarray:
    """`|J| = sigma |grad V|` at each lattice point.

    Centred where both neighbours along an axis conduct, one-sided where only one does, zero
    where neither does. The one-sided case is not a refinement: a centred difference at the
    edge of a slot reaches *across* the gap and reports a gradient between two points current
    cannot flow between — and since the peak current density sits exactly at those slot
    corners, that is the value a caller is most likely to be reading.

    Both directions get the same treatment. The axial one is what a helical slot needs, being
    nearly circumferential; the circumferential one matters at the ends of the cut and wherever
    a caller puts a shape this adapter was not written around, and an asymmetry here would be a
    difference nobody could predict from the geometry.
    """
    up, down, left, right = _neighbours(conducting)
    gradient = []
    for after, before, spacing, axis in (
        (up, down, spacing_axial, 0),
        (right, left, spacing_arc, 1),
    ):
        forward = np.roll(values, -1, axis=axis)
        backward = np.roll(values, 1, axis=axis)
        component = np.zeros_like(values)
        centred = after & before
        component[centred] = ((forward - backward) / (2 * spacing))[centred]
        only_after = after & ~before
        component[only_after] = ((forward - values) / spacing)[only_after]
        only_before = before & ~after
        component[only_before] = ((values - backward) / spacing)[only_before]
        gradient.append(component)
    return sigma * np.hypot(*gradient) * conducting


def _wrap_mesh(shape, arc, axial, conducting, values, density, layers) -> dict:
    """Wrap the developed lattice back onto the cylinder and extrude it through the wall.

    Only conducting columns become nodes, so the slot is genuinely absent from the mesh rather
    than present and masked. `mesh3d` carries no mask — deliberately, since a tetrahedral mesh
    can simply not have the cells — and emitting the nodes anyway would bias every reduction
    over the field by however much of the wall the slot removed.

    **One caveat, and it is the drawn mesh's rather than the solve's.** A cell is metal only
    when all eight of its corners are, so the cut in the mesh is up to one cell wider than the
    cut the solve used: an integral over this payload under-states the metal by about a cell
    layer around the slot, and shrinks toward the true volume as `along` grows. The other way
    round — keeping a cell any of whose corners is conducting — would draw metal across the
    gap, which is worse than a slightly thin ribbon and would also be *invisible*. The
    potential and the resistance are unaffected: those come from the node lattice, where the
    slot is exactly where the geometry put it.
    """
    around = len(arc)
    along = len(axial)
    radii = np.linspace(shape.inner_radius, shape.radius, layers + 1)

    index = -np.ones((layers + 1, along, around), dtype=int)
    columns = np.flatnonzero(conducting.ravel())
    for level in range(layers + 1):
        index.reshape(layers + 1, -1)[level, columns] = np.arange(
            len(columns)
        ) + level * len(columns)

    grid_arc, grid_axial = np.meshgrid(arc, axial)
    flat_arc = grid_arc.ravel()[columns][None, :]
    flat_axial = grid_axial.ravel()[columns][None, :]
    points = np.concatenate(
        [
            wrap(shape, flat_arc, flat_axial, np.full_like(flat_arc, radius))
            for radius in radii
        ],
        axis=1,
    )

    # Six tetrahedra per hexahedral cell, on the diagonal through corners 0 and 7. The same
    # decomposition every corner-consistent split uses; adjacent cells share the faces it
    # creates because the split is chosen by lattice position rather than by geometry.
    cube = [(0, 1, 3, 7), (0, 1, 7, 5), (0, 5, 7, 4), (0, 3, 2, 7), (0, 6, 4, 7), (0, 2, 6, 7)]
    tets: list[tuple[int, int, int, int]] = []
    for level in range(layers):
        for i in range(along - 1):
            for j in range(around):
                nxt = (j + 1) % around  # the seam: the last column's neighbour is the first
                corners = [
                    index[level, i, j],
                    index[level, i, nxt],
                    index[level, i + 1, j],
                    index[level, i + 1, nxt],
                    index[level + 1, i, j],
                    index[level + 1, i, nxt],
                    index[level + 1, i + 1, j],
                    index[level + 1, i + 1, nxt],
                ]
                if min(corners) < 0:
                    continue  # a corner sits in the slot; the cell is not metal
                tets.extend(tuple(corners[v] for v in cell) for cell in cube)

    field = np.tile(values.ravel()[columns], layers + 1)
    magnitude = np.tile(density.ravel()[columns], layers + 1)
    low = points.min(axis=1)
    high = points.max(axis=1)
    return {
        "bounds": [*(float(v) for v in low), *(float(v) for v in high)],
        "points": [[float(a), float(b), float(c)] for a, b, c in points.T],
        "tets": [list(map(int, tet)) for tet in tets],
        "point_fields": {
            "V": [float(v) for v in field],
            "current_density": [float(v) for v in magnitude],
        },
    }


def _write_vtk(path, data: dict) -> None:
    """Legacy-VTK unstructured grid — the 3-D counterpart of the mocks' structured dump."""
    points = data["points"]
    tets = data["tets"]
    with open(path, "w") as handle:
        handle.write("# vtk DataFile Version 3.0\nfenixspoon mesh3d result\nASCII\n")
        handle.write("DATASET UNSTRUCTURED_GRID\n")
        handle.write(f"POINTS {len(points)} float\n")
        for x, y, z in points:
            handle.write(f"{x:.9g} {y:.9g} {z:.9g}\n")
        handle.write(f"\nCELLS {len(tets)} {5 * len(tets)}\n")
        for tet in tets:
            handle.write("4 " + " ".join(str(i) for i in tet) + "\n")
        handle.write(f"\nCELL_TYPES {len(tets)}\n")
        handle.writelines("10\n" for _ in tets)
        handle.write(f"\nPOINT_DATA {len(points)}\n")
        for name, values in data["point_fields"].items():
            handle.write(f"SCALARS {name} float 1\nLOOKUP_TABLE default\n")
            handle.writelines(f"{value:.9g}\n" for value in values)
