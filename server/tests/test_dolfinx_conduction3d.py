"""Tests for the FEniCSx 3-D conduction adapter (``pytest -m fenics``).

Skipped automatically where dolfinx is not installed.

The test that justifies this adapter existing is
:func:`test_agrees_with_the_mock_solver`. `mock.conduction3d` already agrees with the unrolled
closed form, but the closed form and the mock share an assumption — that the wall is thin
enough to develop flat — so their agreement is partly a shared premise rather than evidence.
This adapter meshes the solid and drops that premise, so the three-way agreement is the first
thing that says the *physics* is right and not just the arithmetic.

The geometry construction is the risky half here, not the solve: OCC scales a swept profile on
a helical spine under every trihedron gmsh offers, which is why the slot is a chain of
extruded prisms. :func:`test_the_cut_leaves_one_connected_conductor` is the guard on that —
a chain with a gap in it would leave the tube uncut and the resistance an order out.
"""

import numpy as np
import pytest

pytest.importorskip("dolfinx", reason="requires dolfinx (FEniCSx)")
pytest.importorskip("gmsh", reason="requires the gmsh Python API")

from geometries import (  # noqa: E402
    CUT_SLEEVE,
    SLEEVE_LENGTH,
    SLEEVE_RADIUS,
    SLEEVE_WALL,
    sleeve_resistance,
)

from fenixspoon.geometry import Cylinder3D, Region3D, Regions3D  # noqa: E402
from fenixspoon.solvers.base import SolverContext, fill_declared_metrics  # noqa: E402
from fenixspoon.solvers.dolfinx_conduction3d import DolfinxConduction3D  # noqa: E402
from fenixspoon.solvers.mock_conduction3d import MockConduction3D  # noqa: E402

pytestmark = pytest.mark.fenics

#: Coarse enough to run in a test, fine enough to separate a half-millimetre slot. Below this
#: the mesh bridges the gap and the resistance falls toward the uncut tube's — a wrong answer
#: rather than an imprecise one, which is why this is not tuned down further.
MESH = {"mesh_size": 1.6e-3, "segments_per_turn": 16}


def make_ctx(tmp_path=None, conditions=None):
    return SolverContext(
        progress_cb=lambda e: None,
        artifact_dir=(tmp_path / "artifacts") if tmp_path else None,
        conditions=conditions or {},
    )


def solve(params=None, geometry=CUT_SLEEVE, ctx=None):
    settings = DolfinxConduction3D.Params(**{**MESH, **(params or {})})
    result = DolfinxConduction3D().solve(geometry, settings, ctx or make_ctx())
    fill_declared_metrics(DolfinxConduction3D, result)
    return result


@pytest.fixture(scope="module")
def solved():
    """One solve shared by the assertions about it — meshing this part takes a minute."""
    return solve()


def test_the_result_is_a_tetrahedral_mesh3d(solved):
    assert solved.kind == "mesh3d"
    assert len(solved.data["points"][0]) == 3
    assert len(solved.data["tets"][0]) == 4
    assert len(solved.data["bounds"]) == 6
    assert set(solved.data["point_fields"]) == {"V", "current_density"}


def test_the_cut_leaves_one_connected_conductor(solved):
    """The guard on the prism chain.

    A gap between two links would leave the wall uncut there, and the part would conduct
    straight up the tube instead of round the spiral. The signature of that failure is a
    resistance an order of magnitude low, so this checks the number it would break — and
    checks it against a form that knows nothing about meshes.
    """
    assert solved.metrics["resistance"] == pytest.approx(sleeve_resistance(), rel=0.15)


def test_agrees_with_the_mock_solver(solved):
    """The cross-validation, and the reason both halves ship.

    Two independent discretisations — a five-point relaxation on an unrolled raster and P1
    tetrahedra on an unstructured mesh of the solid — landing on the same resistance is the
    evidence neither is merely self-consistent. The tolerance is the wall's own thinness: the
    mock's `developed_wall` assumption is exact in the limit and this part is 2 mm of wall on
    a 9 mm radius, so a few percent is the expected gap and not slack.
    """
    mock = MockConduction3D().solve(
        CUT_SLEEVE,
        MockConduction3D.Params(around=32, along=420, layers=1),
        make_ctx(),
    )
    assert solved.metrics["resistance"] == pytest.approx(
        mock.metrics["resistance"], rel=0.10
    )


def test_ohms_law_holds_between_the_reported_metrics(solved):
    drop = solved.metrics["voltage_drop"]
    current = solved.metrics["current"]
    assert solved.metrics["resistance"] == pytest.approx(drop / current)
    assert solved.metrics["power"] == pytest.approx(drop * current)


