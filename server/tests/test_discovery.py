"""Progressive capability discovery (#43).

Three of these are the issue's acceptance criteria: `capability.list` stays small,
`capability.describe` with one section returns that section and nothing else, and
`GET /solvers` keeps the payload it had.

The rest guard the declaration itself. Metrics, artifacts and the `availability` tag are
prose an adapter author writes by hand, so nothing but a test stops them describing a solve
that does not happen — `test_declared_metrics_reduce_a_field_the_solver_emits` and
`test_declared_artifacts_are_the_files_a_solve_writes` run a real solve and compare.
"""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from geometries import CUT_SLEEVE, ROD_ON_AXIS, SLAB, SOLENOID, UNIFORM_BEAM
from pydantic import ValidationError

from fenixspoon.core import FenixSpoonCore, discovery, errors
from fenixspoon.core.discovery import SECTIONS, schema_ref
from fenixspoon.core.identity import Principal, Quotas
from fenixspoon.geometry import Domain2D, Polygon2D
from fenixspoon.jobs import JobManager
from fenixspoon.main import create_app
from fenixspoon.protocol import PROTOCOL_VERSION
from fenixspoon.solvers import registered_solvers
from fenixspoon.solvers.base import MetricSpec, Solver

AIRFOIL = Domain2D(
    bounds=(-1.0, -1.0, 2.0, 1.0),
    obstacle=Polygon2D(points=[(0.0, 0.0), (0.35, 0.09), (1.0, 0.0), (0.35, -0.06)]),
)

#: Params small enough to solve inside a test, per solver. Nothing here has to converge —
#: the assertions are about which *keys* come back, not which numbers.
SMOKE = {
    "mock.laplace2d": (AIRFOIL, {"resolution": 40, "iterations": 60}),
    "mock.magnetostatics2d": (SOLENOID, {"resolution": 40, "iterations": 60}),
    "mock.heat2d": (SOLENOID, {"resolution": 40, "iterations": 60}),
    "mock.elasticity2d": (UNIFORM_BEAM, {"resolution": 32, "iterations": 200}),
    # The axisymmetric one takes its own geometry kind, which is the point of it: a plane
    # section here would be a `422` rather than a smoke case (#100). Its electrodes are
    # regions rather than a load case, so the smoke call needs no conditions.
    "mock.electrostatics_axi2d": (ROD_ON_AXIS, {"resolution": 40, "iterations": 60}),
    # A dense eigendecomposition, so the grid is the smallest one the adapter accepts and
    # the mode count is the smallest that reaches an elastic mode of a free structure (#101).
    "mock.modal2d": (UNIFORM_BEAM, {"resolution": 16, "n_modes": 4, "mode": 4}),
    # The nonlinear pair takes fixed faces rather than the convective surface the linear
    # heat adapters use, so it gets its own slab (#107). A coarse grid: what is being smoked
    # is the declaration against the result, and the closed-form check lives elsewhere.
    "mock.heat_nonlinear2d": (SLAB, {"resolution": 32, "outer_iterations": 20}),
    # Four steps, not a converged run: these tests ask which keys come back, and a
    # transient's cost is cells times steps.
    "mock.transient_heat2d": (SOLENOID, {"resolution": 32, "steps": 4, "duration": 10.0}),
    # The first solid (#25). `along` is large and `around` small on purpose and not as an
    # economy: a helical slot of ordinary pitch is nearly circumferential, so the structure
    # that has to be resolved is axial — and a lattice too coarse for the slot is refused by
    # the adapter rather than solved, which is the whole point of the capability.
    "mock.conduction3d": (CUT_SLEEVE, {"around": 32, "along": 420, "layers": 1}),
}

#: The FEniCSx half, exercised only by `pytest -m fenics` in the dolfinx image. Without
#: these, the declaration-versus-reality tests below would cover exactly the adapters whose
#: field names are easiest to check and skip the ones meshing is involved in — and since the
#: pairs share one metric declaration, a wrong field name would look correct on the half
#: that runs.
#:
#: The element sizes are each adapter's own "coarse mesh" example, which is the coarsest size
#: its author considered meshable — a figure picked freely here would either be slower than
#: needed or below a feature size (the solenoid's coils are 10 mm wide) and produce a
#: degenerate mesh rather than a useful failure.
FENICS_SMOKE = {
    "dolfinx.potential_flow2d": (AIRFOIL, {"mesh_size": 0.08, "output": "mesh2d"}),
    "dolfinx.magnetostatics2d": (SOLENOID, {"mesh_size": 0.01}),
    "dolfinx.heat2d": (SOLENOID, {"mesh_size": 0.004}),
    "dolfinx.elasticity2d": (UNIFORM_BEAM, {"mesh_size": 0.03, "degree": 1}),
    "dolfinx.transient_heat2d": (SOLENOID, {"mesh_size": 0.004, "steps": 3, "duration": 10.0}),
    "dolfinx.electrostatics_axi2d": (ROD_ON_AXIS, {"mesh_size": 5.0e-4}),
    "dolfinx.modal2d": (UNIFORM_BEAM, {"mesh_size": 0.05, "n_modes": 4, "mode": 4}),
    "dolfinx.heat_nonlinear2d": (SLAB, {"mesh_size": 0.04}),
    # The coarsest mesh that still separates a half-millimetre slot. Below it the resistance
    # falls toward the uncut tube's — a wrong answer rather than an imprecise one — which is
    # why the adapter's own "coarse mesh" example is this size and not a rounder number.
    "dolfinx.conduction3d": (CUT_SLEEVE, {"mesh_size": 1.6e-3, "segments_per_turn": 16}),
}


