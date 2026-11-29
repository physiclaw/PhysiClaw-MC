const board = document.querySelector('.board');
const readout = document.querySelector('.net-readout');
const endpoints = readout.querySelector('.net-endpoints');
const connections = new Map(), incident = new Map(), contactsOf = new Map();
for (const trace of board.querySelectorAll('.trace')) {
  const connection = trace.dataset.connection;
  if (!connections.has(connection)) connections.set(connection, []);
  connections.get(connection).push(trace);
  const contacts = trace.dataset.ends.split(' ').filter(Boolean).map(id => document.getElementById(id));
  contactsOf.set(trace, contacts);
  for (const contact of contacts) {
    if (!incident.has(contact)) incident.set(contact, []);
    incident.get(contact).push(trace);
  }
}
const layerName = trace => trace.classList.contains('top') ? 'Top copper' : 'Bottom copper';
const captionOf = id => document.getElementById('caption-' + id);
const modifiedClick = event => event.ctrlKey || event.metaKey || event.shiftKey || event.altKey;
const segments = [...board.querySelectorAll('.trace line')].map(line => {
  const x = line.x1.baseVal.value, y = line.y1.baseVal.value;
  const dx = line.x2.baseVal.value - x, dy = line.y2.baseVal.value - y;
  return {x, y, dx, dy, lengthSquared: dx * dx + dy * dy,
          radius: Number(line.getAttribute('stroke-width')) / 2, trace: line.parentElement};
});
let selectedPart;
let selectedWire;

function endpointName(el) {
  if (el.matches('.land')) {
    const ref = el.closest('.footprint').dataset.ref;
    if (ref.startsWith('TP') && !captionOf(ref)) return ref + ' test point';
    return el.dataset.pin ? ref + ' pin ' + el.dataset.pin : ref;
  }
  return el.matches('.via') ? 'Via' : el.dataset.name;
}

function connectionContacts(routes, selected) {
  const visits = new Map(selected ? [[selected, 0]] : []);
  for (const trace of routes) {
    for (const contact of contactsOf.get(trace)) visits.set(contact, (visits.get(contact) || 0) + 1);
  }
  // Vias and junctions between two drawn legs belong to the path; only its terminals go in the readout.
  const ends = [...visits.keys()].filter(el => el.matches('.land') || el === selected || visits.get(el) === 1);
  return {all: visits.keys(), ends};
}

for (const routes of connections.values()) {
  const first = routes[0];
  const names = [...new Set(connectionContacts(routes).ends.map(endpointName))];
  first.setAttribute('aria-label', [first.dataset.net, ...names].join(', '));
}

function clearSelection() {
  for (const el of board.querySelectorAll('.selected, .on-net, .connected, .net-label, .endpoint')) {
    el.classList.remove('selected', 'on-net', 'connected', 'net-label', 'endpoint');
  }
  selectedPart?.removeAttribute('aria-current');
  selectedPart = null;
  selectedWire = null;
  board.classList.remove('net-active');
  readout.hidden = true;
}

function showReadout(name, detail, ...contents) {
  readout.querySelector('.net-name').textContent = name;
  readout.querySelector('.route-layer').textContent = detail;
  endpoints.replaceChildren(...contents);
  endpoints.scrollTop = 0;
  readout.hidden = false;
}

function selectPart(part) {
  clearSelection();
  if (!part) return;
  selectedPart = part;
  part.parentElement.classList.add('selected');
  captionOf(part.id).classList.add('selected');
  part.setAttribute('aria-current', 'location');
  const row = document.getElementById('bom-' + part.id).closest('tr');
  const source = row.querySelector('.part-source').cloneNode(true);
  source.textContent = 'JLCPCB ' + source.textContent;
  showReadout(part.id, row.querySelector('.part-name').textContent,
              row.querySelector('.part-spec').textContent, ' · ', source);
}

function showEndpointLabels(refs) {
  const visible = [];
  for (const ref of refs) {
    const caption = captionOf(ref);
    if (!caption) continue;
    const box = caption.querySelector('.ref-label').getBBox();
    if (visible.some(b => box.x < b.x + b.width && box.x + box.width > b.x &&
                          box.y < b.y + b.height && box.y + box.height > b.y)) continue;
    caption.classList.add('net-label');
    visible.push(box);
  }
}

