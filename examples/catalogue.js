// The two standalone demos also work on a checkout without a client build.
async function checkWidgets() {
  const built = await Promise.all(['client', 'geometry-2d', 'viewer', 'plot'].map(async name => {
    try {
      return (await fetch('/packages/' + name + '/index.js', { method: 'HEAD' })).ok;
    } catch {
      return false;
    }
  }));
  document.querySelector('#build').hidden = built.every(Boolean);
  if (!built.slice(0, 3).every(Boolean)) {
    const start = document.querySelector('#start');
    start.href = 'airfoil-2d/index-vanilla.html';
    start.textContent = 'Open the standalone airfoil →';
  }
}

const root = '/api/v1/capabilities';
const select = document.querySelector('#solver');
const status = document.querySelector('#status');
const description = document.querySelector('#description');

async function get(url) {
  const response = await fetch(url);
  if ([401, 403].includes(response.status)) throw new Error('This catalogue requires API access.');
  if (!response.ok) throw new Error('Server response ' + response.status);
  return response.json();
}

// Solver adapters supply arbitrary text. Treat it as data throughout.
function add(parent, tag, text) {
  const element = document.createElement(tag);
  if (text != null) element.textContent = text;
  parent.append(element);
  return element;
}

function section(title, rows, render) {
  if (!rows?.length) return;
  const details = add(description, 'details');
  add(details, 'summary', title + ' (' + rows.length + ')');
  const list = add(details, 'dl');
  for (const row of rows) render(list, row);
}

let selection = 0;
async function describe(solver) {
  const current = ++selection;
  const url = root + '/' + encodeURIComponent(solver.name);
  description.replaceChildren();
  status.textContent = 'Loading ' + solver.title + '…';
  document.querySelector('#identity').textContent =
    [solver.name, solver.geometry_types.join(' · ')].join('\n');
  try {
    const info = await get(url);
    if (current !== selection) return;
    status.textContent = solver.title;
    add(description, 'p', info.description);
    section('Parameters', info.params?.params, (list, p) => {
      const suffix = p.required ? ' · required' :
        p.default == null ? '' : ' · default ' + JSON.stringify(p.default);
      add(list, 'dt', p.name + ' · ' + p.type + suffix);
      add(list, 'dd', p.description || p.choices?.join(', ') || '');
    });
    section('Metrics', info.metrics, (list, m) => {
      add(list, 'dt', m.name + (m.unit ? ' [' + m.unit + ']' : ''));
      add(list, 'dd', m.description);
    });
    section('Model assumptions', info.assumptions, (list, a) => {
      add(list, 'dt', a.name);
      add(list, 'dd', a.statement);
    });
    section('Example parameters', info.examples, (list, example) => {
      add(list, 'dt', example.title);
      const note = add(list, 'dd', example.description);
      add(note, 'pre', JSON.stringify(example.params, null, 2));
    });
    add(description, 'a', 'Parameter schema').href = url + '/schema';
  } catch (error) {
    if (current === selection) status.textContent = 'Unable to load this solver. ' + error.message;
  }
}

async function init() {
  try {
    const solvers = await get(root);
    for (const solver of solvers) select.add(new Option(solver.title, solver.name));
    if (!solvers.length) {
      status.textContent = 'No solvers are installed on this server.';
      return;
    }
    const show = () => describe(solvers[select.selectedIndex]);
    select.value = (solvers.find(s => s.name === 'mock.laplace2d') || solvers[0]).name;
    select.addEventListener('change', show);
    select.disabled = false;
    show();
  } catch (error) {
    status.textContent = 'Unable to read the catalogue. ' + error.message;
  }
}

checkWidgets();
init();