@pytest.fixture()
def core(tmp_path):
    return FenixSpoonCore(JobManager(data_dir=tmp_path / "jobs"))


@pytest.fixture()
def me():
    return Principal(id="tester", quotas=Quotas())


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("FENIXSPOON_DATA_DIR", str(tmp_path / "jobs"))
    with TestClient(create_app()) as test_client:
        yield test_client


def solve(core, me, solver, geometry, params):
    async def run():
        job = await core.submit(solver, geometry, {**params, "write_vtk": True}, me)
        deadline = asyncio.get_running_loop().time() + 60
        while core.job(job.id, me).status not in ("done", "failed", "cancelled"):
            assert asyncio.get_running_loop().time() < deadline, "solve did not finish"
            await asyncio.sleep(0.02)
        return core.job(job.id, me, with_result=True)

    return asyncio.run(run())


# --------------------------------------------------------------- acceptance criteria


#: What one capability may cost in `capability.list`, in bytes.
#:
#: **A rate rather than a total, and that is the correction.** The criterion this test was
#: written for says "on an installation with all solvers", and the first version asserted an
#: absolute 2048 bytes against whatever happened to be installed — which was three adapters
#: then and seven now, and is *fourteen* in the dolfinx image where the FEniCSx twins register
#: too. That configuration was never measured: the fenics job runs `-m fenics`, which
#: deselects this test, and the plain job has no dolfinx. Projected, fourteen capabilities is
#: about 2.3 kB, so the assertion the criterion cared about had quietly become one that could
#: not fail in the case it was about.
#:
#: The property is "a line each", so a per-capability budget is what says it, and it holds
#: however many are installed. The absolute ceiling below is kept as a backstop against the
#: list *itself* growing a section, and set where a full FEniCSx install fits.
MAX_SUMMARY_BYTES = 220

#: The whole list's backstop. Generous against fourteen capabilities at the rate above, and
#: far below the exhaustive route it exists to be an alternative to.
MAX_LIST_BYTES = 4096


def test_capability_list_stays_small(core):
    """The acceptance criterion: "`capability.list` on an installation with all solvers
    stays under a couple of kilobytes."

    Asserted as a **rate** plus a ceiling; see :data:`MAX_SUMMARY_BYTES` for why the absolute
    number alone was the wrong shape and why it never saw the installation it described.
    """
    summaries = core.capability_list()
    # A rate needs a denominator, and an empty registry is a failure of its own rather than a
    # vacuous pass: without this the division raises `ZeroDivisionError` and the report says
    # nothing about what actually went wrong, which for a guard is the wrong way to fail.
    assert summaries, "the registry is empty, so there is no installation to measure"
    payload = json.dumps([item.model_dump() for item in summaries])
    per_capability = len(payload) / len(summaries)
    assert per_capability < MAX_SUMMARY_BYTES, (
        f"capability.list costs {per_capability:.0f} bytes per capability, over the "
        f"{MAX_SUMMARY_BYTES} a line each allows; it is {len(payload)} bytes for "
        f"{len(summaries)} capabilities"
    )
    assert len(payload) < MAX_LIST_BYTES, f"capability.list is {len(payload)} bytes"
    # And it is genuinely the compact one: the exhaustive route is much bigger for the
    # same installation, which is the whole reason this operation exists.
    exhaustive = json.dumps([info.model_dump() for info in core.capabilities()])
    assert len(payload) * 4 < len(exhaustive)


def test_the_compact_list_would_still_fit_a_full_fenicsx_install(core):
    """The configuration the criterion names, measured rather than assumed.

    This runs where dolfinx is absent, which is where the gap was: the FEniCSx adapters would
    double the list and no job ever weighed one. Doubling the installed summaries is a
    projection rather than a measurement, and it is a *conservative* one — the twins carry the
    same fields and slightly longer names — so it is the honest stand-in for a case this
    environment cannot produce.
    """
    summaries = [item.model_dump() for item in core.capability_list()]
    assert summaries, "the registry is empty, so the projection measures nothing"
    projected = json.dumps(summaries + summaries)
    assert len(projected) < MAX_LIST_BYTES, (
        f"a full install would send {len(projected)} bytes, over the {MAX_LIST_BYTES} ceiling"
    )


