"""The first solid: `regions3d`, `mesh3d`, and DC conduction through a cut sleeve (#25).

Three groups, and they are testing three different things.

The **geometry** tests are about refusals. `regions3d` earns its place in the protocol by
what it lets the server say no to (ADR 0006), so the tests that matter most here are the ones
asserting a payload is rejected — a selector naming a coordinate the geometry does not have, a
slot that severs the body, a void carrying material.

The **query** tests are about `mesh3d` answering the same questions `mesh2d` does, plus the
one it does not: a `slice` that comes back shaped like a `grid2d`, which is what lets a
browser show a solid without a line of new rendering code.

The **solve** tests are about the number. `mock.conduction3d` is checked against the unrolled
closed form in `geometries.sleeve_resistance`, and — the one that would catch the worst
failure — against a lattice too coarse to resolve the slot, which must be *refused* rather
than answered. That failure is not hypothetical: it is what the adapter did before the check,
and it came back 60x low with a converged flag and no warning.
"""

import numpy as np
import pytest
from geometries import (
    CUT_SLEEVE,
    SLEEVE_LENGTH,
    SLEEVE_PITCH,
    SLEEVE_RADIUS,
    SLEEVE_SLOT,
    SLEEVE_WALL,
    sleeve_resistance,
)
from pydantic import ValidationError

from fenixspoon import fields
from fenixspoon.boundaries import inside, predicate
from fenixspoon.geometry import (
    AllOfSelector,
    BoundarySpec,
    Box3D,
    Box3DSelector,
    BoxSelector,
    Cylinder3D,
    Helix3D,
    NearSelector,
    PartSelector,
    PointsSelector,
    Polygon2D,
    Region2D,
    Region3D,
    Regions2D,
    Regions3D,
    dimension_of,
)
from fenixspoon.solvers.base import SolverContext, fill_declared_metrics
from fenixspoon.solvers.mock_conduction3d import MockConduction3D

# A lattice that resolves the sleeve's 0.5 mm slot, kept coarse enough to solve in a test.
# `along` is large and `around` small on purpose: see the adapter's refusal message.
LATTICE = {"around": 32, "along": 420, "layers": 1}


def make_ctx(tmp_path=None, conditions=None):
    return SolverContext(
        progress_cb=lambda e: None,
        artifact_dir=(tmp_path / "artifacts") if tmp_path else None,
        conditions=conditions or {},
    )


def solve(params=None, geometry=CUT_SLEEVE, ctx=None):
    solver = MockConduction3D()
    settings = MockConduction3D.Params(**{**LATTICE, **(params or {})})
    result = solver.solve(geometry, settings, ctx or make_ctx())
    fill_declared_metrics(MockConduction3D, result)
    return result


# --------------------------------------------------------------------------- geometry


def test_a_solid_is_three_dimensional_and_the_discriminator_says_so():
    assert dimension_of(CUT_SLEEVE) == 3
    assert dimension_of(Regions2D(regions=[Region2D(name="a", shape=_square())])) == 2


def test_a_plane_geometry_refuses_a_selector_on_z():
    """The refusal that had to arrive with the field, not after it.

    Widening `near` to `z` without this would make a plane geometry accept a selector that
    resolves to a predicate false everywhere — a condition applied to nothing, which is the
    failure #85 exists to prevent, arriving through the door #25 opened.
    """
    with pytest.raises(ValidationError, match="no third coordinate"):
        Regions2D(
            regions=[Region2D(name="a", shape=_square())],
            boundaries=[BoundarySpec(name="b", select=NearSelector(axis="z", value=0.0))],
        )


def test_the_refusal_reaches_inside_an_all_of():
    with pytest.raises(ValidationError, match="no third coordinate"):
        Regions2D(
            regions=[Region2D(name="a", shape=_square())],
            boundaries=[
                BoundarySpec(
                    name="b",
                    select=AllOfSelector(
                        of=[
                            NearSelector(axis="z", value=0.0),
                            PartSelector(of="outer"),
                        ]
                    ),
                )
            ],
        )


def test_the_two_box_selectors_refuse_each_other():
    with pytest.raises(ValidationError, match="box3d.*plane geometry"):
        Regions2D(
            regions=[Region2D(name="a", shape=_square())],
            boundaries=[
                BoundarySpec(name="b", select=Box3DSelector(bounds=(0, 0, 0, 1, 1, 1)))
            ],
        )
    with pytest.raises(ValidationError, match="unbounded in z"):
        _solid(boundaries=[BoundarySpec(name="b", select=BoxSelector(bounds=(0, 0, 1, 1)))])