def test_an_uncut_tube_matches_the_uniform_conductor_formula():
    """`L / (sigma * A)`, with no helix in sight.

    Separates the two things that could be wrong: if this passes and the cut sleeve does not,
    the fault is in the prism chain rather than in the physics, the mesh tagging or the
    terminals.
    """
    tube = Regions3D(
        bounds=CUT_SLEEVE.bounds,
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
        ],
    )
    area = np.pi * (SLEEVE_RADIUS**2 - (SLEEVE_RADIUS - SLEEVE_WALL) ** 2)
    expected = SLEEVE_LENGTH / (5.8e7 * area)
    result = solve({"mesh_size": 1.0e-3}, geometry=tube)
    assert result.metrics["resistance"] == pytest.approx(expected, rel=0.05)


def test_a_quadratic_solve_still_serialises_a_four_node_mesh():
    """`degree=2` solves quadratically and reports P1, and the payload has to say so.

    A P2 space has ten dofs per tetrahedron. Reading the payload off it emits one coordinate
    per dof — six nodes per cell that no tetrahedron references, and a `current_density` array
    shorter than `points`, because that field is interpolated into P1. `Mesh3DData` refuses
    the second outright, so the failure was a rejected result rather than a wrong one; the
    first would have been silent. Raised by review on #110.

    What the higher degree still buys is the *metrics*: the dissipation is assembled from the
    quadratic solution before anything is serialised, so this asserts the resistance is close
    to the P1 run rather than identical to it.
    """
    from fenixspoon.protocol import ResultEnvelope

    quadratic = solve({"degree": 2})
    points = quadratic.data["points"]
    tets = quadratic.data["tets"]

    # Every node is referenced by some cell: no orphan mid-edge dofs came through.
    assert set(range(len(points))) == {node for tet in tets for node in tet}
    for name, values in quadratic.data["point_fields"].items():
        assert len(values) == len(points), name
    # And it is a real envelope, which is the check that would have failed before the fix.
    ResultEnvelope(job_id="j", kind="mesh3d", data=quadratic.data)

    linear = solve({"degree": 1})
    assert quadratic.metrics["resistance"] == pytest.approx(
        linear.metrics["resistance"], rel=0.05
    )


def test_resistance_does_not_depend_on_the_applied_voltage(solved):
    driven = solve({"voltage": 25.0})
    assert driven.metrics["resistance"] == pytest.approx(
        solved.metrics["resistance"], rel=1e-6
    )


def test_a_load_case_overrides_the_automatic_terminals():
    result = solve(ctx=make_ctx(conditions={"lower": {"voltage": 5.0}, "upper": {"voltage": 0.0}}))
    assert result.metrics["voltage_drop"] == pytest.approx(5.0)
    assert result.metrics["resistance"] == pytest.approx(sleeve_resistance(), rel=0.15)


def test_the_dielectric_core_is_not_meshed(solved):
    """It is carried by the geometry and outside the problem, like the fluid round a heat sink.

    Checked on the mesh rather than on the declaration: every node must sit in the wall, so a
    core that had quietly been meshed as a near-insulator would show up here.
    """
    radii = np.linalg.norm(np.asarray(solved.data["points"])[:, :2], axis=1)
    assert radii.min() >= (SLEEVE_RADIUS - SLEEVE_WALL) - 1e-4
    assert radii.max() <= SLEEVE_RADIUS + 1e-4


def test_a_geometry_with_no_conductor_is_refused():
    core_only = Regions3D(
        bounds=CUT_SLEEVE.bounds,
        regions=[
            Region3D(
                name="core",
                shape=Cylinder3D(base=(0, 0, 0), height=SLEEVE_LENGTH, radius=0.008),
                material={"eps_r": 3.5},
            )
        ],
    )
    with pytest.raises(ValueError, match="no conducting region"):
        solve(geometry=core_only)


def test_the_potential_spans_the_applied_drop(solved):
    values = np.asarray(solved.data["point_fields"]["V"])
    assert values.min() == pytest.approx(0.0, abs=1e-6)
    assert values.max() == pytest.approx(1.0, abs=1e-6)


def test_a_slice_of_the_solid_is_a_grid2d(solved):
    from fenixspoon import fields
    from fenixspoon.protocol import Grid2DData

    cut = fields.query(
        solved.data, "mesh3d", "V", "slice", axis="z", value=SLEEVE_LENGTH / 2, samples=24
    )
    assert cut["kind"] == "grid2d"
    grid = Grid2DData.model_validate(cut["data"])
    assert 0 < sum(grid.mask) < len(grid.mask)


def test_estimate_cells_is_an_over_estimate_of_the_mesh(solved):
    params = DolfinxConduction3D.Params(**MESH)
    estimate = DolfinxConduction3D.estimate_cells(CUT_SLEEVE, params)
    assert estimate >= solved.stats["cells"]


def test_the_vtk_artifact_is_written_when_asked(tmp_path):
    solve({"write_vtk": True}, ctx=make_ctx(tmp_path))
    written = list((tmp_path / "artifacts").glob("*.vtk"))
    assert [path.name for path in written] == ["solution.vtk"]
    assert "VTK_TETRA" not in written[0].read_text()  # cell type 10 is written numerically
    assert "UNSTRUCTURED_GRID" in written[0].read_text()
