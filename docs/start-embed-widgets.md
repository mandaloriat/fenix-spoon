# Embed the widgets

Build a page that sends an edited shape to a solver, shows progress, then lets the reader
probe the result. The SDK handles the HTTP and WebSocket requests. The editor and viewer
are custom elements, so a plain HTML file is enough.

[Try the full wind tunnel in Spoon Physics](https://lab.andolfatto.eu/experiments/airfoil/){ .md-button }

## Run your first example

From a repository checkout, with Python 3.11+ and Node.js installed, run these commands
from the repository root in an activated virtual environment.

```bash
python -m pip install -e ./server
npm --prefix client ci
npm --prefix client run build
python -m uvicorn fenixspoon.main:app
```

Open [the example on your server](http://127.0.0.1:8000/demo/first-solve/).
Press **Run preview** and probe the speed field. Move a point and run again.
The example uses the NumPy adapter and works without FEniCSx.

## The complete page

Edit [examples/first-solve/index.html](https://github.com/mandaloriat/fenix-spoon/blob/main/examples/first-solve/index.html)
or copy the code to another HTML file under `examples/`. Open that file under `/demo/` on
the running server. The import map needs the built modules served at `/packages/`.

```html
--8<-- "index.html"
```

The submit handler takes a snapshot of `editor.value`. Even if someone drags another point
while the job runs, the viewer receives the outline that produced the field.
`job.wait()` listens for events and fetches the result on completion.

## Choose components

| Package | Use |
|---|---|
| `@fenix-spoon/client` | Submit a job, stream progress, fetch results |
| `@fenix-spoon/geometry-2d` | Edit a profile and read a complete `domain2d` from `editor.value` |
| `@fenix-spoon/viewer` | Explore grid and mesh fields, including slices of 3D results |
| `@fenix-spoon/plot` | Draw a surface distribution or a response curve from a parameter sweep |

[See the gallery](gallery.md) for a lift polar, magnetic circuit and heat sink.

## The editor

```html
<fs-geometry-2d bounds="-1,-1,2,1" mode="spline"></fs-geometry-2d>
```

Read or assign `element.value` for the whole geometry. Use `element.controlPoints` to edit the handles. The editor emits `change` on each committed edit. Points
are draggable with mouse or keyboard, `mode="spline"` samples a closed centripetal
Catmull–Rom curve through them, and undo/redo is built in.

Two behaviours worth knowing. The spline **bulges outside its control points** — that is
what interpolation with tangents does, and it is why the sampled outline, not the control
hull, is what gets validated. And changing `bounds` re-clamps the points and clears the
history, because an undo that restored a point outside the new box would produce geometry
the server rejects.

## The viewer

```html
<fs-viewer field="psi" colormap="viridis" contours="12"></fs-viewer>
```

Set `element.result` to a result envelope and it renders. It handles `grid2d` and `mesh2d`,
draws a colorbar and iso-contours, and probes values on hover. `element.fields` lists the
field names in the current result, which is what you build a selector from.

For a solid, request a plane with the `slice` field query and show the resulting grid.
See [how the protocol handles 3D](adr/0006-three-dimensions.md).

### Making it explorable

Add `interactive` and the viewer gains wheel and pinch zoom, drag pan, and keyboard
navigation. Everything works on the arrays the page already has — **no operation submits a
job**, and none needs a newer server:

```html
<fs-viewer interactive mode="pan" toolbar="pan,probe,fit-domain,reset"
           vectors="velocity" streamlines="velocity"></fs-viewer>
```

```js
viewer.geometry = editor.value;         // "fit geometry" and the outline overlay
viewer.fieldUnits = { T: 'degC', flux: 'W/m^2' };
viewer.range = { min: 20, max: 120 };   // pin the scale to compare two solves
const cut = viewer.sampleSection([0, -0.5], [0, 0.5], { samples: 200 });
```

Three things are worth knowing before you wire a toolbar:

- **Navigation is opt-in.** Without `interactive` the element behaves exactly as it did
  before: it draws, and it reads out on hover. A page that layers the editor over the viewer
  is the one that has to decide which of the two owns a drag, which is what `mode` is for —
  set `viewer.mode = 'none'` while the user edits the profile.
- **Ask before you offer a tool.** `viewer.capabilities` gives each one an `available` flag
  and, when it is false, a sentence to show. A result with no vector field cannot have
  integral curves, and the viewer says why instead of drawing nothing.
- **Curves are integral curves, not "flow lines".** The viewer integrates a *vector* field
  and refuses to invent one from a scalar. Your application submitted the job, so it is the
  one that knows the vector is a velocity and can call them flow lines on screen.

The full surface — properties, attributes and the `fs-*` events — is in the
[viewer package README](https://github.com/mandaloriat/fenix-spoon/tree/main/client/packages/viewer),
and the boundary between what the viewer does and what your application supplies is
[ADR 0001](adr/0001-explorable-viewer.md).

### Keeping the two widgets in step

When the viewer is zoomed, an editor layered over it has to follow, or its control points
stop landing where the user sees them:

```js
viewer.addEventListener('fs-viewport-change', (event) => {
  editor.viewBox = event.detail.viewport;   // display only — `bounds` stays the domain
});
```

`viewBox` reframes what the editor draws without touching the geometry. `bounds` is still
the protocol's domain rectangle, and changing *that* re-clamps the points.

## Validators, when you do not trust the source

The SDK exports the runtime validators used by the conformance suite:

```js
import { validateJobResult, validateGeometry } from '@fenix-spoon/client';

const result = validateJobResult(await response.json());  // throws with a specific message
```

The client's own methods do *not* validate — they cast, because the server is usually
your own. Reach for these when a payload arrives from somewhere else: a saved file, a
paste, another service. They mirror the server's pydantic rules and both sides are tested
against the same fixture corpus, so what one accepts the other does too.
