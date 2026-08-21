/**
 * Runtime validators for protocol payloads.
 *
 * TypeScript types vanish at runtime, so these exist for two reasons: consumers get a
 * real error on a malformed payload instead of `undefined` three layers later, and the
 * shared fixture corpus in `protocol/fixtures/` can be checked against the SDK exactly
 * as it is against the server's pydantic models — the two sides cannot drift silently.
 *
 * The rules mirror the pydantic validators; where the server rejects, these reject.
 */

import type {
  ArtifactRef,
  Axisymmetric2D,
  BoundarySpec,
  Bounds2D,
  Bounds3D,
  FrameRef,
  Geometry,
  JobEvent,
  JobRequest,
  JobResult,
  ModeRef,
  Point3D,
  Polygon2D,
  Region2D,
  Region3D,
  Regions2D,
  Regions3D,
  Series1DData,
  Shape3D,
  SeriesAxis,
  SeriesTrace,
} from './types.js';

export class ProtocolValidationError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'ProtocolValidationError';
  }
}

function fail(message: string): never {
  throw new ProtocolValidationError(message);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function requireNumber(value: unknown, what: string): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    fail(`${what} must be a finite number, got ${JSON.stringify(value)}`);
  }
  return value;
}

/**
 * Integer fields, matching pydantic: a lossless float like `5.0` is fine (JSON has no
 * int/float distinction anyway), a fractional one like `5.5` is not.
 */
function requireInteger(value: unknown, what: string, { min }: { min?: number } = {}): number {
  const parsed = requireNumber(value, what);
  if (!Number.isInteger(parsed)) {
    fail(`${what} must be an integer, got ${JSON.stringify(value)}`);
  }
  if (min !== undefined && parsed < min) {
    fail(`${what} must be >= ${min}, got ${parsed}`);
  }
  return parsed;
}

function requireBounds(value: unknown): Bounds2D {
  if (!Array.isArray(value) || value.length !== 4) {
    fail('bounds must be [xmin, ymin, xmax, ymax]');
  }
  const [xmin, ymin, xmax, ymax] = value.map((v, i) => requireNumber(v, `bounds[${i}]`));
  if (!(xmax! > xmin!) || !(ymax! > ymin!)) {
    fail('bounds must satisfy xmin < xmax and ymin < ymax');
  }
  return [xmin!, ymin!, xmax!, ymax!];
}

function requireBounds3D(value: unknown): Bounds3D {
  if (!Array.isArray(value) || value.length !== 6) {
    fail('bounds must be [xmin, ymin, zmin, xmax, ymax, zmax]');
  }
  const parsed = value.map((v, i) => requireNumber(v, `bounds[${i}]`));
  for (let axis = 0; axis < 3; axis += 1) {
    if (!(parsed[axis + 3]! > parsed[axis]!)) {
      fail('bounds must satisfy xmin < xmax, ymin < ymax and zmin < zmax');
    }
  }
  return parsed as Bounds3D;
}

/**
 * One `[x, y, z]` triple per node, for every named vector field.
 *
 * A sibling of `requireVectorFields` rather than a widened version of it, and the reason is
 * the check itself: a two-component entry in a `mesh3d` is a `mesh2d` payload under the wrong
 * kind, and a helper that accepted either length would be exactly the one that let it through.
 */
function requireVectorFields3D(
  value: unknown,
  expected: number,
  label: string,
): Record<string, Point3D[]> {
  if (value === undefined) return {};
  if (!isRecord(value)) fail(`${label} must be an object`);
  const out: Record<string, Point3D[]> = {};
  for (const [name, vectors] of Object.entries(value)) {
    if (!Array.isArray(vectors)) fail(`${label} ${name} must be an array`);
    if (vectors.length !== expected) {
      fail(`${label} ${name} has ${vectors.length} entries, expected ${expected}`);
    }
    out[name] = vectors.map((vector, i) => {
      if (!Array.isArray(vector) || vector.length !== 3) {
        fail(`${label} ${name}[${i}] must be [x, y, z]`);
      }
      return vector.map((component, k) =>
        requireNumber(component, `${label} ${name}[${i}][${k}]`),
      ) as Point3D;
    });
  }
  return out;
}

function requireScalarMap(value: unknown, what: string): Record<string, number> {
  if (value === undefined) return {};
  if (!isRecord(value)) fail(`${what} must be an object of numbers`);
  for (const [key, entry] of Object.entries(value)) requireNumber(entry, `${what}.${key}`);
  return value as Record<string, number>;
}