function selectWire(wire) {
  clearSelection();
  selectedWire = wire;
  const isTrace = wire.matches('.trace');
  const seeds = isTrace ? [wire] : incident.get(wire) || [];
  // Start at the clicked leg so its nearby pin appears first in the readout.
  const routes = new Set(seeds);
  for (const seed of seeds) {
    for (const trace of connections.get(seed.dataset.connection)) routes.add(trace);
  }
  for (const trace of routes) trace.classList.add('on-net');
  const contacts = connectionContacts(routes, isTrace ? null : wire);
  for (const el of contacts.all) el.classList.add('on-net');

  const pinsByPart = new Map(), otherEnds = [];
  for (const end of contacts.ends) {
    const footprint = end.closest('.footprint');
    if (footprint) footprint.classList.add('connected');
    const part = footprint?.querySelector('.part-hit');
    if (!part) {
      otherEnds.push(document.createTextNode(endpointName(end)));
      continue;
    }
    if (!pinsByPart.has(part.id)) pinsByPart.set(part.id, new Set());
    if (end.dataset.pin) pinsByPart.get(part.id).add(end.dataset.pin);
  }
  const items = [];
  for (const [ref, pins] of pinsByPart) {
    const link = document.createElement('a');
    link.href = '#' + ref;
    const ordered = [...pins].sort((a, b) => a.localeCompare(b, 'en', {numeric: true}));
    link.textContent = ref + (pins.size ? (pins.size === 1 ? ' pin ' : ' pins ') + ordered.join(', ') : '');
    items.push(link);
  }
  items.push(...otherEnds);
  showEndpointLabels(pinsByPart.keys());
  const list = document.createDocumentFragment();
  items.forEach((item, i) => {
    if (i) list.append(items.length === 2 ? ' ↔ ' : ' · ');
    list.append(item);
  });
  const layers = new Set([...routes].map(layerName));
  showReadout(wire.dataset.net, layers.size > 1 ? 'Top and bottom copper' : [...layers].join(''), list);
  board.classList.add('net-active');
}

function followFragment() {
  const target = document.getElementById(location.hash.slice(1));
  selectPart(target?.matches('.part-hit') ? target : null);
}

function selectInPlace(part, wire) {
  if (wire) selectWire(wire);
  else selectPart(part);
  // Keep the drawing still when selecting on the board. BOM links jump to the part.
  const url = new URL(location.href);
  url.hash = part?.id || '';
  if (url.href !== location.href) history.replaceState(history.state, '', url);
}

function nearestTrace(event, allowed) {
  const matrix = board.getScreenCTM();
  const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse());
  let distance = (event.pointerType === 'touch' ? 10 : 5) / Math.hypot(matrix.a, matrix.b);
  let trace = null;
  // Measure from the copper edge so both narrow signal traces and power traces are easy to hit.
  for (const segment of segments) {
    if (allowed && !allowed.has(segment.trace)) continue;
    const x = point.x - segment.x, y = point.y - segment.y;
    const projection = segment.lengthSquared ? (x * segment.dx + y * segment.dy) / segment.lengthSquared : 0;
    const t = Math.max(0, Math.min(1, projection));
    const edge = Math.hypot(x - t * segment.dx, y - t * segment.dy) - segment.radius;
    if (edge < distance) {
      distance = edge;
      trace = segment.trace;
    }
  }
  return trace;
}

// Pointer selection is painted on the copper. Keep keyboard focus on the tab path.
board.addEventListener('mousedown', event => {
  if (event.button === 0 && !modifiedClick(event)) event.preventDefault();
});
board.addEventListener('click', event => {
  if (modifiedClick(event)) return;
  if (event.target.matches('.board-name')) {
    selectInPlace(document.getElementById(event.target.parentElement.dataset.ref));
    return;
  }
  const part = event.target.closest('.part-hit');
  // Transparent footprint targets can sit above visible copper inside a package.
  const painted = part && event.detail
    ? document.elementsFromPoint(event.clientX, event.clientY).find(el => el.matches('.land, .via, .trace line'))
    : event.target;
  let wire = painted?.closest('.trace, .via');
  const connector = part && event.detail && part.id.startsWith('J');
  if (!wire && painted?.matches('.land') && painted.dataset.net && (!part || connector)) {
    wire = painted;
  } else if (!wire && connector && !painted) {
    const pads = [...part.parentElement.querySelectorAll('.land')];
    wire = nearestTrace(event, new Set(pads.flatMap(pad => incident.get(pad) || [])));
  } else if (!wire && event.target.matches('.substrate')) {
    wire = nearestTrace(event);
  }
  event.preventDefault();
  selectInPlace(wire ? null : part, wire);
});
endpoints.addEventListener('click', event => {
  const link = event.target.closest('a');
  if (!selectedWire || !link || modifiedClick(event)) return;
  event.preventDefault();
  const part = document.getElementById(link.hash.slice(1));
  const links = [...endpoints.querySelectorAll('a')];
  for (const item of links) item.removeAttribute('aria-current');
  for (const el of board.querySelectorAll('.endpoint, .net-label')) el.classList.remove('endpoint', 'net-label');
  link.setAttribute('aria-current', 'location');
  part.parentElement.classList.add('endpoint');
  captionOf(part.id).classList.add('endpoint');
  showEndpointLabels([part.id, ...links.filter(item => item !== link).map(item => item.hash.slice(1))]);
  part.scrollIntoView({block:'nearest', inline:'nearest'});
});
board.addEventListener('keydown', event => {
  if (event.target.matches('.trace') && (event.key === 'Enter' || event.key === ' ')) {
    event.preventDefault();
    selectInPlace(null, event.target);
  }
});
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && (selectedPart || selectedWire)) selectInPlace(null);
});
readout.querySelector('.clear-net').addEventListener('click', event => {
  if (!event.detail) (selectedPart || board.querySelector('.trace.on-net[tabindex]') || board.parentElement).focus({preventScroll: true});
  selectInPlace(null);
});
window.addEventListener('hashchange', followFragment);
followFragment();