#: Documents that state how many sections `capability.describe` offers, and the pattern that
#: reads the number out of each.
#:
#: Added because this count had drifted too: the roadmap said "nine since #70" while #85 had
#: taken it to ten, and nothing was reading either number. The section list is the caller's
#: index to the whole declaration, so a document that undercounts it is a document telling a
#: reader a section does not exist.
SECTION_COUNT_CLAIMS = {
    "docs/03-roadmap.md": r"— \*\*([0-9]+|[a-z-]+)\*\* since #70 added",
}


@pytest.mark.parametrize("filename", sorted(SECTION_COUNT_CLAIMS))
def test_the_prose_counts_the_sections_describe_actually_offers(filename):
    """The `capability.describe` section count, against the code rather than against memory."""
    from pathlib import Path

    from counts import stated_count

    text = (Path(__file__).resolve().parents[2] / filename).read_text()
    assert stated_count(text, SECTION_COUNT_CLAIMS[filename]) == len(SECTIONS), (
        f"{filename} states a section count `capability.describe` does not offer; "
        f"there are {len(SECTIONS)}: {sorted(SECTIONS)}"
    )


def test_one_section_returns_that_section_and_nothing_else(core):
    """The acceptance criterion: "`capability.describe` with sections: ["metrics"] returns
    metrics and nothing else."

    `name` is the one exception, so an answer can be identified without correlating it back
    to the request. Asserting on the key set rather than on a couple of fields is what makes
    this a real guard: a new section that forgets to be optional fails here.
    """
    payload = core.capability_describe("mock.heat2d", ["metrics"]).model_dump(exclude_none=True)
    assert set(payload) == {"name", "metrics"}
    assert [metric["name"] for metric in payload["metrics"]] == ["t_max", "t_rise", "flux_max"]


def test_the_solvers_route_is_unchanged(client):
    """#43 promised `GET /solvers` keeps its current response. Nothing may have been
    added to it, because a client reading `params_schema` out of a list of four keys is
    entitled to keep finding four keys."""
    payload = client.get("/api/v1/solvers").json()
    for entry in payload:
        assert set(entry) == {
            "name",
            "title",
            "description",
            "geometry_types",
            "params_schema",
        }


# ------------------------------------------------------------------ environment.inspect


def test_environment_reports_what_it_is(core, me):
    env = core.environment(me)
    assert env.protocol == PROTOCOL_VERSION
    assert env.execution_backend == "in-process"
    assert env.event_bus == "in-process"
    assert env.store == "sqlite"
    assert env.capabilities == len(registered_solvers())
    assert env.limits.max_cells == core.jobs.max_cells
    assert env.principal == "tester"
    # #47 landed: the cache reports itself, including *which* capabilities may be cached.
    # That list is the answer to "why did my resubmission not hit", which is otherwise a
    # property buried in an adapter's source.
    assert env.cache.enabled is True
    assert "mock.laplace2d" in env.cache.cacheable_capabilities
    assert "FENIXSPOON_JOB_TTL" in env.cache.retention


def test_environment_carries_no_schemas(core, me):
    """The spec says "a few hundred bytes, no schemas". The size is a budget; the absence
    is a rule."""
    payload = json.dumps(core.environment(me).model_dump())
    assert "params_schema" not in payload
    assert "properties" not in payload
    assert len(payload) < 2048, f"environment.inspect is {len(payload)} bytes"


def test_environment_reports_this_principals_quotas_and_usage(tmp_path):
    """Per-principal, because a caller wants its own ceiling and its own position.

    A quota with no usage beside it is half an answer: it says what the limit is and not
    whether the next submission will meet it.
    """
    core = FenixSpoonCore(JobManager(data_dir=tmp_path / "jobs"))
    capped = Principal(id="capped", quotas=Quotas(jobs_per_hour=5))
    before = core.environment(capped)
    assert before.quotas.jobs_per_hour == 5
    assert before.usage.jobs_last_hour == 0

    solve(core, capped, "mock.laplace2d", AIRFOIL, {"resolution": 40, "iterations": 60})
    after = core.environment(capped)
    assert after.usage.jobs_last_hour == 1
    assert after.usage.artifact_bytes > 0
    # And another principal's position is not visible in it.
    assert core.environment(Principal(id="other", quotas=Quotas())).usage.jobs_last_hour == 0