/** Do segments p1-p2 and p3-p4 cross at an interior point of both? */
function properlyIntersect(
  p1: readonly [number, number],
  p2: readonly [number, number],
  p3: readonly [number, number],
  p4: readonly [number, number],
): boolean {
  const orient = (
    a: readonly [number, number],
    b: readonly [number, number],
    c: readonly [number, number],
  ) => (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
  const d1 = orient(p3, p4, p1);
  const d2 = orient(p3, p4, p2);
  const d3 = orient(p1, p2, p3);
  const d4 = orient(p1, p2, p4);
  return d1 > 0 !== d2 > 0 && d3 > 0 !== d4 > 0;
}

export function validatePolygon2D(value: unknown, what = 'polygon'): Polygon2D {
  if (!isRecord(value) || value.type !== 'polygon2d') fail(`${what} must have type "polygon2d"`);
  const points = value.points;
  if (!Array.isArray(points) || points.length < 3) {
    fail(`${what} needs at least 3 points`);
  }
  const parsed = points.map((point, i) => {
    if (!Array.isArray(point) || point.length !== 2) fail(`${what} point ${i} must be [x, y]`);
    return [
      requireNumber(point[0], `${what} point ${i} x`),
      requireNumber(point[1], `${what} point ${i} y`),
    ] as [number, number];
  });

  const n = parsed.length;
  for (let i = 0; i < n; i += 1) {
    const a = parsed[i]!;
    const b = parsed[(i + 1) % n]!;
    if (a[0] === b[0] && a[1] === b[1]) fail(`${what} has duplicate consecutive points at ${i}`);
  }
  // Simple polygons only: self-intersections can hang downstream meshers, so the
  // server rejects them and so do we, rather than let the round trip fail late.
  for (let i = 0; i < n; i += 1) {
    for (let j = i + 1; j < n; j += 1) {
      if (j === i + 1 || (i === 0 && j === n - 1)) continue;
      if (properlyIntersect(parsed[i]!, parsed[(i + 1) % n]!, parsed[j]!, parsed[(j + 1) % n]!)) {
        fail(`${what} must not self-intersect (edges ${i} and ${j} cross)`);
      }
    }
  }
  return { type: 'polygon2d', points: parsed };
}

/**
 * Every vertex strictly inside the bounds — except, for a meridian section, the axis.
 *
 * `onAxis` mirrors the server's one relaxation (protocol 1.13): a body of revolution that is
 * solid on its own axis has its outline *on* the left edge, so refusing that would make the
 * commonest axisymmetric shape unrepresentable. It applies only where that edge is r = 0.
 */
function requireInsideBounds(
  polygon: Polygon2D,
  bounds: Bounds2D,
  what: string,
  { onAxis = false }: { onAxis?: boolean } = {},
): void {
  const [xmin, ymin, xmax, ymax] = bounds;
  for (const [x, y] of polygon.points) {
    if (onAxis && x === xmin && y > ymin && y < ymax) continue;
    if (!(x > xmin && x < xmax && y > ymin && y < ymax)) {
      fail(`${what} points must lie strictly inside the domain bounds`);
    }
  }
}

/**
 * The rules a *filled region map* obeys, shared by `regions2d` and `axisymmetric2d`.
 *
 * One function for both kinds, as on the server and for the same reason: two copies of
 * "regions must be disjoint or fully nested" would drift, and the drift would be a payload
 * legal as a plane section and illegal as a meridian one for no reason a caller could see.
 */
function validateRegions(
  value: Record<string, unknown>,
  bounds: Bounds2D,
  kind: string,
  { onAxis = false }: { onAxis?: boolean } = {},
): Region2D[] {
  const regions = value.regions;
  if (!Array.isArray(regions) || regions.length < 1) fail(`${kind} needs at least one region`);
  const parsed = regions.map((region, i) => {
    if (!isRecord(region)) fail(`region ${i} must be an object`);
    if (typeof region.name !== 'string' || region.name.length === 0) {
      fail(`region ${i} needs a non-empty name`);
    }
    const shape = validatePolygon2D(region.shape, `region ${region.name}`);
    requireInsideBounds(shape, bounds, `region ${region.name}`, { onAxis });
    return {
      name: region.name,
      shape,
      material: requireScalarMap(region.material, `region ${region.name} material`),
    };
  });
  const names = new Set(parsed.map((r) => r.name));
  if (names.size !== parsed.length) fail('region names must be unique');
  for (let i = 0; i < parsed.length; i += 1) {
    for (let j = i + 1; j < parsed.length; j += 1) {
      if (outlinesCross(parsed[i]!.shape.points, parsed[j]!.shape.points)) {
        fail(
          `regions ${parsed[i]!.name} and ${parsed[j]!.name} overlap partially; ` +
            'regions must be disjoint or fully nested',
        );
      }
    }
  }
  return parsed;
}

/**
 * The named boundaries a geometry carries (protocol 1.8), kept rather than dropped.
 *
 * Every validator here rebuilds its value field by field, which is what makes a field nobody
 * wired up vanish silently — and this one had. Since `validateJobRequest` runs a geometry
 * through here on its way to the server, a caller who checked its request before sending it
 * got back a geometry with its boundary *names* removed, and then a 422 for a load case
 * naming a boundary that no longer existed. The 1.13 coax section is the case that made this
 * load-bearing: its electrodes are named boundaries, so validating it destroyed it.
 *
 * The check is deliberately shallow — a name, a selector object, and names unique within one
 * geometry, which is what the server enforces at this level. Re-implementing the five
 * selector families here would be a second place for them to drift, and the failure that
 * matters is losing the field, not accepting a malformed selector the server will refuse.
 */
function validateBoundaries(value: unknown, dimension: 2 | 3): BoundarySpec[] | undefined {
  if (value === undefined) return undefined;
  if (!Array.isArray(value)) fail('boundaries must be an array');
  const parsed = value.map((entry, i) => {
    if (!isRecord(entry)) fail(`boundary ${i} must be an object`);
    if (typeof entry.name !== 'string' || entry.name.length === 0) {
      fail(`boundary ${i} needs a non-empty name`);
    }
    if (!isRecord(entry.select) || typeof entry.select.type !== 'string') {
      fail(`boundary ${entry.name} needs a select with a type`);
    }
    checkSelectorDimension(entry.select, entry.name, dimension);
    return entry as unknown as BoundarySpec;
  });
  const names = new Set(parsed.map((entry) => entry.name));
  if (names.size !== parsed.length) fail('boundary names must be unique within one geometry');
  return parsed;
}

/**
 * Refuse a selector that names coordinates the geometry does not have (protocol 1.17).
 *
 * Mirrors the server rule rather than approximating it, because the failure it prevents is
 * silent on both sides: a selector matching nothing is a boundary condition left out of the
 * assembly, on a solve that runs and answers a different problem.
 */
function checkSelectorDimension(selector: Record<string, unknown>, name: string, dimension: 2 | 3): void {
  if (selector.type === 'all_of') {
    if (!Array.isArray(selector.of)) fail(`boundary ${name}: all_of needs an \`of\` array`);
    for (const inner of selector.of) {
      if (isRecord(inner) && typeof inner.type === 'string') {
        checkSelectorDimension(inner, name, dimension);
      }
    }
    return;
  }
  if (dimension === 2) {
    if (selector.type === 'near' && selector.axis === 'z') {
      fail(
        `boundary ${name} selects \`near\` on axis 'z', but this geometry is a plane section ` +
          'and has no third coordinate; the selector would match nothing',
      );
    }
    if (selector.type === 'box3d') {
      fail(`boundary ${name} uses a \`box3d\` selector on a plane geometry; use \`box\``);
    }
    return;
  }
  if (selector.type === 'box') {
    fail(
      `boundary ${name} uses a plane \`box\` selector on a solid geometry; use \`box3d\`. A ` +
        "four-entry box here would have to mean 'unbounded in z', which is a guess",
    );
  }
  if (selector.type === 'points') {
    fail(
      `boundary ${name} uses a \`points\` selector on a solid geometry: point ids name ` +
        'vertices of a polygon2d outline, and a parametric solid has none',
    );
  }
}

/** `{...spread}` of an optional field, so an absent one stays absent rather than becoming null. */
function withBoundaries<T>(geometry: T, boundaries: BoundarySpec[] | undefined): T {
  return boundaries === undefined ? geometry : { ...geometry, boundaries };
}

export function validateGeometry(value: unknown): Geometry {
  if (!isRecord(value)) fail('geometry must be an object');
  if (value.type === 'regions3d') return validateRegions3D(value);
  const boundaries = validateBoundaries(value.boundaries, 2);
  if (value.type === 'domain2d') {
    const bounds = requireBounds(value.bounds);
    const obstacle = validatePolygon2D(value.obstacle, 'obstacle');
    requireInsideBounds(obstacle, bounds, 'obstacle');
    return withBoundaries({ type: 'domain2d' as const, bounds, obstacle }, boundaries);
  }
  if (value.type === 'regions2d') {
    const bounds = requireBounds(value.bounds);
    const geometry: Regions2D = {
      type: 'regions2d',
      bounds,
      regions: validateRegions(value, bounds, 'regions2d'),
      background: requireScalarMap(value.background, 'background'),
    };
    return withBoundaries(geometry, boundaries);
  }
  if (value.type === 'axisymmetric2d') {
    const bounds = requireBounds(value.bounds);
    // The rule the kind exists for. A negative radius is not a domain a body of revolution
    // has — it is a plane section that has been mislabelled, and a solver would answer it
    // rather than refuse it.
    if (bounds[0] < 0) {
      fail(
        `rmin must be >= 0 for an axisymmetric section, got ${bounds[0]}: the first ` +
          'coordinate is a radius',
      );
    }
    const geometry: Axisymmetric2D = {
      type: 'axisymmetric2d',
      bounds,
      regions: validateRegions(value, bounds, 'axisymmetric2d', { onAxis: bounds[0] === 0 }),
      background: requireScalarMap(value.background, 'background'),
    };
    return withBoundaries(geometry, boundaries);
  }
  fail(`unknown geometry type ${JSON.stringify(value.type)}`);
}

/**
 * A solid region map (protocol 1.17).
 *
 * Two rules of the plane map deliberately do **not** carry over. Regions are checked against
 * `bounds` by their bounding box, since a primitive has no vertices; and partially overlapping
 * solids are *allowed*, because OCC resolves them deterministically and painter's order says
 * which material wins. See ADR 0006 decision 4 — the crossing rule lapsed on purpose.
 */
function validateRegions3D(value: Record<string, unknown>): Regions3D {
  const bounds = requireBounds3D(value.bounds);
  const boundaries = validateBoundaries(value.boundaries, 3);
  if (!Array.isArray(value.regions) || value.regions.length === 0) {
    fail('regions3d needs at least one region');
  }
  const regions = value.regions.map((entry, i) => validateRegion3D(entry, i, bounds));
  const names = new Set(regions.map((region) => region.name));
  if (names.size !== regions.length) fail('region names must be unique');
  if (regions.every((region) => region.void === true)) {
    fail('every region is void, so nothing is left to mesh');
  }
  const geometry: Regions3D = {
    type: 'regions3d',
    bounds,
    regions,
    background: requireScalarMap(value.background, 'background'),
  };
  return withBoundaries(geometry, boundaries);
}

function validateRegion3D(value: unknown, index: number, bounds: Bounds3D): Region3D {
  if (!isRecord(value)) fail(`region ${index} must be an object`);
  if (typeof value.name !== 'string' || value.name.length === 0) {
    fail(`region ${index} needs a non-empty name`);
  }
  const isVoid = value.void === true;
  const material = requireScalarMap(value.material, `region ${value.name} material`);
  if (isVoid && Object.keys(material).length > 0) {
    fail(
      `region ${value.name} is void and also carries material: properties on an absence ` +
        'describe nothing',
    );
  }
  const shape = validateShape3D(value.shape, `region ${value.name}`);
  requireInsideBounds3D(shape, bounds, `region ${value.name}`);
  const region: Region3D = { name: value.name, shape, material };
  return isVoid ? { ...region, void: true } : region;
}

function validateShape3D(value: unknown, what: string): Shape3D {
  if (!isRecord(value) || typeof value.type !== 'string') fail(`${what} needs a shape with a type`);
  if (value.type === 'box3d') {
    const min = requirePoint3D(value.min, `${what} min`);
    const max = requirePoint3D(value.max, `${what} max`);
    for (let axis = 0; axis < 3; axis += 1) {
      if (!(max[axis]! > min[axis]!)) fail(`${what}: box3d needs max > min on every axis`);
    }
    return { type: 'box3d', min, max };
  }
  if (value.type === 'cylinder3d') {
    const shape = {
      type: 'cylinder3d' as const,
      base: requirePoint3D(value.base, `${what} base`),
      axis: value.axis === undefined ? ([0, 0, 1] as Point3D) : requirePoint3D(value.axis, `${what} axis`),
      height: requirePositive(value.height, `${what} height`),
      radius: requirePositive(value.radius, `${what} radius`),
      inner_radius: value.inner_radius === undefined ? 0 : requireNumber(value.inner_radius, `${what} inner_radius`),
    };
    if (shape.inner_radius < 0) fail(`${what}: inner_radius must be >= 0`);
    if (shape.inner_radius >= shape.radius) {
      fail(`${what}: a tube whose bore reaches its outer surface has no wall`);
    }
    requireDirection(shape.axis, what);
    return shape;
  }
  if (value.type === 'helix3d') {
    const shape = {
      type: 'helix3d' as const,
      base: requirePoint3D(value.base, `${what} base`),
      axis: value.axis === undefined ? ([0, 0, 1] as Point3D) : requirePoint3D(value.axis, `${what} axis`),
      inner_radius: requireNumber(value.inner_radius, `${what} inner_radius`),
      outer_radius: requirePositive(value.outer_radius, `${what} outer_radius`),
      width: requirePositive(value.width, `${what} width`),
      pitch: requirePositive(value.pitch, `${what} pitch`),
      turns: requirePositive(value.turns, `${what} turns`),
    };
    if (shape.inner_radius < 0) fail(`${what}: inner_radius must be >= 0`);
    if (shape.inner_radius >= shape.outer_radius) {
      fail(`${what}: helix3d inner_radius must be less than outer_radius`);
    }
    requireDirection(shape.axis, what);
    // The refusal the width convention is *for*: `width` is measured perpendicular to the
    // path, so the strip left between turns is computable from the payload — and a slot wider
    // than the perpendicular turn spacing severs the body into disconnected pieces.
    if (helixLandWidth(shape) <= 0) {
      fail(
        `${what}: a slot ${shape.width} m wide at pitch ${shape.pitch} m leaves no material ` +
          'between consecutive turns; the cut severs the body',
      );
    }
    return shape;
  }
  fail(`${what}: unknown solid type ${JSON.stringify(value.type)}`);
}

function helixMeanRadius(shape: { inner_radius: number; outer_radius: number }): number {
  return 0.5 * (shape.inner_radius + shape.outer_radius);
}

function helixPathLength(shape: { inner_radius: number; outer_radius: number; pitch: number }): number {
  return Math.hypot(2 * Math.PI * helixMeanRadius(shape), shape.pitch);
}

function helixLandWidth(
  shape: { inner_radius: number; outer_radius: number; pitch: number; width: number },
): number {
  const spacing = (shape.pitch * 2 * Math.PI * helixMeanRadius(shape)) / helixPathLength(shape);
  return spacing - shape.width;
}

function requirePoint3D(value: unknown, what: string): Point3D {
  if (!Array.isArray(value) || value.length !== 3) fail(`${what} must be [x, y, z]`);
  return value.map((component, i) => requireNumber(component, `${what}[${i}]`)) as Point3D;
}

function requirePositive(value: unknown, what: string): number {
  const parsed = requireNumber(value, what);
  if (!(parsed > 0)) fail(`${what} must be greater than 0`);
  return parsed;
}

function requireDirection(axis: Point3D, what: string): void {
  if (Math.hypot(axis[0], axis[1], axis[2]) === 0) {
    fail(`${what}: axis must not be the zero vector; it names a direction`);
  }
}

/**
 * The solid's bounding box lies strictly inside the domain box.
 *
 * Conservative for a helix — the swept profile is padded by its own width rather than
 * projected — because a box slightly too large refuses nothing that should be accepted, while
 * one slightly too small would. Same arithmetic as the server's `aabb`.
 */
function requireInsideBounds3D(shape: Shape3D, bounds: Bounds3D, what: string): void {
  let low: Point3D;
  let high: Point3D;
  if (shape.type === 'box3d') {
    low = shape.min;
    high = shape.max;
  } else {
    const axis = shape.axis ?? [0, 0, 1];
    const length = Math.hypot(axis[0], axis[1], axis[2]);
    const direction = axis.map((component) => component / length) as Point3D;
    const span =
      shape.type === 'cylinder3d' ? shape.height : shape.turns * shape.pitch + shape.width;
    const radius = shape.type === 'cylinder3d' ? shape.radius : shape.outer_radius;
    const end = shape.base.map((start, i) => start + direction[i]! * span) as Point3D;
    const swell = direction.map((component) =>
      radius * Math.sqrt(Math.max(0, 1 - component * component)),
    );
    low = shape.base.map((start, i) => Math.min(start, end[i]!) - swell[i]!) as Point3D;
    high = shape.base.map((start, i) => Math.max(start, end[i]!) + swell[i]!) as Point3D;
  }
  for (let axis = 0; axis < 3; axis += 1) {
    if (!(bounds[axis]! < low[axis]! && high[axis]! < bounds[axis + 3]!)) {
      fail(`${what}: a region's bounding box must lie strictly inside the domain bounds`);
    }
  }
}

function outlinesCross(a: [number, number][], b: [number, number][]): boolean {
  for (let i = 0; i < a.length; i += 1) {
    for (let j = 0; j < b.length; j += 1) {
      if (properlyIntersect(a[i]!, a[(i + 1) % a.length]!, b[j]!, b[(j + 1) % b.length]!)) {
        return true;
      }
    }
  }
  return false;
}

/**
 * Both forms of `POST /api/v1/jobs`: a design reference, or an inline solve.
 *
 * The design half was missing until a review of #21 asked for it. This validator had gone on
 * demanding a `solver` through the whole of 1.10, so an SDK caller who checked a design-form
 * request before sending it was told the protocol's own new shape was invalid. The shared
 * corpus could not catch that, having had no design-form case in it; it has one now, and both
 * implementations read the same file.
 */
export function validateJobRequest(value: unknown): JobRequest {
  if (!isRecord(value)) fail('job request must be an object');

  if (value.design !== undefined) {
    if (typeof value.design !== 'string' || value.design.length === 0) {
      fail('design must be an object reference');
    }
    // Refused rather than resolved by precedence, exactly as the server refuses it: a request
    // carrying both holds two intents, and honouring one produces a job whose inputs are not
    // what the caller thinks they are. `params` counts — it is an override the design form
    // has nowhere to put, and the server dropped it silently until the same review asked.
    const inline =
      value.solver !== undefined ||
      value.geometry !== undefined ||
      value.params !== undefined ||
      value.conditions !== undefined;
    if (inline) fail('send a design reference or an inline solve, not both');
    return { design: value.design };
  }

  if (typeof value.solver !== 'string' || value.solver.length === 0) {
    fail('job request needs a solver name');
  }
  const geometry = validateGeometry(value.geometry);
  if (value.params !== undefined && !isRecord(value.params)) fail('params must be an object');
  // `conditions` was dropped here for the same reason `boundaries` was, and the two failures
  // compose into one: a caller validating an inline load case got back a request with the
  // boundary names removed *and* the conditions that referred to them removed, so the
  // round trip silently became a different solve. Kept and checked as the open map of scalars
  // the protocol says it is — the keys belong to the capability, so nothing here judges them.
  const conditions =
    value.conditions === undefined
      ? undefined
      : Object.fromEntries(
          Object.entries(
            isRecord(value.conditions) ? value.conditions : fail('conditions must be an object'),
          ).map(([boundary, applied]) => [
            boundary,
            requireScalarMap(applied, `conditions.${boundary}`),
          ]),
        );
  return {
    solver: value.solver,
    geometry,
    params: (value.params as Record<string, unknown>) ?? {},
    ...(conditions === undefined ? {} : { conditions }),
  };
}

const JOB_STATES = new Set(['running', 'done', 'failed', 'cancelled']);

export function validateJobEvent(value: unknown): JobEvent {
  if (!isRecord(value)) fail('event must be an object');
  if (value.type === 'progress') {
    return {
      type: 'progress',
      iteration: requireInteger(value.iteration, 'iteration'),
      total: value.total === undefined || value.total === null
        ? null
        : requireInteger(value.total, 'total'),
      residual: value.residual === undefined || value.residual === null
        ? null
        : requireNumber(value.residual, 'residual'),
      message: value.message == null ? null : String(value.message),
    };
  }
  if (value.type === 'status') {
    if (typeof value.status !== 'string' || !JOB_STATES.has(value.status)) {
      fail(`unknown job status ${JSON.stringify(value.status)}`);
    }
    return {
      type: 'status',
      status: value.status as 'running' | 'done' | 'failed' | 'cancelled',
      error: value.error == null ? null : String(value.error),
    };
  }
  fail(`unknown event type ${JSON.stringify(value.type)}`);
}

function requireNumberArray(value: unknown, what: string): number[] {
  if (!Array.isArray(value)) fail(`${what} must be an array of numbers`);
  return value.map((entry, i) => requireNumber(entry, `${what}[${i}]`));
}


/**
 * Vector fields: a map of name to `[x, y]` pairs, one per sample. Mirrors the server's
 * check exactly — the shared corpus asserts both sides reject the same payloads, and this
 * function exists because updating the *types* alone left the SDK accepting three fixtures
 * the server refuses.
 */
function requireVectorFields(
  value: unknown,
  expected: number,
  label: string,
): Record<string, [number, number][]> {
  if (value === undefined) return {};
  if (!isRecord(value)) fail(`${label} must be an object`);
  const out: Record<string, [number, number][]> = {};
  for (const [name, vectors] of Object.entries(value)) {
    if (!Array.isArray(vectors)) fail(`${label} ${name} must be an array`);
    if (vectors.length !== expected) {
      fail(`${label} ${name} has ${vectors.length} entries, expected ${expected}`);
    }
    out[name] = vectors.map((vector, i) => {
      if (!Array.isArray(vector) || vector.length !== 2) {
        fail(`${label} ${name}[${i}] must be [x, y]`);
      }
      return [
        requireNumber(vector[0], `${label} ${name}[${i}] x`),
        requireNumber(vector[1], `${label} ${name}[${i}] y`),
      ] as [number, number];
    });
  }
  return out;
}

/**
 * Curves (protocol 1.5, #69). Mirrors `fenixspoon/series.py` rule for rule.
 *
 * The rules matter more here than for a field, because a curve is the one payload whose array
 * lengths do not follow from something else in it: a `grid2d` has a `shape` and a `mesh2d` has a
 * `points` list, while a trace lines up with a shared abscissa or with its own and nothing in
 * the JSON says which until this says it.
 */

/**
 * The series ceilings, mirrored from `fenixspoon/series.py`.
 *
 * Exported so the conformance suite can pin them against `series_limits` in
 * `protocol/fixtures/results.json`, which the Python suite asserts too. Mirroring a limit
 * without that check is how the two sides drift: lowering one server-side would leave this
 * validator accepting payloads the server refuses, which is the one failure mode the shared
 * corpus exists to prevent.
 */
export const SERIES_LIMITS = {
  /** Per trace and per axis. Above this a "curve" is a field wearing a different key. */
  max_points_per_trace: 4096,
  /** Traces in one curve set. */
  max_traces_per_series: 32,
  /** Curve sets on one result. */
  max_series_per_result: 32,
  /**
   * Across every trace of every series on one result. The others multiply out to far more than
   * any of them intends — thirty-two legal traces of four thousand legal points is a quarter of
   * a million numbers — so this is the one that actually keeps a series from becoming a field.
   */
  max_total_points: 8192,
} as const;

const MAX_SERIES_POINTS = SERIES_LIMITS.max_points_per_trace;
const MAX_SERIES_TRACES = SERIES_LIMITS.max_traces_per_series;
const MAX_SERIES_PER_RESULT = SERIES_LIMITS.max_series_per_result;
const MAX_SERIES_TOTAL_POINTS = SERIES_LIMITS.max_total_points;

function validateSeriesAxis(value: unknown, what: string): SeriesAxis {
  if (!isRecord(value)) fail(`${what} must be an object`);
  if (typeof value.name !== 'string' || value.name.length === 0) {
    fail(`${what} needs a non-empty name`);
  }
  // Units are required on a curve and absent from a field: a plot needs axis labels and the
  // client has no other way to learn what the axis is.
  if (typeof value.unit !== 'string') fail(`${what} needs a unit ("1" if dimensionless)`);
  const values = requireNumberArray(value.values, `${what} values`);
  if (values.length === 0) fail(`${what} has no values`);
  if (values.length > MAX_SERIES_POINTS) {
    fail(`${what} has ${values.length} points, over the ${MAX_SERIES_POINTS} a series may carry`);
  }
  return { name: value.name, unit: value.unit, values };
}

function validateSeriesTrace(value: unknown, what: string): SeriesTrace {
  if (!isRecord(value)) fail(`${what} must be an object`);
  if (typeof value.name !== 'string' || value.name.length === 0) {
    fail(`${what} needs a non-empty name`);
  }
  if (typeof value.unit !== 'string') fail(`${what} needs a unit ("1" if dimensionless)`);
  const values = requireNumberArray(value.values, `${what} values`);
  if (values.length > MAX_SERIES_POINTS) {
    fail(`${what} has ${values.length} points, over the ${MAX_SERIES_POINTS} a series may carry`);
  }
  const trace: SeriesTrace = { name: value.name, unit: value.unit, values };
  if (value.x !== undefined && value.x !== null) {
    const axis = validateSeriesAxis(value.x, `${what} abscissa`);
    if (axis.values.length !== values.length) {
      fail(`${what} has ${values.length} values for ${axis.values.length} abscissa samples`);
    }
    trace.x = axis;
  }
  return trace;
}

export function validateSeries1D(value: unknown, what = 'series'): Series1DData {
  if (!isRecord(value)) fail(`${what} must be an object`);
  if (typeof value.name !== 'string' || value.name.length === 0) {
    fail(`${what} needs a non-empty name`);
  }
  const shared =
    value.x === undefined || value.x === null
      ? undefined
      : validateSeriesAxis(value.x, `${what} abscissa`);
  if (!Array.isArray(value.traces) || value.traces.length === 0) {
    fail(`${what} carries no traces`);
  }
  if (value.traces.length > MAX_SERIES_TRACES) {
    fail(`${what} has ${value.traces.length} traces, over the ${MAX_SERIES_TRACES} allowed`);
  }
  const traces = value.traces.map((trace, i) =>
    validateSeriesTrace(trace, `${what} trace ${i}`),
  );
  const names = new Set(traces.map((trace) => trace.name));
  if (names.size !== traces.length) fail(`${what} names a trace twice`);
  for (const trace of traces) {
    if (trace.x !== undefined) continue;
    if (shared === undefined) {
      fail(
        `${what} trace ${trace.name} has no abscissa: the series declares no shared x ` +
          'and the trace declares none of its own',
      );
    }
    if (trace.values.length !== shared.values.length) {
      fail(
        `${what} trace ${trace.name} has ${trace.values.length} values for ` +
          `${shared.values.length} shared abscissa samples`,
      );
    }
  }
  const out: Series1DData = { name: value.name, traces };
  if (typeof value.description === 'string') out.description = value.description;
  if (shared !== undefined) out.x = shared;
  return out;
}

/** The `series` list on a field result: unique names, and a total-size ceiling. */
function validateSeriesList(value: unknown): Series1DData[] {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value)) fail('series must be an array');
  if (value.length > MAX_SERIES_PER_RESULT) {
    fail(`a result carries ${value.length} series, over the ${MAX_SERIES_PER_RESULT} allowed`);
  }
  const parsed = value.map((entry, i) => validateSeries1D(entry, `series ${i}`));
  const names = new Set(parsed.map((entry) => entry.name));
  if (names.size !== parsed.length) fail('a result names a series twice');
  const points = parsed.reduce(
    (total, entry) => total + entry.traces.reduce((n, trace) => n + trace.values.length, 0),
    0,
  );
  if (points > MAX_SERIES_TOTAL_POINTS) {
    fail(
      `the series on this result total ${points} points, over the ` +
        `${MAX_SERIES_TOTAL_POINTS} allowed; a curve that large is a field`,
    );
  }
  return parsed;
}