def test_a_solid_refuses_a_points_selector():
    """A parametric primitive has no vertex list, so the honest answer is a refusal."""
    with pytest.raises(ValidationError, match="parametric solid has none"):
        _solid(
            boundaries=[
                BoundarySpec(name="b", select=PointsSelector(ids=["p1", "p2"]))
            ]
        )


def test_a_void_region_may_not_carry_material():
    with pytest.raises(ValidationError, match="properties on an absence"):
        Region3D(
            name="slot",
            void=True,
            material={"sigma": 1.0},
            shape=Box3D(min=(0, 0, 0), max=(1, 1, 1)),
        )


def test_a_geometry_of_nothing_but_voids_is_refused():
    with pytest.raises(ValidationError, match="nothing is left to mesh"):
        Regions3D(
            regions=[
                Region3D(name="a", void=True, shape=Box3D(min=(-1, -1, 1), max=(1, 1, 9)))
            ],
            bounds=(-2, -2, 0, 2, 2, 10),
        )


def test_a_slot_that_severs_the_body_is_refused_at_validation():
    """The cheapest place to catch a part that is two parts.

    `land_width` is computable from the payload alone, so a slot wider than the perpendicular
    turn spacing is a geometry error rather than a singular matrix discovered minutes into a
    solve.
    """
    with pytest.raises(ValidationError, match="severs the body"):
        Helix3D(
            base=(0, 0, 0),
            inner_radius=0.007,
            outer_radius=0.011,
            width=0.006,
            pitch=0.004,
            turns=5,
        )


def test_a_bore_may_not_reach_the_outer_surface():
    with pytest.raises(ValidationError, match="no wall"):
        Cylinder3D(base=(0, 0, 0), height=1.0, radius=0.01, inner_radius=0.01)


def test_a_region_must_fit_inside_the_domain_box():
    with pytest.raises(ValidationError, match="outside the domain bounds"):
        Regions3D(
            bounds=(-0.01, -0.01, 0.0, 0.01, 0.01, 0.02),
            regions=[Region3D(name="a", shape=Box3D(min=(-1, -1, -1), max=(1, 1, 1)))],
        )


def test_the_helix_reports_the_strip_it_leaves():
    """The three derived numbers the closed form and the adapter both read."""
    slot = CUT_SLEEVE.regions[2].shape
    mean = slot.mean_radius
    assert slot.path_length == pytest.approx(np.hypot(2 * np.pi * mean, SLEEVE_PITCH))
    # Perpendicular turn spacing is *shorter* than the pitch, which is exactly why a slot
    # comfortably narrower than the pitch can still sever the body.
    assert slot.turn_spacing < SLEEVE_PITCH
    assert slot.land_width == pytest.approx(slot.turn_spacing - SLEEVE_SLOT)


# ------------------------------------------------------------------------- containment


def test_the_slot_removes_the_area_the_geometry_says_it_does():
    """`inside` against the analytic fraction, on the wall's mid-surface.

    The containment test is used by three consumers — the mock's material assignment, a named
    boundary, and `over_region` — so an error here would be an error in all three, and in the
    same direction, which is the way two implementations of one rule fail invisibly.
    """
    slot = CUT_SLEEVE.regions[2].shape
    generator = np.random.default_rng(1)
    count = 200_000
    axial = generator.uniform(0.01, 0.086, count)
    angle = generator.uniform(-np.pi, np.pi, count)
    radius = SLEEVE_RADIUS - SLEEVE_WALL / 2
    points = np.vstack([radius * np.cos(angle), radius * np.sin(angle), axial])
    assert inside(slot, points).mean() == pytest.approx(
        slot.width / slot.turn_spacing, rel=0.02
    )


def test_a_named_end_face_selects_that_end_and_not_the_other():
    generator = np.random.default_rng(2)
    radius = generator.uniform(
        SLEEVE_RADIUS - SLEEVE_WALL + 1e-4, SLEEVE_RADIUS - 1e-4, 400
    )
    angle = generator.uniform(-np.pi, np.pi, 400)
    ring = np.vstack([radius * np.cos(angle), radius * np.sin(angle)])
    lower = np.vstack([ring, np.zeros(400)])
    upper = np.vstack([ring, np.full(400, SLEEVE_LENGTH)])

    assert predicate(CUT_SLEEVE, "lower")(lower).all()
    assert not predicate(CUT_SLEEVE, "lower")(upper).any()
    assert predicate(CUT_SLEEVE, "upper")(upper).all()