def test_dolfinx_is_reported_as_imported_exactly_when_its_capabilities_exist(core, me):
    """The two answers come from different places — `sys.modules` and the registry — and
    a caller reading either one must reach the same conclusion."""
    env = core.environment(me)
    dolfinx = next(pkg for pkg in env.packages if pkg.name == "dolfinx")
    fenicsx_installed = any(cls.availability == "fenicsx" for cls in registered_solvers())
    assert dolfinx.imported == fenicsx_installed


# ----------------------------------------------------------------- capability.describe


def test_no_sections_returns_everything(core):
    payload = core.capability_describe("mock.laplace2d").model_dump(exclude_none=True)
    assert set(SECTIONS) <= set(payload)
    assert payload["title"] and payload["physics"] == "potential-flow"


def test_an_empty_section_list_returns_only_the_name(core):
    """Legal and useful: it is how a caller asks "does this exist" without paying for prose."""
    assert core.capability_describe("mock.laplace2d", []).model_dump(exclude_none=True) == {
        "name": "mock.laplace2d"
    }


def test_a_misspelled_section_is_refused_not_ignored(core):
    """Silently dropping it would let a caller conclude the capability has no metrics —
    a wrong answer arrived at quietly, which is worse than a refusal."""
    with pytest.raises(errors.UnknownSection) as caught:
        core.capability_describe("mock.laplace2d", ["metric"])
    assert caught.value.unknown == ["metric"]
    assert "metrics" in caught.value.known


def test_an_unknown_capability_is_an_unknown_capability(core):
    with pytest.raises(errors.UnknownCapability):
        core.capability_describe("nope", ["metrics"])
    with pytest.raises(errors.UnknownCapability):
        core.capability_schema("nope")


def test_the_params_section_references_the_schema_rather_than_carrying_it(core):
    section = core.capability_describe("mock.laplace2d", ["params"]).params
    assert section.json_schema is None
    assert section.schema_ref == schema_ref("mock.laplace2d")
    # …and the reference resolves to the same schema `/solvers` embeds.
    assert core.capability_schema("mock.laplace2d") == (
        core.capability("mock.laplace2d").Params.model_json_schema()
    )


def test_inline_schemas_is_opt_in(core):
    section = core.capability_describe(
        "mock.laplace2d", ["params"], inline_schemas=True
    ).params
    assert section.json_schema == core.capability_schema("mock.laplace2d")


def test_the_param_summary_resolves_enum_refs_so_a_caller_does_not_have_to(core):
    """A `Literal` param reaches a caller as `$ref` → `$defs` → `enum`. Following that is
    the indirection the flat summary exists to remove — it is not smaller than the schema,
    it just needs no resolution."""
    section = core.capability_describe("mock.laplace2d", ["params"]).params
    params = {p.name: p for p in section.params}
    assert params["output"].type == "enum"
    assert params["output"].choices == ["grid2d", "mesh2d"]
    assert params["output"].default == "grid2d"
    # Bounds survive the flattening, which is what lets a caller size a request.
    assert (params["resolution"].minimum, params["resolution"].maximum) == (16, 512)
    assert params["resolution"].required is False


def test_the_cost_section_says_whether_a_request_can_be_sized(core):
    cost = core.capability_describe("mock.laplace2d", ["cost"]).cost
    assert cost.estimates_cells is True
    assert cost.max_cells == core.jobs.max_cells
    assert cost.job_timeout_seconds == core.jobs.job_timeout


def test_an_adapter_without_an_estimate_says_so(core):
    """False is a real answer here — it means the wall-clock timeout is the only backstop —
    so it must come from the adapter rather than from a default nobody set."""

    class Bare(Solver):
        name = "test.bare"
        title = "No cost estimate"

        def solve(self, geometry, params, ctx):  # pragma: no cover - never run
            raise NotImplementedError

    assert Bare.estimates_cost() is False
    assert core.capability("mock.laplace2d").estimates_cost() is True


# ------------------------------------------------------- the declaration versus reality


def _requires(solver: str):
    """Skip a FEniCSx case where dolfinx is absent, rather than failing it."""
    if solver.startswith("dolfinx.") and solver not in {
        cls.name for cls in registered_solvers()
    }:
        pytest.skip("requires dolfinx (FEniCSx)")


def test_every_registered_capability_is_covered_by_the_smoke_table():
    """The guard on the guards.

    The three tests below are parametrised over a hand-written table, so an adapter that
    nobody added to it is silently exempt from every declaration-versus-reality check — and
    exempt in the direction that matters, because a brand-new adapter is exactly the one
    whose declaration has never been compared against a solve. Adding a capability must
    therefore mean adding a case here.

    `registered_solvers()` reports what this interpreter has, so the FEniCSx half only
    participates where dolfinx is installed; `FENICS_SMOKE` is checked as a set of names so
    the plain-virtualenv run still fails if a FEniCSx adapter is missing from the table.
    """
    registered = {cls.name for cls in registered_solvers()}
    covered = set(SMOKE) | set(FENICS_SMOKE)
    assert registered <= covered, (
        f"no smoke case for {sorted(registered - covered)}; add one so the declaration "
        "tests below actually cover it"
    )
    assert covered - registered <= set(FENICS_SMOKE), (
        f"the smoke table names capabilities that do not exist: {sorted(covered - registered)}"
    )