export function validateJobResult(value: unknown): JobResult {
  if (!isRecord(value)) fail('result must be an object');
  if (typeof value.job_id !== 'string') fail('result needs a job_id');
  if (!isRecord(value.data)) fail('result needs a data object');
  const artifacts = validateArtifacts(value.artifacts);
  const stats = validateStats(value.stats);
  const series = validateSeriesList(value.series);

  if (value.kind === 'series1d') {
    // One home per result. Curves in both places could disagree, and a consumer would need a
    // rule for which wins — a rule the protocol declines to have.
    if (series.length) {
      fail('a series1d result carries its curves in data; series is for a field result');
    }
    return {
      job_id: value.job_id,
      kind: 'series1d',
      data: validateSeries1D(value.data, 'series1d data'),
      stats,
      artifacts,
      ...indexArtifacts(artifacts),
    };
  }

  if (value.kind === 'grid2d') {
    const data = value.data;
    const bounds = requireBounds(data.bounds);
    if (!Array.isArray(data.shape) || data.shape.length !== 2) fail('shape must be [ny, nx]');
    const ny = requireInteger(data.shape[0], 'shape[0] (ny)', { min: 1 });
    const nx = requireInteger(data.shape[1], 'shape[1] (nx)', { min: 1 });
    const expected = ny * nx;
    if (!isRecord(data.fields)) fail('grid2d needs a fields object');
    const fields: Record<string, number[]> = {};
    for (const [name, values] of Object.entries(data.fields)) {
      const parsed = requireNumberArray(values, `field ${name}`);
      if (parsed.length !== expected) {
        fail(`field ${name} has ${parsed.length} entries, expected ny*nx=${expected}`);
      }
      fields[name] = parsed;
    }
    const vectorFields = requireVectorFields(data.vector_fields, expected, 'vector field');
    const mask = requireNumberArray(data.mask, 'mask');
    if (mask.length !== expected) {
      fail(`mask has ${mask.length} entries, expected ny*nx=${expected}`);
    }
    return {
      job_id: value.job_id,
      kind: 'grid2d',
      data: { bounds, shape: [ny, nx], fields, vector_fields: vectorFields, mask },
      stats,
      series,
      artifacts,
      ...indexArtifacts(artifacts),
    };
  }

  if (value.kind === 'mesh2d') {
    const data = value.data;
    const bounds = requireBounds(data.bounds);
    if (!Array.isArray(data.points)) fail('mesh2d needs points');
    const points = data.points.map((point, i) => {
      if (!Array.isArray(point) || point.length !== 2) fail(`point ${i} must be [x, y]`);
      return [
        requireNumber(point[0], `point ${i} x`),
        requireNumber(point[1], `point ${i} y`),
      ] as [number, number];
    });
    if (!Array.isArray(data.triangles)) fail('mesh2d needs triangles');
    const triangles = data.triangles.map((triangle, i) => {
      if (!Array.isArray(triangle) || triangle.length !== 3) {
        fail(`triangle ${i} must be [i, j, k]`);
      }
      return triangle.map((index, k) => {
        const parsed = requireNumber(index, `triangle ${i}[${k}]`);
        if (!Number.isInteger(parsed) || parsed < 0 || parsed >= points.length) {
          fail(`triangle ${i} references node ${parsed} outside 0..${points.length - 1}`);
        }
        return parsed;
      }) as [number, number, number];
    });
    if (!isRecord(data.point_fields)) fail('mesh2d needs a point_fields object');
    const pointFields: Record<string, number[]> = {};
    for (const [name, values] of Object.entries(data.point_fields)) {
      const parsed = requireNumberArray(values, `point field ${name}`);
      if (parsed.length !== points.length) {
        fail(`point field ${name} has ${parsed.length} entries, expected ${points.length}`);
      }
      pointFields[name] = parsed;
    }
    const pointVectorFields = requireVectorFields(
      data.point_vector_fields,
      points.length,
      'point vector field',
    );
    return {
      job_id: value.job_id,
      kind: 'mesh2d',
      data: {
        bounds,
        points,
        triangles,
        point_fields: pointFields,
        point_vector_fields: pointVectorFields,
      },
      stats,
      series,
      artifacts,
      ...indexArtifacts(artifacts),
    };
  }

  if (value.kind === 'mesh3d') {
    const data = value.data;
    const bounds = requireBounds3D(data.bounds);
    if (!Array.isArray(data.points)) fail('mesh3d needs points');
    const points = data.points.map((point, i) => {
      if (!Array.isArray(point) || point.length !== 3) fail(`point ${i} must be [x, y, z]`);
      return point.map((component, k) =>
        requireNumber(component, `point ${i}[${k}]`),
      ) as Point3D;
    });
    if (!Array.isArray(data.tets)) fail('mesh3d needs tets');
    const tets = data.tets.map((tet, i) => {
      if (!Array.isArray(tet) || tet.length !== 4) fail(`tetrahedron ${i} must be [i, j, k, l]`);
      return tet.map((index, k) => {
        const parsed = requireNumber(index, `tetrahedron ${i}[${k}]`);
        if (!Number.isInteger(parsed) || parsed < 0 || parsed >= points.length) {
          fail(`tetrahedron ${i} references node ${parsed} outside 0..${points.length - 1}`);
        }
        return parsed;
      }) as [number, number, number, number];
    });
    if (!isRecord(data.point_fields)) fail('mesh3d needs a point_fields object');
    const pointFields: Record<string, number[]> = {};
    for (const [name, values] of Object.entries(data.point_fields)) {
      const parsed = requireNumberArray(values, `point field ${name}`);
      if (parsed.length !== points.length) {
        fail(`point field ${name} has ${parsed.length} entries, expected ${points.length}`);
      }
      pointFields[name] = parsed;
    }
    const pointVectorFields = requireVectorFields3D(
      data.point_vector_fields,
      points.length,
      'point vector field',
    );
    return {
      job_id: value.job_id,
      kind: 'mesh3d',
      data: {
        bounds,
        points,
        tets,
        point_fields: pointFields,
        point_vector_fields: pointVectorFields,
      },
      stats,
      series,
      artifacts,
      ...indexArtifacts(artifacts),
    };
  }

  fail(`unknown result kind ${JSON.stringify(value.kind)}`);
}