# ------------------------------------------------------------------------------ solve


def test_the_resistance_matches_the_unrolled_closed_form():
    """The cross-validation this capability exists to pass.

    The closed form is a 1-D idealisation that ignores the current spreading at the ends of
    the slot and the solid rings beyond it, both of which shorten the path — so the solve
    should land a little *below* it. Asserting the direction as well as the magnitude is what
    makes this a check rather than a tolerance wide enough to hide a sign error.
    """
    result = solve()
    expected = sleeve_resistance()
    assert result.metrics["resistance"] == pytest.approx(expected, rel=0.05)
    assert result.metrics["resistance"] < expected


def test_ohms_law_holds_between_the_reported_metrics():
    result = solve()
    drop = result.metrics["voltage_drop"]
    current = result.metrics["current"]
    assert result.metrics["resistance"] == pytest.approx(drop / current)
    assert result.metrics["power"] == pytest.approx(drop * current)


def test_resistance_does_not_depend_on_the_applied_voltage():
    """A linear solve, so the resistance is a property of the part and not of the drive."""
    one = solve({"voltage": 1.0}).metrics["resistance"]
    forty = solve({"voltage": 40.0}).metrics["resistance"]
    assert one == pytest.approx(forty, rel=1e-6)


def test_a_lattice_too_coarse_for_the_slot_is_refused():
    """**The refusal this adapter exists to make.**

    A five-point stencil carries current along lattice lines, so a slot thinner than the
    spacing has conducting nodes on both sides of it that are directly connected. The solve
    then runs, converges, and reports the resistance of an uncut tube — 60x low on this part,
    with nothing in the output to say so.
    """
    with pytest.raises(ValueError, match="cannot resolve the slot"):
        solve({"around": 180, "along": 140})


def test_the_refusal_says_what_lattice_would_work():
    with pytest.raises(ValueError) as raised:
        solve({"around": 180, "along": 140})
    message = str(raised.value)
    assert "along=" in message and "around=" in message
    wanted = int(message.split("along=")[1].split(",")[0])
    assert solve({"around": 32, "along": wanted}).converged


def test_an_uncut_tube_has_the_resistance_of_a_uniform_conductor():
    """No slot, no refusal, and a number with a one-line closed form of its own.

    A straight tube is `L / (sigma * A)`, and getting it right is what says the machinery
    around the helix — the wrap, the seam, the terminals, the energy — is sound independently
    of whether the helical bookkeeping is.
    """
    tube = _solid(
        regions=[
            Region3D(
                name="conductor",
                shape=Cylinder3D(
                    base=(0.0, 0.0, 0.0),
                    height=SLEEVE_LENGTH,
                    radius=SLEEVE_RADIUS,
                    inner_radius=SLEEVE_RADIUS - SLEEVE_WALL,
                ),
                material={"sigma": 5.8e7},
            )
        ]
    )
    area = np.pi * (SLEEVE_RADIUS**2 - (SLEEVE_RADIUS - SLEEVE_WALL) ** 2)
    expected = SLEEVE_LENGTH / (5.8e7 * area)
    result = solve({"around": 24, "along": 48}, geometry=tube)
    assert result.metrics["resistance"] == pytest.approx(expected, rel=0.02)


def test_a_load_case_overrides_the_automatic_terminals():
    conditions = {"lower": {"voltage": 5.0}, "upper": {"voltage": 0.0}}
    result = solve(ctx=make_ctx(conditions=conditions))
    assert result.metrics["voltage_drop"] == pytest.approx(5.0)
    assert result.metrics["resistance"] == pytest.approx(sleeve_resistance(), rel=0.05)


