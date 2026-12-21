# Fenix Spoon

**Build an interactive simulation from a Python solver.** Give the solver a name and a
parameter schema. Use the same model from a web page, a Python script, the CLI or an MCP host.
Fenix Spoon provides the job queue, progress stream, results and embeddable browser tools.

[Try Spoon Physics](https://lab.andolfatto.eu/){ .md-button .md-button--primary }
[Build your first page](start-embed-widgets.md){ .md-button }

## See what the toolkit can do

[Spoon Physics](https://github.com/mandaloriat/spoon-physics) is a teaching application built
with this toolkit. Each live experiment adds its own solver, controls and verification.

| Try it in a browser | What to look for |
|---|---|
| [Wind tunnel](https://lab.andolfatto.eu/experiments/airfoil/) | Reshape the wing, compute lift and explore velocity streamlines. |
| [Truss bridge](https://lab.andolfatto.eu/experiments/truss/) | Move a joint and check which member reaches its limit. |
| [Heat sink](https://lab.andolfatto.eu/experiments/heatsink/) | Compare a cross-section with a cut through the solid. |
| [Gap sensor](https://lab.andolfatto.eu/experiments/sensor/) | Compare a calibration curve against measured data. |

## Start where you are

<div class="grid cards" markdown="1">

- **[Embed the widgets](start-embed-widgets.md)**

    You have a front-end and want a geometry editor and a field viewer in it. Two custom
    elements and an SDK; no framework required.

- **[Deploy the server](start-deploy-server.md)**

    You want the simulation server running for a team, with API keys, quotas and worker
    containers.

- **[Write a solver adapter](start-write-a-solver.md)**

    You have physics of your own. A solver is one class; the server needs no changes to
    accept it.

- **[See it working first](gallery.md)**

    Four worked examples with screenshots — potential flow, magnetostatics, a heat sink whose
    controls the server generates, and a lift polar swept from the browser.

</div>

## Available components

| Piece | State |
|---|---|
| Simulation server: jobs, progress streaming, cancellation, budgets, persistence, auth | working |
| FEniCSx adapters for nine physics: potential flow, magnetostatics, steady, transient and nonlinear heat, elasticity, axisymmetric electrostatics, natural frequencies, 3-D DC conduction | validated against dolfinx 0.11 |
| Pure-NumPy mock solvers mirroring every one of them | working — the whole loop runs without FEniCSx |
| Wire protocol 1.17 with a shared conformance corpus | implemented, checked from both sides |
| Four browser packages: SDK, geometry editor, field viewer, curve plot | working — a solid is viewed by slicing it, so 3-D needed no new widget |
| Distributed execution: arq workers behind Redis | working |
| The same core from a local process: JSON-RPC over stdio, MCP, a CLI and a Python API | working |

Milestones M1, M2 and M2.5 are complete and M3 is, apart from a Helm chart. The
[roadmap](03-roadmap.md) tracks the rest — and
[driving the same core from a local process](07-local-agent-interface.md) rather than a browser
is no longer among it: that document is now a record of what was built rather than a plan.

## The one design decision worth knowing up front

**The protocol is the product.** The widgets and the server are replaceable; the JSON
contract between them is what makes the pieces compose. A consequence you will meet
early: solvers are *declarative*. A client picks a named solver and passes typed
parameters — it never sends code. "FEniCS as a service" that accepts Python from the
client is remote code execution with extra steps, so this toolkit does not offer it.
Custom physics is added by [deploying an adapter](start-write-a-solver.md), server-side.