@pytest.mark.parametrize(
    "solver",
    sorted(SMOKE)
    + [pytest.param(name, marks=pytest.mark.fenics) for name in sorted(FENICS_SMOKE)],
)
def test_declared_metrics_reduce_a_field_the_solver_emits(core, me, solver):
    """The guard that keeps the metric declaration from being aspirational.

    Issue #43 declares metrics and #46 computes them, which leaves a window in which a
    declaration can name a field no solve produces and nothing notices. Where a metric says
    it is a reduction of a field, that field must be in the result — so the two issues
    cannot disagree about what the field is called.
    """
    _requires(solver)
    geometry, params = {**SMOKE, **FENICS_SMOKE}[solver]
    job = solve(core, me, solver, geometry, params)
    assert job.status == "done", job.error
    result = core.result(job.id, me)
    emitted = set(result.data.get("fields") or result.data.get("point_fields") or {})
    assert emitted, "no fields came back at all, so the comparison below proves nothing"
    for metric in core.capability(solver).metrics:
        if metric.field is not None:
            assert metric.field in emitted, (
                f"{solver} declares metric {metric.name!r} over field {metric.field!r}, "
                f"but a solve emits {sorted(emitted)}"
            )


def test_a_run_metric_cannot_also_be_a_reduction_of_the_payload():
    """The invariant behind `over` (#86), checked where a future edit would break it.

    A metric with a `field` is computed by the runtime from the result payload. A transient's
    payload is one instant, so a quantity taken over the whole run cannot have one. Allowing
    both would produce the failure this exists to prevent: `t_peak` silently reporting the
    final instant, which agrees with the truth on every monotonic case anyone would check by
    hand.

    Enforced in the constructor rather than only over `registered_solvers()`, because the
    declaration system exists for adapters this repository does not contain — the loop below
    covers the ones it does.
    """
    with pytest.raises(ValidationError, match="declared over the run"):
        MetricSpec(
            name="t_peak", unit="degC", description="...",
            field="T", reduction="max", over="run",
        )

    for cls in registered_solvers():
        for metric in cls.metrics:
            if metric.over == "run":
                assert metric.field is None, f"{cls.name}.{metric.name}"


def test_the_transient_pair_declares_which_metrics_are_over_the_run():
    """The reason #86 exists, asserted on the capability that found it.

    Before this, `t_final_max` and `t_peak` were distinguishable only by their names. Two
    adapter authors would spell that convention differently and both would look right; a
    caller reading the declaration would have no way to tell which number it was getting.
    """
    transient = [cls for cls in registered_solvers() if cls.physics.endswith("-transient")]
    assert transient, "no transient capability is installed, so this checks nothing"
    # Compared as a whole mapping rather than metric by metric, so a metric added later
    # cannot slip in undeclared: the assertion fails on the new name until someone decides
    # what it is taken over, which is the decision this field exists to force.
    for cls in transient:
        assert {metric.name: metric.over for metric in cls.metrics} == {
            "t_final_max": "payload",
            "t_rise": "payload",
            "t_peak": "run",
            "time_to_90pc": "run",
            # The one that drove the naming: a lumped time constant is a property of the
            # configuration, not of a history — and it is the likeliest of the three to be
            # "corrected" back to the default by someone reading only its closed form.
            "time_constant": "run",
        }, cls.name


@pytest.mark.parametrize(
    "solver",
    sorted(SMOKE)
    + [pytest.param(name, marks=pytest.mark.fenics) for name in sorted(FENICS_SMOKE)],
)
def test_declared_artifacts_are_the_files_a_solve_writes(core, me, solver):
    _requires(solver)
    geometry, params = {**SMOKE, **FENICS_SMOKE}[solver]
    job = solve(core, me, solver, geometry, params)
    declared = core.capability(solver).artifacts
    written = {artifact.name for artifact in core.result(job.id, me).artifacts}
    # Matched through the spec rather than by set membership, because a transient declares
    # `frame_{index}.vtk` for a file it writes once per stored instant (#86) — a count its
    # parameters decide. A literal comparison would either fail on those or force every
    # variable-count output to go undeclared, which is the honesty this test exists to keep.
    undeclared = sorted(
        name for name in written if not any(spec.matches(name) for spec in declared)
    )
    assert not undeclared, f"{solver} wrote undeclared files: {undeclared}"
    assert written, "the smoke params ask for the VTK, so something should have been written"