def test_a_third_terminal_withholds_the_resistance_rather_than_inventing_one():
    """`R = dV^2 / P` describes a two-terminal part, and says so when it is given three.

    The arithmetic still produces a number with a third potential in the model — the power is
    the sum over every path, while `max - min` spans only the outermost pair — and that number
    is the resistance of nothing. So the field and `power` come back and the other three
    metrics do not, with a sentence saying why. Same shape `mock.electrostatics_axi2d` uses for
    a capacitance it cannot report.
    """
    middle = Regions3D(
        bounds=CUT_SLEEVE.bounds,
        regions=CUT_SLEEVE.regions,
        boundaries=[
            *CUT_SLEEVE.boundaries,
            # `near` alone, deliberately: the mock's lattice lives on the *mid-surface* of
            # the wall, so intersecting with `part: region:conductor` would select only where
            # that surface meets the region's boundary — the two end caps — and a tap at
            # mid-length would match nothing.
            BoundarySpec(
                name="tap",
                select=NearSelector(axis="z", value=SLEEVE_LENGTH / 2, tol=1.5e-4),
            ),
        ],
    )
    conditions = {
        "lower": {"voltage": 4.0},
        "upper": {"voltage": 0.0},
        "tap": {"voltage": 1.0},
    }
    result = solve(geometry=middle, ctx=make_ctx(conditions=conditions))
    assert "resistance" not in result.metrics
    assert "current" not in result.metrics
    assert result.metrics["power"] > 0.0
    assert any("three-terminal" in w or "distinct potentials" in w for w in result.warnings)
    # The field is a real answer and comes back whole.
    assert len(result.data["point_fields"]["V"]) == len(result.data["points"])


def test_one_potential_everywhere_is_refused_rather_than_answered():
    conditions = {"lower": {"voltage": 2.0}, "upper": {"voltage": 2.0}}
    with pytest.raises(ValueError, match="no current flows"):
        solve(ctx=make_ctx(conditions=conditions))


def test_a_geometry_with_no_conductor_is_refused():
    core_only = _solid(
        regions=[
            Region3D(
                name="core",
                shape=Cylinder3D(base=(0, 0, 0), height=SLEEVE_LENGTH, radius=0.008),
                material={"eps_r": 3.5},
            )
        ]
    )
    with pytest.raises(ValueError, match="no conducting region"):
        solve(geometry=core_only)


# ------------------------------------------------------------------------------ result


def test_the_mesh_omits_the_slot_rather_than_masking_it():
    """`mesh3d` carries no mask, so the cut has to be absent from the cells.

    Emitting the slot's nodes anyway would bias every reduction over the field by however
    much of the wall the slot removed — and silently, since nothing in the payload would say
    which nodes were filler.
    """
    result = solve()
    slot = CUT_SLEEVE.regions[2].shape
    points = np.asarray(result.data["points"]).T
    assert not inside(slot, points).any()


def test_the_result_validates_as_a_mesh3d_envelope():
    from fenixspoon.protocol import ResultEnvelope

    result = solve()
    envelope = ResultEnvelope(job_id="j", kind="mesh3d", data=result.data)
    assert envelope.kind == "mesh3d"
    assert len(envelope.data["points"][0]) == 3
    assert len(envelope.data["tets"][0]) == 4


def test_the_potential_runs_from_the_applied_voltage_to_zero():
    result = solve({"voltage": 3.0})
    values = np.asarray(result.data["point_fields"]["V"])
    assert values.min() == pytest.approx(0.0, abs=1e-9)
    assert values.max() == pytest.approx(3.0, abs=1e-9)


def test_a_query_locates_the_peak_with_three_coordinates():
    result = solve()
    peak = fields.query(result.data, "mesh3d", "current_density", "max")
    assert len(peak["at"]) == 3
    assert peak["value"] > 0.0


def test_at_point_refuses_a_two_coordinate_target_on_a_solid():
    """Padding the third coordinate with zero would miss the body and report nothing found."""
    result = solve()
    with pytest.raises(fields.FieldError, match=r"\[x, y, z\]"):
        fields.query(result.data, "mesh3d", "V", "at_point", at=[0.009, 0.0])


def test_a_slice_comes_back_as_a_grid2d_the_viewer_already_draws():
    """The whole browser story for three dimensions, in one assertion.

    A `grid2d` payload is what `<fs-viewer>` has rendered since protocol 1.0, so a solid
    becomes visible without a WebGL backend and without the renderer becoming protocol
    (ADR 0006 decision 6).
    """
    from fenixspoon.protocol import Grid2DData

    result = solve()
    cut = fields.query(
        result.data, "mesh3d", "V", "slice", axis="z", value=SLEEVE_LENGTH / 2, samples=24
    )
    assert cut["kind"] == "grid2d"
    assert cut["axes"] == ["x", "y"]
    # Validates as the real thing, not merely as something shaped like it.
    grid = Grid2DData.model_validate(cut["data"])
    assert grid.shape == (24, 24)
    # A slice through a tube is mostly air, and the samples that missed are marked in the
    # mask exactly as an obstacle's are.
    assert 0 < sum(grid.mask) < len(grid.mask)


