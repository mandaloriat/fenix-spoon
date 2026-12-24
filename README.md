<p align="center">
  <img src="logo.png" alt="Fenix Spoon" width="420">
</p>

**Build web applications around Python and [FEniCSx](https://fenicsproject.org/) solvers.**

[Try Spoon Physics](https://lab.andolfatto.eu/) ·
[Build a first page](https://mandaloriat.github.io/fenix-spoon/start-embed-widgets/) ·
[Browse examples](https://mandaloriat.github.io/fenix-spoon/gallery/) ·
[Documentation](https://mandaloriat.github.io/fenix-spoon/)

Explore a [wing](https://lab.andolfatto.eu/experiments/airfoil/), size a
[heat sink](https://lab.andolfatto.eu/experiments/heatsink/) or calibrate a
[sensor](https://lab.andolfatto.eu/experiments/sensor/) in the browser.
[Spoon Physics](https://github.com/mandaloriat/spoon-physics) provides the exercises and their
adapters. This repository provides the MIT-licensed toolkit behind them.

| To get started | Open |
|---|---|
| Send a shape and display the computed field | [One HTML file](examples/first-solve/index.html) |
| Use your own physics | [Write a solver adapter](docs/start-write-a-solver.md) |
| Run a study outside the browser | [CLI and Python](docs/10-cli-and-python.md) or [MCP](docs/09-mcp.md) |
| Run jobs for a team | [Deploy the server](docs/start-deploy-server.md) |

## Static multiphysics coupling

[StaticCoupling](server/fenixspoon/coupling.py) connects a constrained stiffness to a
station response. Interpolate displacements with H and return integrated loads with
its transpose to preserve virtual work. Use `iterate(response)` for a black-box
load law, or `affine(offset, slope)` for local linear feedback. The latter computes
the first positive loss of stiffness independently of iteration convergence.

For example, couple a [torsion beam](server/fenixspoon/torsion.py) to a section law.
The serial DOLFINx backend assembles the weak form ∫ GJ θ′ v′ dy. The optional
`backend="numpy"` integrates the same linear elements independently.

```python
import numpy as np
from fenixspoon.torsion import TorsionBeam

beam = TorsionBeam(4.0, np.full(65, 6000.0))  # length [m], nodal GJ [N m²]
slope = np.full_like(beam.stations, 0.75)  # moment / span / Pa / rad
study = beam.feedback(np.deg2rad(2) * slope, slope)
print(study.critical)                      # dynamic pressure [Pa], None if stabilising
print(np.rad2deg(study.solve(500).state[-1]))  # free-end twist [deg]
```

This is a small dense, static interface for trusted Python adapters. It assumes
symmetric positive definite constrained stiffness. The example uses independent
strips, a clamped root and free tip. It predicts neither flutter nor stall.

## Distributed beam response

[Cantilever](server/fenixspoon/beam.py) extends the same torsion beam with
Euler–Bernoulli bending (cubic Hermite elements) and consistent mass.
Use `mass_modes` on each constrained pencil for a mass-normalised basis.
`cosine_pulse` propagates a reduced linear system from rest through a smooth
pulse and free response. Supply aerodynamic feedback through the reduced
stiffness and damping matrices. For section cuts, pass net loads to `cuts`,
including inertia and damping. The bending inertia map preserves the
resultant and first moment at each element. Section geometry and stress
recovery belong to the calling application.

## Time response and stability

Use [fenixspoon.dynamics](server/fenixspoon/dynamics.py) directly in a Python
study or inside a trusted adapter. This small dense system example starts with
a displacement of 1 m and zero velocity. Positive feedback overcomes the
initial damping when the gain reaches 0.4 per second.

```python
import numpy as np
from fenixspoon.dynamics import first_instability, integrate, modes, transition

def system(gain):
    return np.array([[0., 1.], [-16., gain - 0.4]])

A = system(0.1)
times = np.linspace(0, 5, 501)
history = integrate(lambda t, x: A @ x, [1., 0.], times, max_step=0.005)
step = transition(A, 0.01)
np.testing.assert_allclose(step @ history[0], history[1], atol=1e-8)
print(modes(A)[0].frequency)  # damped frequency in Hz
hit = first_instability(system, np.linspace(0, 1, 21))
if hit is not None:
    print(hit.parameter, hit.mode.omega)  # gain and angular frequency in rad/s
```

- `integrate` samples an explicit fourth-order Runge–Kutta solution at the
  requested times. For non-stiff problems check convergence by reducing
  `max_step`. The caller supplies code locally. No new HTTP endpoint is exposed.
- `transition` builds a reusable one-step matrix for a constant linear system.
  Repeated multiplication lets a browser explore different initial conditions.
- `modes` reports real poles and one pole per conjugate pair, ordered by growth.
  The ordering can change across a parameter sweep. A zero pole has no damping ratio.
- `first_instability` bisects the first sampled loss of stability. Start stable
  and refine the scan grid to check for narrow unstable bands. A real crossing
  and an oscillatory one have different physical interpretations.

## How it works

The same named solvers, typed parameters, jobs and results are available across transports.
A browser submits a design over HTTP and receives progress over WebSocket. A local client can
work over stdio with a versioned design and ask for a single metric.
`fenix-spoon rpc --stdio`
speaks [JSON-RPC 2.0 over pipes](docs/08-json-rpc.md) with no port opened and no web framework
imported, so a script can ask what this installation can simulate, keep its designs under stable
ids, patch one control point of a geometry, re-solve by reference, read back an answer in a few
hundred bytes instead of a few hundred kilobytes, and have an unchanged design cost a lookup
rather than a solve. An [MCP adapter](docs/09-mcp.md) puts the same operations in front of a Model Context
Protocol host as fifteen tools, as an optional extra, and the same operations are a
[shell command and a Python API](docs/10-cli-and-python.md). A cross-transport conformance suite asserts that all five
renderings of an operation agree, and the vertical slice runs as a test against both the mock
and the FEniCSx solver.

> **Status: M1, M2 and M2.5 done, M3 mostly, and the first solid.** Nine physics run end to
> end on real FEniCSx solves (potential flow, magnetostatics, steady, transient and
> temperature-dependent heat conduction, linear elasticity, axisymmetric electrostatics, modal
> analysis, and 3-D DC conduction) and three of them have demo
> pages, the four browser packages — SDK, geometry editor,
> field viewer and curve plot — are built from `client/`, and the airfoil demo is built from
> them.
> Pure-NumPy mock solvers mirror every FEniCSx one, so the full loop (edit geometry → submit →
> stream progress → render field) runs without installing FEniCSx at all. Jobs now persist
> across restarts, API keys and per-user quotas are available, solves can run in worker
> containers behind a Redis queue, and the stack is [load-tested](docs/06-load-test.md) at
> 50 concurrent clients. What remains for M3 is deployment packaging — see the
> [roadmap](docs/03-roadmap.md).
>
> **The wire protocol is at 1.17.** Seven of the last eleven minors came from adding physics
> rather than from planning: a transient needed a metric to say what it is taken over (1.6)
> and a way to index its instants (1.7), elasticity needed a geometry that can *name*
> pieces of its own boundary (1.8) and a load case to say what happens there (1.9),
> axisymmetric electrostatics needed a geometry kind whose horizontal coordinate is a
> **radius** (1.13) — not because the shape could not be sent before, but because a plane
> solver accepted it and quietly solved a slice — and an eigensolve needed a name for an
> ordering that is *not* time (1.14), since a mode number in a slot labelled `t` would have a
> viewer read "mode 3" as three seconds. 1.17 is the same shape one dimension up and closes
> the gap 1.13 opened from the other side: every plane kind carries an unwritten "per unit
> depth", so a conduction solve on a section returns a *sheet* resistance and a caller who
> meant a real body can neither say so nor be told —
> [`regions3d`](docs/adr/0006-three-dimensions.md) is where the third coordinate goes, and the
> three refusals it brings all make the *existing* kinds stricter.
> 1.15 is the first bought by a *refusal to grow*: third-party
> adapters can be loaded at last ([#105](https://github.com/mandaloriat/fenix-spoon/issues/105)), so
> new physics no longer has to land in this repository, and `environment.inspect` reports what each
> plugin did — because a capability that is missing because its import raised is a different fact
> from one nobody installed. 1.10 and
> 1.11 are the exceptions and were designed first, in
> [ADR 0002](docs/adr/0002-workspace-over-http.md): the workspace on HTTP, so a browser can
> keep its designs under stable ids and solve by reference instead of resending a geometry it
> already sent, then studies, so it can run one and read the curve back, and then optimizations
> (1.12), which finishes that record. Every one is additive on the wire — a 1.0 client still
> works — though 1.12 also changed one shipped behaviour: `optimize.run` returns a receipt
> instead of blocking for the search, on every transport, and the waiting moved to the callers
> that can afford it. *Read the version by splitting on the dot and comparing the halves as
> integers: 1.10 is below 1.9 both as a float and as a string.*

## Why

An engineering app usually needs geometry input, meshing, solver execution, progress events
and visualisation. Fenix Spoon connects these through a versioned contract. A team can change
its solver or UI independently and reuse the same jobs for parameter sweeps and automation.
See the [comparison with related projects](docs/01-state-of-the-art.md).

## What's in the box

| Component | Where | Status |
|---|---|---|
| **Simulation server** — FastAPI app: job submission, WebSocket progress streaming, cancellation, wall-clock timeouts, cell budgets, result + artifact retrieval | [`server/`](server/) | ✅ working |
| **Solver adapter protocol** — plug any solver (FEniCSx, mock, anything Python) behind the same API via `SolverContext` (progress / cancel / artifacts) | [`server/fenixspoon/solvers/`](server/fenixspoon/solvers/) | ✅ working |
| **Third-party adapters** — an adapter from outside this repository loads from a `fenixspoon.solvers` entry point or from `FENIXSPOON_SOLVER_MODULES`, after the built-ins so it cannot take a shipped name. A broken plugin is reported rather than fatal, and `environment.inspect` says *why* a capability is missing — "not installed" and "installed and raised" are different facts. What a plugin cannot add is a geometry kind, a result kind or a field: breadth belongs in adapters so it does not accumulate in the protocol | [`solvers/plugins.py`](server/fenixspoon/solvers/plugins.py), [ADR 0005](docs/adr/0005-thin-about-physics-thick-about-claims.md) | ✅ protocol 1.15 |
| **Mock solvers** — potential flow, magnetostatics, steady, transient and temperature-dependent heat conduction, linear elasticity, axisymmetric electrostatics, natural frequencies, and 3-D DC conduction in pure NumPy; let you develop the front-end without FEniCSx | [`mock_laplace.py`](server/fenixspoon/solvers/mock_laplace.py), [`mock_magnetostatics.py`](server/fenixspoon/solvers/mock_magnetostatics.py), [`mock_heat.py`](server/fenixspoon/solvers/mock_heat.py), [`mock_elasticity.py`](server/fenixspoon/solvers/mock_elasticity.py), [`mock_transient_heat.py`](server/fenixspoon/solvers/mock_transient_heat.py), [`mock_electrostatics.py`](server/fenixspoon/solvers/mock_electrostatics.py), [`mock_modal.py`](server/fenixspoon/solvers/mock_modal.py), [`mock_conduction3d.py`](server/fenixspoon/solvers/mock_conduction3d.py) | ✅ working |
| **FEniCSx adapters** — the same nine problems on unstructured Gmsh (and, for the solid, OpenCascade) meshes, cross-validated against the mock solvers and against closed forms — Joukowski circulation, Kirsch stress concentration, `PL³/3EI`, the coaxial `2πεL/ln(b/a)`, the beam roots 1.875 and 4.730 | [`dolfinx_poisson.py`](server/fenixspoon/solvers/dolfinx_poisson.py), [`dolfinx_magnetostatics.py`](server/fenixspoon/solvers/dolfinx_magnetostatics.py), [`dolfinx_heat.py`](server/fenixspoon/solvers/dolfinx_heat.py), [`dolfinx_elasticity.py`](server/fenixspoon/solvers/dolfinx_elasticity.py), [`dolfinx_transient_heat.py`](server/fenixspoon/solvers/dolfinx_transient_heat.py), [`dolfinx_electrostatics.py`](server/fenixspoon/solvers/dolfinx_electrostatics.py), [`dolfinx_modal.py`](server/fenixspoon/solvers/dolfinx_modal.py), [`dolfinx_conduction3d.py`](server/fenixspoon/solvers/dolfinx_conduction3d.py) | ✅ validated on dolfinx 0.11 (`pytest -m fenics`, CI job in the dolfinx image) |
| **Wire protocol** — JSON schemas for geometry (`domain2d`, `regions2d`, `axisymmetric2d`, `regions3d`), jobs, events, `grid2d`/`mesh2d`/`mesh3d`/`series1d` results, artifacts — with a conformance fixture corpus | [`docs/04-wire-protocol.md`](docs/04-wire-protocol.md), [`protocol/fixtures/`](protocol/fixtures/) | ✅ v0 implemented |
| **Progressive discovery** — ask what an installation *is*, list capabilities in a line each, describe one in the sections you need; solver adapters declare their metrics, artifacts and cost | [`core/discovery.py`](server/fenixspoon/core/discovery.py) | ✅ protocol 1.2 |
| **Workspace** — versioned `geometry` / `material` / `design` / `study` / `optimization` objects as diffable JSON files under stable ids, edited with RFC 6902 patches, solved by reference. Reachable from every transport, HTTP included since 1.10 | [`objects.py`](server/fenixspoon/objects.py), [`core/workspace.py`](server/fenixspoon/core/workspace.py), [ADR 0002](docs/adr/0002-workspace-over-http.md) | ✅ protocol 1.10 |
| **Compact results** — five response levels, declared engineering metrics, diagnostics, and nine bounded field queries (peak + location, integral, section, hotspots) that never move the array | [`core/results.py`](server/fenixspoon/core/results.py), [`fields.py`](server/fenixspoon/fields.py) | ✅ protocol 1.3 |
| **Result cache + provenance** — an identical resubmission is answered from the solve that already ran, opt-in per adapter, with `cached` and the pinned input revisions on every result | [`cache.py`](server/fenixspoon/cache.py) | ✅ protocol 1.4 |
| **Studies** — a sequence of solves that answers one question. A mesh ladder refines until the metrics settle and reports the rung it settled at; a **sweep** runs a grid (or a list of DOE points) and returns the response curve per metric, drawn against its first axis — one submission, N jobs, every one of them a cache hit the second time. Reachable from every transport, HTTP included since 1.11, where a study is an object that *runs* rather than an endpoint that computes | [`core/studies.py`](server/fenixspoon/core/studies.py) | ✅ protocol 1.11 |
| **Time** — a metric declares whether it is taken over the payload or over the whole run, and a transient's instants are indexed by the artifacts that carry them: `frames` is derived from the files, so it cannot name one the result does not serve | [`frames.py`](server/fenixspoon/frames.py), [`solvers/base.py`](server/fenixspoon/solvers/base.py) | ✅ protocol 1.6–1.7 |
| **Named boundaries** — a geometry can name pieces of its own outline, by topology (`outer`, `obstacle`), by stable point id, or by position (`near`, `box`); each resolves to the `f(x) -> bool` predicate `locate_entities_boundary` takes, so a mock and a FEniCSx adapter cannot disagree about which edge was meant | [`boundaries.py`](server/fenixspoon/boundaries.py), [`geometry.py`](server/fenixspoon/geometry.py) | ✅ protocol 1.8 |
| **Load cases** — what happens on those boundaries, as a reusable object rather than a block in the design: one set of restraints and loads solves a family of shapes. A key no capability declares is a 422 at submit, never a no-op — an unread material key leaves a default, an unread condition leaves a clamp out of the assembly | [`core/conditions.py`](server/fenixspoon/core/conditions.py) | ✅ protocol 1.9 |
| **Nonlinear solves, and what their answer is worth** — a capability declares what its iteration converges to, what the reported `residual` measures and in what unit, and **what a caller receives when the tolerance is not reached**: `return` (an unconverged preview, which is what a relaxation sweep is for) or `fail`. Enforced, not documented — an adapter promising `fail` cannot hand back an unconverged field. Landed with temperature-dependent conduction, the first physics here whose operator depends on its own solution, checked against the Kirchhoff closed form | [`mock_heat_nonlinear.py`](server/fenixspoon/solvers/mock_heat_nonlinear.py), [`solvers/base.py`](server/fenixspoon/solvers/base.py) | ✅ protocol 1.16 |
| **Three dimensions** — `regions3d`: a box filled with parametric solids (`box3d`, `cylinder3d`, `helix3d`), where a region may be `void` and cut material away instead of filling it. The kind buys a **refusal**, and it is depth: a plane section carries an unwritten "per unit depth", so a conduction solve on one returns a *sheet* resistance and nothing says so. `mesh3d` is `mesh2d` with a coordinate added; there is deliberately no `grid3d`. **The viewer did not change** — a `slice` query cuts a plane out of a solid and returns a `grid2d`, so a solid is visible without a WebGL backend | [`geometry.py`](server/fenixspoon/geometry.py), [`fields.py`](server/fenixspoon/fields.py), [ADR 0006](docs/adr/0006-three-dimensions.md) | ✅ protocol 1.17 |
| **DC conduction on a cut sleeve** — the physics 1.17 landed with: a helically cut conductive tube on a dielectric core, and its end-to-end resistance. The mock unrolls the wall (a cylinder is developable) and solves it in NumPy; the FEniCSx adapter meshes the solid and drops that assumption, so the pair disagrees exactly where the `developed_wall` declaration says it does. Both are held to the unrolled closed form. A lattice too coarse to resolve the slot is **refused** rather than answered — it came back 60× low, converged, with no warning | [`mock_conduction3d.py`](server/fenixspoon/solvers/mock_conduction3d.py), [`dolfinx_conduction3d.py`](server/fenixspoon/solvers/dolfinx_conduction3d.py) | ✅ protocol 1.17 |
| **Modal analysis** — natural frequencies and mode shapes as a third kind of question: no load, an answer that is a spectrum, and unrestrained structures supported with their three rigid-body modes counted rather than filtered. The frequencies are a curve whose abscissa is the mode number; the shapes are an index over artifacts | [`mock_modal.py`](server/fenixspoon/solvers/mock_modal.py), [`modes.py`](server/fenixspoon/modes.py), [ADR 0004](docs/adr/0004-a-mode-is-not-an-instant.md) | ✅ protocol 1.14 |
| **Axisymmetric sections** — a meridian (r, z) half-section of a body of revolution as a geometry kind of its own, so a plane solver refuses it with a `422` instead of quietly solving a slice. `rmin >= 0` is validated, a region may sit *on* the axis, and a section that never reaches the axis is legitimate — the sensor that asked for the kind starts at r = 20 mm | [`geometry.py`](server/fenixspoon/geometry.py), [`mock_electrostatics.py`](server/fenixspoon/solvers/mock_electrostatics.py), [ADR 0003](docs/adr/0003-axisymmetric-axis-label.md) | ✅ protocol 1.13 |
| **Optimization** — the other half of a study: an `optimization` object searches a bracket for the parameter value that minimises, maximises or hits a target on a declared metric. No run record, because the method is a pure function of the answers so far — a second run replays the same path at cache cost, and the report is recovered rather than stored. Reachable from every transport, HTTP included since 1.12, where the search runs on as a task the server owns and a page polls the trajectory | [`core/optimize.py`](server/fenixspoon/core/optimize.py) | ✅ protocol 1.12 |
| **JSON-RPC 2.0 over stdio** — `fenix-spoon rpc --stdio`: 28 methods, no port opened and no web framework imported, NDJSON out and both framings in | [`rpc/`](server/fenixspoon/rpc/), [`docs/08-json-rpc.md`](docs/08-json-rpc.md) | ✅ working |
| **MCP adapter** — the same operations as 15 tools for a Model Context Protocol host, bound to the RPC method table rather than to the core, so it cannot drift from the other transports | [`mcp_adapter.py`](server/fenixspoon/mcp_adapter.py), [`docs/09-mcp.md`](docs/09-mcp.md) | ✅ optional extra (`pip install "fenix-spoon[mcp]"`) |
| **CLI and Python API** — `fenix-spoon capability list`, `job submit`, `study run`… and the same operations in-process via `from fenixspoon import local` | [`commands.py`](server/fenixspoon/commands.py), [`local.py`](server/fenixspoon/local.py), [`docs/10-cli-and-python.md`](docs/10-cli-and-python.md) | ✅ working |
| **Cross-transport conformance** — one request rendered five ways must produce one answer, and one refusal must mean the same thing on each; the error partition lives in the shared fixture corpus | [`tests/test_conformance.py`](server/tests/test_conformance.py), [`protocol/fixtures/errors.json`](protocol/fixtures/errors.json) | ✅ working |
| **Browser demos** — the airfoil built from the three packages, a lift polar that keeps its geometry, design and study on the server and sweeps them, plus zero-dependency versions of both airfoil and solenoid kept as protocol references | [`examples/airfoil-2d/`](examples/airfoil-2d/), [`examples/solenoid-2d/`](examples/solenoid-2d/), [`examples/polar-sweep/`](examples/polar-sweep/) | ✅ working |
| **JS/TS SDK** — `@fenix-spoon/client`: typed protocol client with progress streaming, reconnection and runtime validators | [`client/packages/client/`](client/packages/client/) | ✅ working |
| **Geometry editor widget** — `<fs-geometry-2d>`: SVG-based parametric profile editor, keyboard-operable, emits protocol JSON | [`client/packages/geometry-2d/`](client/packages/geometry-2d/) | ✅ working |
| **Field viewer widget** — `<fs-viewer>`: canvas renderer *and explorer* for `grid2d`/`mesh2d` (a solid is seen by slicing it into one) — colormaps, contours, probe, sections, zoom/pan, vector glyphs, integral curves, capability-driven tools, all on data already received | [`client/packages/viewer/`](client/packages/viewer/) | ✅ working |
| **Curve widget** — `<fs-plot>`: the other half of a result. Axes with round ticks, a legend, a hover readout, log scales, and an opt-in inverted `y` for a `C_p` — never inferred from a trace's name | [`client/packages/plot/`](client/packages/plot/) | ✅ working |
| **Docker deployment** — one image with dolfinx + server, `docker compose up`; a worker override for API + Redis + N solver containers | [`Dockerfile`](server/Dockerfile), [`docker-compose.yml`](docker-compose.yml), [`docker-compose.workers.yml`](docker-compose.workers.yml) | ✅ working |
| **Distributed job execution** — `ExecutionBackend` with an in-process pool and an arq/Redis backend; progress crosses processes over pub/sub | [`backends.py`](server/fenixspoon/backends.py), [`worker.py`](server/fenixspoon/worker.py) | ✅ working |

## Quickstart (no FEniCSx required)

From the repository root with an activated Python 3.11+ environment, run

```bash
python -m pip install -e "./server[dev]"
npm --prefix client ci
npm --prefix client run build
python -m uvicorn fenixspoon.main:app --reload
```

Open [your first solve](http://127.0.0.1:8000/demo/first-solve/), the
[demo index and installed solvers](http://127.0.0.1:8000/demo/) or
[OpenAPI](http://127.0.0.1:8000/docs). Without Node, skip the two npm commands
and use the [standalone airfoil](http://127.0.0.1:8000/demo/airfoil-2d/index-vanilla.html).

With Docker (full FEniCSx runtime):

```bash
docker compose up --build
```

Or pull a published image instead of building — `ghcr.io/mandaloriat/fenix-spoon:latest`
for the FEniCSx runtime, `:latest-slim` for a ~100 MB image with the mock solvers only,
which is all front-end work needs.

For the multi-user shape — the API dispatching to worker containers rather than solving
itself — layer the worker override:

```bash
docker compose -f docker-compose.yml -f docker-compose.workers.yml up --scale worker=4
```

Without Docker, a conda environment works too (this is also how the FEniCSx test suite runs):

```bash
micromamba create -p ./fenicsenv -c conda-forge python=3.12 fenics-dolfinx python-gmsh \
    fastapi uvicorn pytest httpx
./fenicsenv/bin/pip install -e ./server
./fenicsenv/bin/pytest server/tests            # includes the `-m fenics` adapter tests
./fenicsenv/bin/uvicorn fenixspoon.main:app --app-dir server
```

## Server configuration

The server is configured from the environment; the defaults are meant for a laptop.

| Variable | Default | What it does |
|---|---|---|
| `FENIXSPOON_DATA_DIR` | `<tmp>/fenixspoon-jobs` | Where per-job artifacts, result payloads and the job database live. **Mount this** if job history should outlive the container |
| `FENIXSPOON_STORE` | `sqlite` | `sqlite` persists jobs under the data directory; `memory` keeps them in the process and loses them on restart |
| `FENIXSPOON_JOB_TIMEOUT` | `600` | Wall-clock seconds a solve may run; `0` disables. Cooperative — the worker is asked to stop |
| `FENIXSPOON_MAX_WORKERS` | core count | How many solves run at once *in-process*. Right for FEniCSx, which releases the GIL; lower it for Python-heavy solvers — see the [load test](docs/06-load-test.md) |
| `FENIXSPOON_REDIS_URL` | unset | Set it and the API stops solving: jobs go to a Redis queue that worker containers drain, and progress comes back over pub/sub. See [deployment](docs/05-deployment.md) |
| `FENIXSPOON_MAX_CELLS` | `2000000` | Cell budget for a single job; `0` disables. Checked at submit from the solver's own estimate, so an over-sized job is refused with an explanation instead of being killed halfway through |
| `FENIXSPOON_JOB_TTL` | `604800` (7 days) | How long a finished job's record, result and artifacts are kept; `0` keeps them forever. Swept hourly and at startup |
| `FENIXSPOON_API_KEYS` | unset (anonymous) | `"alice:secret,bob:secret"`. Set it and every route requires a key; each principal sees only its own jobs |
| `FENIXSPOON_CORS_ORIGINS` | `*`, or nothing when keys are set | Comma-separated allowed origins. Same-origin pages (including these demos) never need it |
| `FENIXSPOON_MAX_CONCURRENT_JOBS`<br>`FENIXSPOON_MAX_JOBS_PER_HOUR`<br>`FENIXSPOON_MAX_ARTIFACT_BYTES` | `0` (unlimited) | Per-principal quotas, refused at submit with a `429` |

Every finished job reports what it actually cost in the result's `stats` (`cells`, `dofs`,
`iterations`, `seconds` — whichever the adapter knows), which is what the caps should be set from.

Job history survives restarts: `GET /api/v1/jobs` pages through it, and a job that was mid-solve
when the process died comes back `failed` rather than hanging a client that polls it forever.

Locking a server to a team is one block of environment variables — see
[docs/05-deployment.md](docs/05-deployment.md), which also covers OIDC, reverse-proxy
WebSocket settings, and why there is no per-job memory ceiling yet.

## Architecture at a glance

```mermaid
flowchart LR
    subgraph Browser
        GE[Geometry editor widget] --> SDK[JS client SDK]
        SDK --> FV[Field viewer widget]
    end
    subgraph Server["Fenix Spoon server (Docker)"]
        API[FastAPI<br/>REST + WebSocket] --> JM[Job manager]
        JM --> SA[Solver adapters]
        SA --> DX[FEniCSx / dolfinx]
        SA --> MK[Mock NumPy solver]
        DX --> GM[Gmsh meshing]
    end
    SDK -- "POST /jobs · WS /events · GET /result" --> API
```

The full design, including the trade-offs (server-side vs client-side rendering, job queue options,
serialization formats), is in [`docs/02-architecture.md`](docs/02-architecture.md).

## Repository layout

```
├── docs/               # Survey, architecture, roadmap, wire protocol
├── protocol/fixtures/  # Shared conformance corpus — read by both pytest and vitest
├── server/             # Python package `fenixspoon` (FastAPI app + solvers) and tests
├── client/             # npm workspace: @fenix-spoon/{client,geometry-2d,viewer,plot}
├── examples/           # Self-contained browser demos (airfoil, solenoid, heat sink, polar)
└── docker-compose.yml
```

## Documentation

The [documentation site](https://mandaloriat.github.io/fenix-spoon/) is built from these
files; `make docs-serve` previews it locally.

1. [State of the art](docs/01-state-of-the-art.md) — what exists today, and the gap this project fills
2. [Architecture](docs/02-architecture.md) — components, choices, trade-offs
3. [Roadmap](docs/03-roadmap.md) — milestones M0 → M5
4. [Wire protocol](docs/04-wire-protocol.md) — the JSON contract between client and server
5. [Deployment](docs/05-deployment.md) — API keys, quotas, resource limits, CORS, reverse proxy
6. [Load test](docs/06-load-test.md) — the tested envelope, and how to reproduce it
7. [Protocol reference](docs/reference-protocol.md) — every model, generated from the code that validates it
8. [JSON-RPC over stdio](docs/08-json-rpc.md) — the local transport: methods, framing, errors
9. [MCP adapter](docs/09-mcp.md) — the tool vocabulary for Model Context Protocol hosts
10. [CLI and Python API](docs/10-cli-and-python.md) — the shell command and the in-process entrypoint
11. [Local agent interface](docs/07-local-agent-interface.md) — the design draft M2.5's issues
    were written against, kept for the reasoning rather than the specification; the milestone
    shipped, so where the two differ the implementation is the accurate one
12. [Decision records](docs/adr/index.md) — the few decisions that set a boundary rather than
    living next to one file's code, including the
    [test a protocol addition has to pass](docs/adr/0005-thin-about-physics-thick-about-claims.md)

[CHANGELOG.md](CHANGELOG.md) records what changed for the people building on the toolkit; the
wire protocol's own history is in [docs/04-wire-protocol.md](docs/04-wire-protocol.md).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). The roadmap issues are the best entry point.

## License

[MIT](LICENSE). Note that FEniCSx components (dolfinx, UFL, FFCx, Basix) are LGPL-3.0-or-later and
are used as external dependencies; the Docker images bundle them under their own licenses.