@pytest.mark.parametrize(
    "solver",
    sorted(SMOKE)
    + [pytest.param(name, marks=pytest.mark.fenics) for name in sorted(FENICS_SMOKE)],
)
def test_every_declared_metric_comes_back_from_a_real_solve(core, me, solver):
    """The guard #68 needed and `field` could not give.

    A metric that is a stated reduction of a field is checked by the test above. Lift, moment
    and centre of pressure are integrals over the **body boundary**, so they name no field, and
    before `MetricSpec.boundary` there was nothing to check them against — a declaration could
    promise `c_l` and no solve would ever have to produce one. This runs a solve and insists
    every declared metric is in the payload.

    The one legitimate exemption is a metric an **in-force assumption excludes**: running
    without the Kutta condition genuinely has no circulation to report, and the
    `no_circulation` assumption says exactly which metrics that removes. So the two
    declarations check each other — an adapter cannot quietly drop a metric without an
    assumption that accounts for it.
    """
    _requires(solver)
    geometry, params = {**SMOKE, **FENICS_SMOKE}[solver]
    solver_cls = core.capability(solver)
    parsed = solver_cls.Params.model_validate({**params, "write_vtk": True})
    excluded = {
        name
        for assumption in solver_cls.assumptions
        if assumption.applies(parsed.model_dump())
        for name in assumption.excludes
    }

    job = solve(core, me, solver, geometry, params)
    assert job.status == "done", job.error
    reported = set(core.result_levels(job.id, me, ["metrics"]).metrics or {})
    for metric in solver_cls.metrics:
        if metric.name in excluded:
            continue
        assert metric.name in reported, (
            f"{solver} declares metric {metric.name!r}, no assumption in force excludes it, "
            f"and a solve reported {sorted(reported)}"
        )


def test_a_metric_names_exactly_one_route_to_its_value():
    """A metric is a reduction of a field, or an integral over a boundary, or the adapter's own
    arithmetic — one of the three, never a mixture and never half of one.

    Asserted against the **constructor** rather than by walking `registered_solvers()`. The two
    tests this replaces did the latter, which made them tautologies the moment the rule became a
    validator, and bound the four adapters in this repository when the declaration system exists
    for adapters it does not contain. The invariant also guards shared machinery:
    `fill_declared_metrics` branches on `field`/`reduction` and knows nothing about `boundary`,
    so a spec setting both would quietly compute the reduction and shadow the boundary integral.
    """
    # The three legal shapes.
    MetricSpec(name="t_max", unit="K", description="…", field="T", reduction="max")
    MetricSpec(name="c_l", unit="1", description="…", boundary="body")
    MetricSpec(name="t_rise", unit="K", description="…")

    with pytest.raises(ValidationError, match="cannot be evaluated"):
        MetricSpec(name="half", unit="K", description="…", field="T")
    with pytest.raises(ValidationError, match="nothing to reduce"):
        MetricSpec(name="half", unit="K", description="…", reduction="max")
    with pytest.raises(ValidationError, match="not both"):
        MetricSpec(
            name="both", unit="1", description="…",
            field="T", reduction="max", boundary="body",
        )


def test_metric_names_are_unique_within_a_capability():
    for cls in registered_solvers():
        names = [metric.name for metric in cls.metrics]
        assert len(names) == len(set(names)), f"{cls.name} declares a metric name twice"


def test_paired_adapters_declare_the_same_metrics():
    """A mock and its FEniCSx counterpart are cross-validated against each other, so they
    must answer the same question by the same name. Otherwise the pair is interchangeable
    in the gallery and not in a caller's code."""
    by_physics: dict[str, list[type[Solver]]] = {}
    for cls in registered_solvers():
        by_physics.setdefault(cls.physics, []).append(cls)
    for physics, adapters in by_physics.items():
        vocabularies = {tuple(m.name for m in cls.metrics) for cls in adapters}
        assert len(vocabularies) == 1, (
            f"adapters for {physics} declare different metrics: "
            + ", ".join(f"{cls.name}={[m.name for m in cls.metrics]}" for cls in adapters)
        )
        # Same argument, one level further in (#85). A load case is authored against a
        # capability's declared keys, so a pair that spelled `traction_y` two ways would
        # make switching adapters mean rewriting the load case — and the refusal for an
        # undeclared key would turn a working design into a 422 on the other half of a
        # pair the gallery calls interchangeable.
        spellings = {tuple(c.name for c in cls.conditions) for cls in adapters}
        assert len(spellings) == 1, (
            f"adapters for {physics} read different condition keys: "
            + ", ".join(f"{cls.name}={[c.name for c in cls.conditions]}" for cls in adapters)
        )


# ---------------------------------------------------------------------- assumptions (#70)