function validateStats(value: unknown): Record<string, number> {
  // Absent on servers older than the field; an empty map keeps consumers from null-checking.
  if (value === undefined || value === null) return {};
  if (!isRecord(value)) fail('stats must be an object');
  const stats: Record<string, number> = {};
  for (const [key, entry] of Object.entries(value)) {
    stats[key] = requireNumber(entry, `stats.${key}`);
  }
  return stats;
}

function validateArtifacts(value: unknown): ArtifactRef[] {
  if (value === undefined) return [];
  if (!Array.isArray(value)) fail('artifacts must be an array');
  return value.map((artifact, i) => {
    if (!isRecord(artifact)) fail(`artifact ${i} must be an object`);
    for (const key of ['name', 'content_type', 'url'] as const) {
      if (typeof artifact[key] !== 'string') fail(`artifact ${i} needs a string ${key}`);
    }
    // A file holds an instant or a mode, never both — the two indices below would otherwise
    // order it two ways, and a consumer reading either would be told what the other denies.
    // Refused rather than resolved, exactly as the server refuses it (ADR 0004).
    if (artifact.t !== undefined && artifact.mode !== undefined) {
      fail(`artifact ${i} carries both an instant and a mode; a file holds one or the other`);
    }
    return {
      name: artifact.name as string,
      content_type: artifact.content_type as string,
      size: requireInteger(artifact.size, `artifact ${i} size`, { min: 0 }),
      url: artifact.url as string,
      // Kept rather than dropped: these are what the two indices below are derived from, so
      // a validator that discarded them would hand back a result whose history — or whose
      // modal basis — had quietly become unreachable.
      ...(artifact.t === undefined
        ? {}
        : { t: requireNumber(artifact.t, `artifact ${i} t`) }),
      ...(artifact.mode === undefined
        ? {}
        : { mode: requireInteger(artifact.mode, `artifact ${i} mode`, { min: 1 }) }),
    };
  });
}

/**
 * The two ordered indices a result carries, derived here rather than read off the payload.
 *
 * The server derives them from the artifacts for a reason — an index naming a file the result
 * does not serve is then unrepresentable rather than merely wrong — and re-deriving them from
 * the artifacts *this validator kept* extends that guarantee across the round trip. Reading
 * the server's copy instead would let a validated result claim an instant it cannot fetch.
 */
function indexArtifacts(artifacts: ArtifactRef[]): {
  frames?: FrameRef[];
  modes?: ModeRef[];
} {
  const frames = artifacts
    .filter((item): item is ArtifactRef & { t: number } => item.t !== undefined)
    .sort((a, b) => a.t - b.t)
    .map((item) => ({ t: item.t, artifact: item.name }));
  const modes = artifacts
    .filter((item): item is ArtifactRef & { mode: number } => item.mode !== undefined)
    .sort((a, b) => a.mode - b.mode)
    .map((item) => ({ mode: item.mode, artifact: item.name }));
  return { ...(frames.length ? { frames } : {}), ...(modes.length ? { modes } : {}) };
}