def test_a_slice_is_refused_on_a_plane_result():
    """A plane result has no plane to cut; the line through it is `section`."""
    flat = {
        "bounds": [0.0, 0.0, 1.0, 1.0],
        "points": [[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]],
        "triangles": [[0, 1, 2]],
        "point_fields": {"V": [0.0, 1.0, 2.0]},
    }
    with pytest.raises(fields.FieldError, match="cuts a plane through a solid"):
        fields.query(flat, "mesh2d", "V", "slice", axis="z", value=0.0)


def test_a_slice_needs_a_real_axis():
    result = solve()
    with pytest.raises(fields.FieldError, match="must be 'x', 'y' or 'z'"):
        fields.query(result.data, "mesh3d", "V", "slice", axis="w", value=0.0)


def test_a_slice_off_the_body_is_refused_rather_than_returned_empty():
    result = solve()
    with pytest.raises(fields.FieldError, match="outside the result bounds"):
        fields.query(result.data, "mesh3d", "V", "slice", axis="z", value=10.0)


def _meshed_volume(along: int) -> float:
    result = solve({"along": along})
    ones = dict(result.data)
    ones["point_fields"] = {"one": [1.0] * len(result.data["points"])}
    answer = fields.query(ones, "mesh3d", "one", "integral")
    assert answer["value"] == pytest.approx(answer["volume"])
    return answer["volume"]


def test_the_meshed_volume_approaches_the_metal_from_below():
    """The tetrahedral quadrature, and the one honest caveat about the emitted mesh.

    A lattice cell is metal only if all eight of its corners are, so the *drawn* cut is up to
    one cell wider than the solved one and the mesh under-states the metal by about a cell
    layer around the slot. That is the right way round — a cell straddling the gap would put
    metal where the slot is — and it shrinks with the lattice, which is what this asserts.

    Convergence rather than a tolerance: a fixed rel= wide enough to pass at this resolution
    would also pass if the slot were removing twice what it should, which is exactly the bug
    that motivated the check.
    """
    slot = CUT_SLEEVE.regions[2].shape
    wall = np.pi * (SLEEVE_RADIUS**2 - (SLEEVE_RADIUS - SLEEVE_WALL) ** 2) * SLEEVE_LENGTH
    cut = slot.width / slot.turn_spacing * (slot.turns * slot.pitch) / SLEEVE_LENGTH
    metal = wall * (1.0 - cut)

    coarse = _meshed_volume(420)
    fine = _meshed_volume(840)
    assert coarse < metal < wall
    assert fine < metal
    assert metal - fine < metal - coarse


def test_the_vtk_artifact_is_written_when_asked(tmp_path):
    ctx = make_ctx(tmp_path)
    solve({"write_vtk": True}, ctx=ctx)
    written = list((tmp_path / "artifacts").glob("*.vtk"))
    assert [path.name for path in written] == ["solution.vtk"]
    text = written[0].read_text()
    assert "UNSTRUCTURED_GRID" in text and "CELL_TYPES" in text


def test_estimate_cells_is_an_over_estimate_of_what_the_solve_produces():
    """`FENIXSPOON_MAX_CELLS` is the only thing between a caller and a huge inline payload."""
    params = MockConduction3D.Params(**LATTICE)
    estimate = MockConduction3D.estimate_cells(CUT_SLEEVE, params)
    assert estimate >= len(solve().data["tets"])


# ----------------------------------------------------------------------------- helpers


def _square() -> Polygon2D:
    return Polygon2D(points=[(-0.01, -0.01), (0.01, -0.01), (0.01, 0.01), (-0.01, 0.01)])


def _solid(regions=None, boundaries=None) -> Regions3D:
    return Regions3D(
        bounds=CUT_SLEEVE.bounds,
        regions=regions
        or [
            Region3D(
                name="a",
                shape=Box3D(min=(-0.01, -0.01, 0.01), max=(0.01, 0.01, 0.09)),
                material={"sigma": 1.0},
            )
        ],
        boundaries=boundaries or [],
    )