def test_the_assumptions_section_returns_that_section_and_nothing_else(core):
    payload = core.capability_describe("mock.laplace2d", ["assumptions"]).model_dump(
        exclude_none=True
    )
    assert set(payload) == {"name", "assumptions"}
    names = [entry["name"] for entry in payload["assumptions"]]
    assert "inviscid" in names and "two_dimensional" in names


def test_an_adapter_that_declares_no_assumptions_says_so_with_an_empty_list(core):
    """Absent means unrequested; empty means "none declared". Collapsing the two would let a
    caller that asked read "this model assumes nothing", which is never true of a model.

    The section is built from an empty class attribute here, so this is the behaviour a
    third-party adapter written against 1.3 gets — it keeps working and reports nothing rather
    than looking like it was never asked.
    """

    class Bare(Solver):
        name = "test.bare-assumptions"
        title = "Declares no assumptions"

        def solve(self, geometry, params, ctx):  # pragma: no cover - never run
            raise NotImplementedError

    described = discovery.describe_capability(
        Bare, sections=["assumptions"], max_cells=0, job_timeout=0.0
    )
    assert described.assumptions == []
    assert "assumptions" in described.model_dump(exclude_none=True)


def test_every_shipped_adapter_says_what_the_third_dimension_is_doing():
    """Unlike the other declarations, an empty list here is worth refusing.

    Every physical model assumes something, so "no assumptions declared" means *undeclared*,
    not unconditionally valid. The default exists for a third-party adapter written against
    protocol 1.3; it is not for the adapters in this repository, which are exactly the ones
    #70 was filed about.

    The specific thing every one of them must answer is **what the third dimension is doing**,
    and until protocol 1.17 there were two answers, both spelled `two_dimensional`: a prism
    per unit depth, or a body of revolution. `regions3d` adds the third, and this test is
    where that shows: the requirement was never "declare that you are 2-D", it was "do not
    leave a caller to guess", and an adapter that models the solid says so under its own name.
    """
    answers = {"two_dimensional", "three_dimensional"}
    for cls in registered_solvers():
        assert cls.assumptions, f"{cls.name} declares no assumptions"
        assert any(a.name in answers for a in cls.assumptions), (
            f"{cls.name} does not say what its third dimension is doing; declare one of "
            f"{sorted(answers)}"
        )


def test_assumption_names_are_unique_within_a_capability():
    for cls in registered_solvers():
        names = [assumption.name for assumption in cls.assumptions]
        assert len(names) == len(set(names)), f"{cls.name} declares an assumption name twice"


def test_paired_adapters_declare_the_same_assumptions():
    """Same argument as the metrics: a mock and its FEniCSx counterpart solve the same equations,
    so they are valid over the same domain. A pair whose declared validity differed would mean
    switching one for the other silently changed what the answer was good for."""
    by_physics: dict[str, list[type[Solver]]] = {}
    for cls in registered_solvers():
        by_physics.setdefault(cls.physics, []).append(cls)
    for physics, adapters in by_physics.items():
        vocabularies = {tuple(a.name for a in cls.assumptions) for cls in adapters}
        assert len(vocabularies) == 1, (
            f"adapters for {physics} declare different assumptions: "
            + ", ".join(f"{cls.name}={[a.name for a in cls.assumptions]}" for cls in adapters)
        )


def test_a_comparator_is_declared_exactly_when_a_limit_is():
    """A limit with no comparator does not say which side is valid, and a comparator with no
    limit has nothing to compare against. Either alone is a half-declaration that the per-run
    warning in #46 would have to guess at — the same rule `field`/`reduction` already follow."""
    for cls in registered_solvers():
        for assumption in cls.assumptions:
            assert (assumption.limit is None) == (assumption.comparator is None), (
                f"{cls.name} assumption {assumption.name!r}: limit={assumption.limit!r} "
                f"comparator={assumption.comparator!r}"
            )
            if assumption.limit is not None:
                assert assumption.quantity, (
                    f"{cls.name} assumption {assumption.name!r} has a limit on nothing"
                )


def test_a_conditional_assumption_names_a_boolean_parameter_that_exists():
    """`when` is a parameter name, so it has to be one. A typo would make the assumption look
    unconditional in one direction and never apply in the other, which is worse than either."""
    for cls in registered_solvers():
        schema = cls.Params.model_json_schema().get("properties", {})
        for assumption in cls.assumptions:
            if assumption.when is None:
                continue
            name = assumption.when
            assert name in schema, (
                f"{cls.name} assumption {assumption.name!r} is conditional on {name!r}, "
                f"which is not a parameter: {sorted(schema)}"
            )
            assert schema[name].get("type") == "boolean", (
                f"{cls.name} assumption {assumption.name!r} is conditional on {name!r}, "
                f"which is not a boolean"
            )


