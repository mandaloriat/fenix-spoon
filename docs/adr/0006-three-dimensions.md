# 0006 — Three dimensions, and the depth that was never written down

**Status:** accepted — *implemented as protocol 1.17,
[#25](https://github.com/mandaloriat/fenix-spoon/issues/25) in part*
**Affects:** the `regions3d` geometry kind, the `mesh3d` result kind, `BoundarySelector`,
`@fenix-spoon/client`, and `<fs-viewer>` (by not changing it)

## Context

Every geometry this protocol has carried is two-dimensional, and
[ADR 0005](0005-thin-about-physics-thick-about-claims.md) decision 4 left 3D in a deliberately
unfinished state. It ruled on half of it — *"3D passes as a result kind — but the renderer is not
protocol"* — and it left `step3d` explicitly **unasked**:

> The test says the question is not "does someone want to draw that shape" but "what can be
> refused or declared once the protocol knows the shape is a spline". That question has not been
> answered, and this record is what makes answering it a prerequisite rather than an afterthought.

This record answers it for a solid body, and declines to answer it for an imported one.

The case that forced it is a **helically-cut conductive tube**: a cylinder of known radius, wall
thickness and length, with a spiral slot of known width, pitch and turn count removed from it,
around a dielectric core, whose end-to-end DC resistance is the wanted number. Nothing about that
shape can be said today, and — this is the part that matters — the *reason* is not that it is
hard to draw.

## Decision

### 1. The admission test passes, and what it passes on is **depth**.

Every 2-D kind here carries an unwritten "per unit depth". It is unwritten because in two
dimensions there is nowhere to write it: `regions2d` has `bounds` and regions and no third
number, so a conduction solve over one returns a **sheet** resistance, and a caller who meant a
real body has no way to say so and no way to be told. The solver accepts the payload and answers
a different problem, confidently.

That is the same failure `axisymmetric2d` was admitted to prevent, in the same words the wire
protocol used for it: *the failure mode was a wrong number rather than an error*. 1.13 closed it
from the revolved side by making the first coordinate a radius; this closes it from the extruded
side by making the third coordinate exist.

So the answer to ADR 0005's question — *what can the server now refuse, or a consumer check, that
without this lives only inside an adapter's source?* — is four things, and none of them is
convenience:

- **A plane solver refuses a solid.** `geometry_types` already carries the list and the job
  submission already returns `422` when a kind is not in it. `regions3d` costs that machinery
  nothing and gains the refusal that 2-D-only made unstateable.
- **`axis: "z"` becomes refusable on a plane geometry.** `NearSelector.axis` widens to
  `x | y | z`, and the three 2-D kinds **reject** `z`. Without the rejection, widening the field
  would create a selector that resolves to a predicate false everywhere — a condition applied to
  nothing, which is precisely what [#85](https://github.com/mandaloriat/fenix-spoon/issues/85)
  exists to make impossible.
- **`box` and `box3d` refuse each other.** A 4-tuple box on a solid would have to mean
  "unbounded in z", and a 6-tuple on a plane section would have to mean the z entries are
  decoration. Both readings are inventions; a closed discriminated pair says so instead.
- **`points` is refused in three dimensions.** `PointsSelector` and `spanned_edges` are defined
  over the vertices of a `Polygon2D`. A cylinder has no vertex list, so the honest answer is a
  `422` naming the selectors that do work, not a predicate that quietly matches nothing.

### 2. What 3D does **not** buy, stated so it is not claimed later.

It adds no physical semantics FEniCS lacks. A tetrahedral mesh in three dimensions is dolfinx's
native object; `x[2]` needs no protocol to exist. This is decision 1 of ADR 0005 holding — *thin
about physics* — and it is worth writing down because "we added 3D" reads like a large physical
claim and is not one. What is added is the **declaration**: that this body has a thickness, that
this face is addressable, that this result's points have three coordinates. The physics was
always available to an adapter.

The corollary is that the *first* 3-D physics is not part of this decision. Conduction is what
motivated it; the kind is not shaped around conduction, and an adapter is not a protocol change.

### 3. `regions3d` is the filled region map again, with primitives and one new flag.

Not a new concept: `Regions2D` and `Axisymmetric2D` are already one map of materials read against
different physics, and `_check_region_map` is already the single function that says what a map
*is*. `regions3d` is the third reading — painter's order, later wins, unique names, an open
scalar `material` dict, the same `background`-is-the-solver's-choice rule.

The shapes are parametric solids (`box3d`, `cylinder3d` with an optional `inner_radius`,
`helix3d`) rather than a boundary representation, and that is what keeps 1.8 and 1.9 working: a
face of a primitive is nameable *by construction*, so a load case still has something to bind to.

**The one addition is `void`.** A region marked void is cut out of the mesh rather than filled.
The precedent is in the tree — `domain2d` cuts its `obstacle` out while `regions2d` fills — and
this case needs both at once: a solid core, a solid wall, and a helical slot removed from the
wall. Making it a flag on the ordered list rather than a second list is what keeps painter's
order meaningful, since *when* the cut happens relative to the fills is the whole of what the
order means.

It buys its own refusal, which is why it is a field rather than a convention: a `void` region
carrying a non-empty `material` is rejected. Properties on an absence describe nothing, and a
payload that carries them is one whose author meant something else.

### 4. Rejected: the crossing test, in three dimensions.

`_outlines_cross` refuses partially overlapping outlines in 2-D for two stated reasons —
downstream meshers hang on self-intersections, and partial overlap is an ambiguous material
assignment. Neither survives the move.

OCC's `fragment` resolves overlapping solids deterministically rather than hanging, and painter's
order already resolves the ambiguity the 2-D rule was protecting against — it is the *same*
resolution, applied by the same rule, in a case where the mesher can carry it out. A general
solid-solid proper-intersection test would cost a boolean evaluation per pair to buy a refusal
that no longer has a failure behind it.

So the rule lapses for `regions3d`, and this is the record that says it lapsed on purpose. If a
3-D mesher is later found to hang on a configuration painter's order accepts, the reason to
reinstate it will be that failure, not the symmetry with 2-D.

### 5. Rejected: `grid3d`.

`grid2d` earns its place because a raster is what a mock solver produces cheaply and what a canvas
draws directly. In three dimensions it is neither: the sample count goes as the cube, the payload
becomes tens of megabytes for a resolution that would still be coarse, and a tetrahedral mesh
already carries everything a consumer would ask a raster for. One field result kind for 3-D, not
two.

### 6. A slice of a 3-D result is a 2-D result, so the viewer does not change.

This is ADR 0005 decision 4's other half being honoured rather than worked around. The renderer is
product; `<fs-viewer>` is a canvas renderer for `grid2d` and `mesh2d` and stays exactly that.

What lands instead is a **`slice` field query**: an axis-aligned plane through a `mesh3d`,
returning a `grid2d` payload. Not a new format — the kind the widget has drawn since 1.0 — so the
browser story for three dimensions costs zero lines of rendering code, and the full field travels
as a VTK artifact for the tool that is actually good at it.

The WebGL backend the roadmap reserved for "the first 3D result kind" is therefore *still*
reserved. It is a product decision that can now be made on its merits, with a working 3-D pipeline
already behind it, instead of being the thing blocking the wire.

### 7. `step3d` stays unasked, and the reason is now writable.

ADR 0005 could say only that the question had not been answered. It can now be said more sharply:
**an imported face has no stable name.** Protocol 1.8 addresses a boundary by topology, by point
id, or by position; a STEP body offers no topology the protocol knows, no ids that survive a
re-import, and position selectors alone cannot name "the fillet" on a part someone else authored.
A load case binding to a face that silently moved between imports is the #85 failure with a longer
fuse.

`regions3d` does not anticipate that answer and must not be read as a step toward it. Parametric
primitives are addressable *because* the protocol constructed them.

## Consequences

- Protocol 1.17, additive. A 1.0 client is unaffected; a client that never receives `mesh3d`
  sees exactly what 1.16 showed it.
- `FENIXSPOON_MAX_CELLS` stops being a backstop and becomes the primary defence. A 3-D result is
  the first payload whose *inline* size can be a problem, and the existing cap already refuses at
  submit from the adapter's own estimate — so a 3-D adapter that does not implement
  `estimate_cells` honestly is a defect, not an omission.
- The 2-D kinds gain refusals they did not have: `z` and `box3d` are now things they say no to.
  That is a widening of the protocol that makes the *existing* kinds stricter, which is the
  ranking ADR 0005 decision 3 asked for.
- `_planar` in `boundaries.py` becomes dimension-aware. Its docstring currently explains why the
  third row is *discarded* — dolfinx passes `(3, N)` for every mesh whatever its topological
  dimension — and that reasoning is right for a plane geometry and wrong for a solid. One helper,
  two readings, chosen by the geometry rather than by the caller.
- If a later kind is a **surface embedded in three dimensions** — a shell, where the topological
  dimension is 2 and the geometric one is 3 — this record does not cover it. It would be a third
  reading of the coordinate question, and the thin-shell approximation it implies is an
  `Assumption` a capability declares rather than something a geometry kind asserts.