def test_an_unconditional_assumption_never_excludes_a_metric_the_capability_reports():
    """A capability cannot both promise a number and declare it out of reach.

    The conditional ones legitimately do — `no_circulation` excludes `c_l`, which *is* a metric,
    and that is the whole content of the declaration: with `kutta` off the metric is gone. But an
    assumption in force on every run that excluded a declared metric would be a contradiction,
    and it is exactly the contradiction #68 found in the old declaration, where the capability
    advertised aerodynamic output an inviscid irrotational model cannot produce.
    """
    for cls in registered_solvers():
        reported = {metric.name for metric in cls.metrics}
        for assumption in cls.assumptions:
            if assumption.when is not None:
                continue
            overlap = reported & set(assumption.excludes)
            assert not overlap, (
                f"{cls.name} reports {sorted(overlap)} and its always-in-force assumption "
                f"{assumption.name!r} says they are out of reach"
            )


def test_the_assumptions_section_is_bound_over_http(client):
    described = client.get(
        "/api/v1/capabilities/mock.laplace2d", params={"sections": ["assumptions"]}
    ).json()
    assert set(described) == {"name", "assumptions"}
    inviscid = next(a for a in described["assumptions"] if a["name"] == "inviscid")
    # The field that pays for itself: a definite no, not a plausible zero.
    assert "drag" in inviscid["excludes"]
    saturation = client.get(
        "/api/v1/capabilities/mock.magnetostatics2d", params={"sections": ["assumptions"]}
    ).json()
    linear = next(a for a in saturation["assumptions"] if a["name"] == "linear_material")
    # The prose that used to live inside a metric description, now machine-readable.
    assert (linear["quantity"], linear["limit"], linear["comparator"]) == ("b_max", 1.5, "<")


def test_every_shipped_adapter_declares_its_physics_and_availability():
    """The defaults exist so a third-party adapter written against 1.1 keeps working. They
    are not for the adapters in this repository."""
    for cls in registered_solvers():
        assert cls.physics != "unspecified", f"{cls.name} declares no physics"
        assert cls.availability in ("mock", "fenicsx"), f"{cls.name}: {cls.availability!r}"


def test_availability_matches_which_module_the_adapter_lives_in():
    """A declared string can drift from the truth; the module it sits in cannot. `dolfinx_*`
    modules only load when dolfinx imported, so this ties the claim to that fact."""
    for cls in registered_solvers():
        module = cls.__module__.rsplit(".", 1)[-1]
        expected = "fenicsx" if module.startswith("dolfinx_") else "mock"
        assert cls.availability == expected, f"{cls.name} in {module} says {cls.availability!r}"


def test_declared_examples_validate_against_the_params_schema():
    """An example that does not parse is worse than no example: a caller copies it and gets
    a 422 with no idea the server shipped it that way."""
    for cls in registered_solvers():
        for example in cls.examples:
            cls.Params.model_validate(example.params)


# ------------------------------------------------------------------------ HTTP binding


def test_the_http_routes_bind_the_three_operations(client):
    assert client.get("/api/v1/environment").json()["protocol"] == PROTOCOL_VERSION

    summaries = client.get("/api/v1/capabilities").json()
    assert {item["name"] for item in summaries} >= {"mock.laplace2d", "mock.heat2d"}

    described = client.get(
        "/api/v1/capabilities/mock.heat2d", params={"sections": ["metrics"]}
    ).json()
    # The route sets `response_model_exclude_none`, which is what makes "nothing else"
    # literal rather than "nothing else, plus eight nulls".
    assert set(described) == {"name", "metrics"}

    schema = client.get("/api/v1/capabilities/mock.laplace2d/schema").json()
    assert schema["properties"]["resolution"]["default"] == 128


def test_http_reports_a_bad_section_as_422_and_an_unknown_capability_as_404(client):
    bad_section = client.get("/api/v1/capabilities/mock.heat2d", params={"sections": ["nope"]})
    assert bad_section.status_code == 422
    assert "nope" in bad_section.json()["detail"]
    assert client.get("/api/v1/capabilities/nope").status_code == 404
    assert client.get("/api/v1/capabilities/nope/schema").status_code == 404


def test_discovery_is_behind_the_auth_gate(tmp_path, monkeypatch):
    """`/version` is the only route outside it. These three describe the installation —
    its paths, its topology, its limits — which is not information to hand to a stranger."""
    monkeypatch.setenv("FENIXSPOON_DATA_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("FENIXSPOON_API_KEYS", "alice:sk-alice")
    with TestClient(create_app()) as guarded:
        for path in (
            "/api/v1/environment",
            "/api/v1/capabilities",
            "/api/v1/capabilities/mock.laplace2d",
            "/api/v1/capabilities/mock.laplace2d/schema",
        ):
            assert guarded.get(path).status_code == 401, path
            assert guarded.get(path, headers={"X-API-Key": "sk-alice"}).status_code == 200, path
        assert guarded.get("/api/v1/version").status_code == 200
