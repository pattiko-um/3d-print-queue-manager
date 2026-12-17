// ============================================================
// Statuses
// ============================================================
const TICKET_STATUS_LABELS = {
  received: 'Received',
  awaiting_input: 'Awaiting Filament',
  in_process: 'In Progress',
  complete: 'Complete',
  closed: 'Closed',
};
const TICKET_BOARD_STATUSES = ['received', 'awaiting_input', 'in_process', 'complete'];

const PRINT_STATUS_LABELS = {
  to_do: 'To Do',
  queued: 'Queued',
  printing: 'Printing',
  complete: 'Complete',
};
const PRINT_BOARD_STATUSES = ['to_do', 'printing', 'complete'];

// The shop prints 8 hours a day, Monday to Friday, on two printers. A ticket
// stays on one printer until it's done (it's usually one reel of filament).
const PRINT_HOURS_PER_DAY = 8;
const PRINTERS = 2;

// The board column a print sits in: queued prints are shown with the to-do ones.
const boardStatus = status => (PRINT_BOARD_STATUSES.includes(status) ? status : 'to_do');

// ============================================================
// State
// ============================================================
let tickets = [];
let activeTicket = null;          // the ticket open in the detail view
let showingClosedTickets = location.pathname === '/complete';
let dragged = null;               // { id, from } while a card is being dragged
const expandedTicketCards = new Set();
const expandedPrints = new Set();

// ============================================================
// API
// ============================================================
async function api(path, opts = {}) {
  const res = await fetch('/api' + path, {
    headers: { 'Content-Type': 'application/json' },
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

// Any action that fails shows its error, so the handlers don't each need a try/catch.
window.addEventListener('unhandledrejection', e => toast(e.reason?.message || 'Something went wrong', 'error'));

let toastTimer = null;
function toast(msg, type = 'success') {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.className = `show ${type}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = ''; }, 3000);
}

// Reload the board, and the open ticket. Pass a ticket an API call just returned to skip refetching it.
async function refresh(ticket = null) {
  if (activeTicket) {
    renderDetail(ticket?.id === activeTicket.id ? ticket : await api(`/tickets/${activeTicket.id}`));
  }
  await loadTickets();
}

async function loadTickets() {
  tickets = await api('/tickets');
  renderTicketList();
  renderHeaderStats();
}

// ============================================================
// Queue estimates, in print days (PRINT_HOURS_PER_DAY of one printer, on weekdays)
// ============================================================
// A ticket is printing once it's In Progress or one of its prints is on a printer.
const isPrinting = t => t.status === 'in_process' || (t.prints || []).some(p => p.status === 'printing');

// Print order: tickets already printing, then the rest by ticket number.
const queueOrder = (a, b) => (isPrinting(b) - isPrinting(a)) || (ticketNumber(a) - ticketNumber(b));

// Open tickets with copies still to print, in the order they'll be printed.
const queuedTickets = () => tickets
  .filter(t => t.status !== 'closed' && t.remaining_prints > 0)
  .sort(queueOrder);

const sumOf = (items, key) => items.reduce((total, item) => total + (item[key] || 0), 0);
const printDays = minutes => minutes / 60 / PRINT_HOURS_PER_DAY;

// When each queued ticket starts and finishes, in print minutes from now. In
// print order, each ticket takes whichever printer frees up first and keeps
// it until all its copies are done.
function scheduleQueue(queue) {
  const freeAt = Array(PRINTERS).fill(0);
  const times = new Map();
  for (const t of queue) {
    const printer = freeAt.indexOf(Math.min(...freeAt));
    const start = freeAt[printer];
    freeAt[printer] += t.remaining_time_minutes || 0;
    times.set(t.id, { start, end: freeAt[printer] });
  }
  return { times, clearAt: Math.max(...freeAt) };
}

function printDaysLabel(minutes) {
  if (!minutes) return '—';
  const days = Math.ceil(printDays(minutes));
  return `~${days} print day${days === 1 ? '' : 's'}`;
}

// The weekday `minutes` of printing would finish on, starting today.
// Holidays and the time already past today aren't counted.
function finishDate(minutes) {
  if (!minutes) return 'Now';
  const date = new Date();
  const isWeekend = d => d.getDay() === 0 || d.getDay() === 6;
  while (isWeekend(date)) date.setDate(date.getDate() + 1);
  for (let left = Math.ceil(printDays(minutes)) - 1; left > 0;) {
    date.setDate(date.getDate() + 1);
    if (!isWeekend(date)) left--;
  }
  return date.toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric' });
}

// The whole queue on the board; in a ticket, what's ahead of it and when it should be done.
function renderHeaderStats() {
  const queue = queuedTickets();
  const { times, clearAt } = scheduleQueue(queue);
  const stat = (value, label, title = '') => `
    <div class="hstat" title="${esc(title)}">
      <span class="hstat-val">${esc(value)}</span>
      <span class="hstat-label">${label}</span>
    </div>`;

  let heading, stats;
  if (activeTicket) {
    const slot = times.get(activeTicket.id);  // missing when nothing is left to print
    const done = stat(slot ? finishDate(slot.end) : 'Done', 'This ticket done', slot ? printDaysLabel(slot.end) : '');
    if (isPrinting(activeTicket)) {
      heading = `#${ticketNumber(activeTicket)} is printing`;
      stats = [
        stat(activeTicket.remaining_prints, 'Prints left'),
        stat(formatTime(activeTicket.remaining_time_minutes), 'Print time left'),
        done,
      ];
    } else {
      const ahead = queue.filter(t => t.id !== activeTicket.id && queueOrder(t, activeTicket) < 0);
      const wait = slot ? slot.start : 0;
      heading = `Ahead of #${ticketNumber(activeTicket)}`;
      stats = [
        stat(ahead.length, 'Tickets'),
        stat(sumOf(ahead, 'remaining_prints'), 'Prints'),
        stat(wait ? formatTime(wait) : 'None', 'Wait for a printer', printDaysLabel(wait)),
        done,
      ];
    }
  } else {
    const minutes = sumOf(queue, 'remaining_time_minutes');
    heading = 'Queue';
    stats = [
      stat(queue.length, 'Tickets'),
      stat(sumOf(queue, 'remaining_prints'), 'Prints'),
      stat(formatTime(minutes), 'Print time', `${PRINTERS} printers, one ticket on each at a time`),
      stat(finishDate(clearAt), 'Queue clear', printDaysLabel(clearAt)),
    ];
  }
  document.getElementById('headerStats').innerHTML = `<span class="hstat-heading">${esc(heading)}</span>${stats.join('')}`;
}

// How much printing a ticket has left: a bar where full is a week of print days.
function ticketWeight(t) {
  const minutes = t.remaining_time_minutes || 0;
  if (!t.remaining_prints) return '<div class="board-card-meta">Nothing left to print</div>';
  const days = printDays(minutes);
  const level = days <= 1 ? 'light' : days <= 3 ? 'medium' : 'heavy';
  const width = Math.max(3, Math.min(100, days / 5 * 100));
  return `
    <div class="ticket-weight weight-${level}" title="Print time left; a full bar is a week of printing">
      <div class="weight-bar"><div class="weight-fill" style="width:${width}%"></div></div>
      <div class="board-card-meta">
        <span>⏱ ${formatTime(minutes)}</span>
        <span>${t.remaining_prints} pc${t.remaining_prints === 1 ? '' : 's'}</span>
        <span>${printDaysLabel(minutes)}</span>
      </div>
    </div>`;
}

// ============================================================
// Shared pieces
// ============================================================
function esc(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function formatTime(mins) {
  if (!mins) return '—';
  const h = Math.floor(mins / 60);
  const m = Math.round(mins % 60);
  return h > 0 ? `${h}h ${m}m` : `${m}m`;
}

function fmtDate(iso) {
  if (!iso) return '';
  return new Date(iso).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
}

const fmtCount = n => (n != null ? n.toLocaleString() : '—');
const fmtGrams = g => (g != null ? `${g.toFixed(0)}g` : '—');

const ticketNumber = t => t.external_ticket_id || t.id;
const ticketUrl = t => t.ticket_url || `https://teamdynamix.umich.edu/TDNext/Apps/46/Tickets/TicketDet.aspx?TicketID=${ticketNumber(t)}`;

// When the ticket was opened in TDX, or else when it was imported.
const ticketDate = t => t.requested_at || t.created_at;

// "Full Name (uniqname)", or whichever of the two the ticket has.
function requesterLabel(t) {
  const name = t.requester || '';
  const uniqname = t.username || '';
  if (name && uniqname && name !== uniqname) return `${esc(name)} (${esc(uniqname)})`;
  return esc(name || uniqname) || 'No requester';
}

const toggle = (set, id) => (set.has(id) ? set.delete(id) : set.add(id));
const emptyState = text => `<div class="empty-state">${text}</div>`;

function statusOptions(statuses, labels, current) {
  return statuses.map(s => `<option value="${s}" ${s === current ? 'selected' : ''}>${labels[s]}</option>`).join('');
}

const printStatusPill = status =>
  `<span class="status-pill status-${boardStatus(status)}">${esc(PRINT_STATUS_LABELS[status] || status)}</span>`;

const issuesHtml = issues =>
  (issues && issues.length ? `<div class="board-card-issue">⚠ ${esc(issues.join(', '))}</div>` : '');

const field = (label, value) => `
  <div class="board-card-field">
    <span class="field-label">${label}</span>
    <span class="field-value">${esc(value)}</span>
  </div>`;

// ============================================================
// Notes: click to edit, saved on blur or Cmd/Ctrl+Enter
// ============================================================
function notesHtml(notes, onclick, size = '') {
  return `
    <div class="notes ${size} ${notes ? '' : 'notes-empty'}" onclick="${onclick}" title="Click to ${notes ? 'edit' : 'add'} notes">${
      notes ? esc(notes) : 'Add notes…'}</div>`;
}

function editNotes(event, save) {
  const el = event.currentTarget;
  if (el.querySelector('textarea')) return;  // already editing

  const textarea = document.createElement('textarea');
  textarea.className = 'notes-textarea';
  textarea.value = el.classList.contains('notes-empty') ? '' : el.textContent.trim();
  el.replaceChildren(textarea);
  textarea.focus();

  textarea.addEventListener('blur', () => save(textarea.value.trim()), { once: true });
  textarea.addEventListener('keydown', e => {
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) textarea.blur();
  });
}

function editTicketNotes(event, id) {
  editNotes(event, async notes => refresh(await api(`/tickets/${id}`, { method: 'PATCH', body: { notes } })));
}

function editPrintNotes(event, id) {
  editNotes(event, async notes => refresh(await api(`/prints/${id}`, { method: 'PATCH', body: { notes } })));
}

// ============================================================
// Kanban columns and dragging cards between them
// ============================================================
// `onDrop` names the function called as onDrop(id, status) when a card lands here.
function renderColumn({ status, label, cards, onDrop, emptyText }) {
  return `
    <div class="board-column">
      <div class="board-column-header">
        <div class="board-column-title">${esc(label)}</div>
        <div class="board-column-count">${cards.length}</div>
      </div>
      <div class="board-column-body"
           ondragover="event.preventDefault()"
           ondragenter="this.classList.add('dragover')"
           ondragleave="this.classList.remove('dragover')"
           ondrop="dropCard(event, ${onDrop}, '${status}')">
        ${cards.length ? cards.join('') : emptyState(emptyText)}
      </div>
    </div>`;
}

const draggableAttrs = (id, status) =>
  `draggable="true" ondragstart="startDrag(event, ${id}, '${status}')" ondragend="this.classList.remove('dragging')"`;

function startDrag(event, id, status) {
  dragged = { id, from: status };
  event.dataTransfer.effectAllowed = 'move';
  event.currentTarget.classList.add('dragging');
}

async function dropCard(event, onDrop, status) {
  event.preventDefault();
  event.currentTarget.classList.remove('dragover');
  const card = dragged;
  dragged = null;
  if (card && card.from !== status) await onDrop(card.id, status);
}

// ============================================================
// Ticket board
// ============================================================
function renderTicketList() {
  const el = document.getElementById('ticketList');
  if (!tickets.length) el.innerHTML = emptyState('No tickets yet');
  else el.innerHTML = showingClosedTickets ? renderClosedTickets() : renderTicketBoard();
}

function renderTicketBoard() {
  const lowestNumberFirst = (a, b) => ticketNumber(a) - ticketNumber(b);
  const columns = TICKET_BOARD_STATUSES.map(status => renderColumn({
    status,
    label: TICKET_STATUS_LABELS[status],
    cards: tickets.filter(t => (t.status || 'received') === status).sort(lowestNumberFirst).map(renderTicketCard),
    onDrop: 'updateTicketStatus',
    emptyText: 'No tickets',
  }));
  return `<div class="board ticket-board">${columns.join('')}</div>`;
}

function renderClosedTickets() {
  const closedDate = t => new Date(t.closed_at || t.updated_at || t.created_at);
  const closed = tickets.filter(t => t.status === 'closed').sort((a, b) => closedDate(b) - closedDate(a));
  return `
    <div class="section-head">
      <div class="section-label">Closed Tickets</div>
      <button class="btn btn-sm" onclick="showTicketBoard()">Back to board</button>
    </div>
    <div class="closed-tickets">${closed.length ? closed.map(renderClosedTicketCard).join('') : emptyState('No closed tickets')}</div>`;
}

// Title, TDX link, date and people: the top of every ticket card.
function ticketCardHeader(t) {
  return `
    <div class="board-card-title" onclick="selectTicket(${t.id})">${esc(t.title)}</div>
    <div class="board-card-meta">
      <a href="${esc(ticketUrl(t))}" target="_blank" rel="noopener" class="ticket-number-link" title="Open in TDX">#${esc(ticketNumber(t))} ↗</a>
      <span>${fmtDate(ticketDate(t))}</span>
    </div>
    <div class="board-card-meta">${requesterLabel(t)}</div>
    <div class="board-card-meta">Responsible: ${esc(t.responsible || 'Unassigned')}</div>`;
}

const descriptionPreview = t => (t.description ? `<div class="board-card-description">${esc(t.description)}</div>` : '');

function renderTicketCard(t) {
  const expanded = expandedTicketCards.has(t.id);

  // Copies in each print status. Only statuses that have some get their color.
  const copies = { to_do: 0, printing: 0, complete: 0 };
  (t.prints || []).forEach(p => { copies[boardStatus(p.status)] += p.quantity || 1; });
  const statusBlock = (status, label) => `
    <div class="print-status-block ${copies[status] ? `status-${status}` : ''}">
      <span class="status-count">${copies[status]}</span>
      <span class="status-label">${label}</span>
    </div>`;

  return `
    <div class="board-card ticket-card ${t.id === activeTicket?.id ? 'active' : ''}" ${draggableAttrs(t.id, t.status)}>
      ${ticketCardHeader(t)}
      ${expanded ? '' : descriptionPreview(t)}
      ${ticketWeight(t)}
      <span class="link" onclick="toggleTicketCard(${t.id})">${expanded ? 'Collapse' : 'Expand'}</span>
      ${notesHtml(t.notes, `editTicketNotes(event, ${t.id})`)}
      <div class="print-status-grid">
        ${statusBlock('to_do', 'To Do')}
        ${statusBlock('printing', 'Printing')}
        ${statusBlock('complete', 'Done')}
      </div>
      ${issuesHtml(t.issues)}
      ${expanded ? renderTicketCardDetails(t) : ''}
    </div>`;
}

function renderTicketCardDetails(t) {
  const prints = (t.prints || []).map(p => `
    <div class="ticket-print-row">
      <span class="ticket-print-name" title="${esc(p.filename)}">${esc(p.filename)}</span>
      <button class="icon-btn" onclick="openInPrusaSlicer(${p.id})" title="Open in PrusaSlicer">🖨️</button>
      <span class="ticket-print-qty" title="Copies requested">×${p.quantity || 1}</span>
      ${printStatusPill(p.status)}
    </div>`);
  return `
    <div class="board-card-details">
      ${t.description ? `<div class="board-card-full-description">${esc(t.description)}</div>` : ''}
      ${prints.length ? prints.join('') : emptyState('No prints yet')}
      ${t.status !== 'closed' ? `<span class="link link-danger" onclick="closeTicket(${t.id})">Close ticket</span>` : ''}
    </div>`;
}

function renderClosedTicketCard(t) {
  return `
    <div class="board-card ticket-card">
      ${ticketCardHeader(t)}
      ${descriptionPreview(t)}
      <div class="board-card-meta">Closed ${fmtDate(t.closed_at)}</div>
      ${issuesHtml(t.issues)}
      <span class="link" onclick="reopenTicket(${t.id})">Reopen</span>
    </div>`;
}

function toggleTicketCard(id) {
  toggle(expandedTicketCards, id);
  renderTicketList();
}

// ============================================================
// Routing: the URL names the view, so the browser's back button works.
//   /               the ticket board
//   /complete       closed tickets
//   /tickets/<id>   one ticket
// Flask serves index.html at each of these.
// ============================================================
function navigate(path) {
  if (location.pathname !== path) history.pushState(null, '', path);
  return showRoute();
}

async function showRoute() {
  const ticketId = location.pathname.match(/^\/tickets\/(\d+)$/)?.[1];
  if (ticketId) return showTicket(Number(ticketId));
  hideTicket();
  showingClosedTickets = location.pathname === '/complete';
  renderTicketList();
}

window.addEventListener('popstate', showRoute);

function selectTicket(id) { return navigate(`/tickets/${id}`); }
function closeTicketDetail() { return navigate('/'); }
function showTicketBoard() { return navigate('/'); }
function showClosedTickets() { return navigate('/complete'); }

// ============================================================
// Ticket detail
// ============================================================
async function showTicket(id) {
  try {
    renderDetail(await api(`/tickets/${id}`));
  } catch (e) {
    toast(`Ticket ${id}: ${e.message}`, 'error');
    history.replaceState(null, '', '/');
    return showRoute();
  }
  document.querySelector('.app').classList.add('detail-open');
}

function hideTicket() {
  activeTicket = null;
  document.querySelector('.app').classList.remove('detail-open');
  document.getElementById('detailPane').innerHTML = '';
  renderHeaderStats();
}

function renderDetail(ticket) {
  activeTicket = ticket;
  const printsTotal = ticket.print_count;
  const printsDone = ticket.prints.reduce(
    (sum, p) => sum + (p.status === 'complete' ? p.quantity || 1 : p.quantity_completed || 0), 0);
  const pct = printsTotal > 0 ? Math.round(printsDone / printsTotal * 100) : 0;

  const attrs = [
    ['Responsible', ticket.responsible],
    ['Filament', ticket.filament],
    ['Infill Density', ticket.infill_density],
    ['Infill Pattern', ticket.infill_pattern],
    ['Layer Height', ticket.layer_height],
    ['Top/Bottom Fill', ticket.top_and_bottom_fill_pattern],
  ].filter(([, value]) => String(value ?? '').trim());

  const closed = ticket.status === 'closed';
  const statusControl = closed
    ? '<div class="detail-meta-item"><strong>Closed</strong></div>'
    : `<select class="status-select" onchange="updateTicketStatus(${ticket.id}, this.value)">
         ${statusOptions(TICKET_BOARD_STATUSES, TICKET_STATUS_LABELS, ticket.status)}
       </select>`;

  document.getElementById('detailPane').innerHTML = `
    <div class="detail-header">
      <div class="detail-header-top">
        <button class="btn btn-sm btn-ghost btn-back" onclick="closeTicketDetail()">← Back</button>
      </div>
      <div class="detail-title-area">
        <a class="detail-ticket-id ticket-number-link" href="${esc(ticketUrl(ticket))}" target="_blank" rel="noopener">TICKET #${esc(ticketNumber(ticket))} ↗</a>
        <div class="detail-title">${esc(ticket.title)}</div>
        <div class="detail-meta">
          <div class="detail-meta-item">from <strong>${requesterLabel(ticket)}</strong></div>
          <div class="detail-meta-item">created <strong>${fmtDate(ticketDate(ticket))}</strong></div>
          ${statusControl}
        </div>
        <div class="detail-header-attrs">
          ${attrs.map(([label, value]) => `
            <span class="detail-header-attr"><span class="field-label">${label}</span>${esc(value)}</span>`).join('')}
        </div>
      </div>
      <div class="detail-actions">
        <button class="btn btn-sm" onclick="scanTicketForUpdates(${ticket.id})">🔄 Scan for updates</button>
        <button class="btn btn-sm" onclick="openTicketForm(activeTicket)">Edit</button>
        <button class="btn btn-sm btn-ghost btn-danger" onclick="deleteTicket(${ticket.id})">Delete</button>
        ${closed
          ? `<button class="btn btn-sm btn-primary" onclick="reopenTicket(${ticket.id})">Reopen Ticket</button>`
          : `<button class="btn btn-sm btn-primary" onclick="closeTicket(${ticket.id})">Close Ticket</button>`}
      </div>
    </div>
    <div class="detail-body">
      <div class="detail-description-card">
        <div class="section-label">Description</div>
        <div class="detail-description">${esc(ticket.description || 'No description provided.')}</div>
      </div>

      ${notesHtml(ticket.notes, `editTicketNotes(event, ${ticket.id})`, 'notes-large')}

      <div class="summary-bar">
        <div class="summary-cell">
          <div class="summary-val">${printsDone} / ${printsTotal}</div>
          <div class="summary-label">Printed</div>
          <div class="progress-bar"><div class="progress-fill" style="width:${pct}%"></div></div>
        </div>
        <div class="summary-cell">
          <div class="summary-val">${formatTime(ticket.remaining_time_minutes)}</div>
          <div class="summary-label">Remaining Print Time</div>
        </div>
        <div class="summary-cell">
          <div class="summary-val">${ticket.remaining_filament_g.toFixed(1)}g</div>
          <div class="summary-label">Remaining Filament</div>
        </div>
      </div>

      <div class="board print-board">${renderPrintBoard(ticket.prints)}</div>
    </div>`;
  renderHeaderStats();
}

function renderPrintBoard(prints) {
  const newestFirst = (a, b) => new Date(b.created_at) - new Date(a.created_at);
  return PRINT_BOARD_STATUSES.map(status => renderColumn({
    status,
    label: PRINT_STATUS_LABELS[status],
    cards: prints.filter(p => boardStatus(p.status) === status).sort(newestFirst).map(renderPrintCard),
    onDrop: 'updatePrintStatus',
    emptyText: 'No prints',
  })).join('');
}

function renderPrintCard(p) {
  const qty = p.quantity || 1;
  const done = p.quantity_completed || 0;
  const left = qty - done;
  const expanded = expandedPrints.has(p.id);

  const totalTime = formatTime(p.time_minutes * left);
  const totalFilament = p.filament_mass_g != null ? fmtGrams(p.filament_mass_g * left) : '—';
  const dimensions = p.size_x_mm && p.size_y_mm && p.size_z_mm
    ? `${p.size_x_mm}×${p.size_y_mm}×${p.size_z_mm} mm`
    : 'Dimensions unknown';
  const perCopyTime = `${p.time_formatted || formatTime(p.time_minutes)}${p.time_minutes != null ? ` (${p.time_minutes.toFixed(0)} min)` : ''}`;
  const perCopyFilament = `${fmtGrams(p.filament_mass_g)} / ${p.filament_length_m != null ? `${p.filament_length_m}m` : '—'}`;

  const quantityInput = `
    <label class="field-inline">
      <span class="field-label">Qty</span>
      <input type="number" min="1" value="${qty}" class="form-input qty-input" onchange="updatePrintQuantity(${p.id}, this.value)">
    </label>`;
  const openButton = `<button class="btn btn-sm btn-ghost" onclick="openInPrusaSlicer(${p.id})" title="Open in PrusaSlicer">🖨️ Open</button>`;
  const quantityBadge = qty > 1 ? `<div class="quantity-badge">${p.status === 'printing' ? `${done}/${qty}` : qty}</div>` : '';
  const completionButtons = p.status === 'printing' && qty > 1 ? `
    <div class="completion-buttons">
      <button class="btn btn-sm btn-ghost" onclick="changeCompleted(${p.id}, 'increment')" title="Mark one more completed">+1</button>
      <button class="btn btn-sm btn-ghost" onclick="changeCompleted(${p.id}, 'decrement')" title="Unmark one completed" ${done ? '' : 'disabled'}>-1</button>
    </div>` : '';
  const problem = p.parse_error ? `<div class="board-card-error">⚠ ${esc(p.parse_error)}</div>` : issuesHtml(p.issues);

  const details = `
    <div class="board-card-details">
      <div class="board-card-row">${field('Dimensions', dimensions)}${field('Volume', p.volume_mm3 != null ? `${p.volume_mm3.toFixed(0)} mm³` : '—')}</div>
      <div class="board-card-row">${field('Print Time (per copy)', perCopyTime)}${field('Filament (per copy)', perCopyFilament)}</div>
      <div class="board-card-row">${field('Total Time', totalTime)}${field('Total Filament', totalFilament)}</div>
      <div class="board-card-row">${field('Layers', fmtCount(p.layer_count))}${field('Triangles', fmtCount(p.triangle_count))}</div>
      <div class="board-card-row">${quantityInput}${p.status === 'printing' ? field('Completed', `${done}/${qty}`) : ''}</div>
      <div class="board-card-actions">
        <select class="status-select" onchange="updatePrintStatus(${p.id}, this.value)">
          ${statusOptions(Object.keys(PRINT_STATUS_LABELS), PRINT_STATUS_LABELS, p.status)}
        </select>
        <button class="btn btn-sm btn-ghost" onclick="reanalyzePrint(${p.id})" title="Re-run analysis">↺ Re-scan</button>
        ${openButton}
        <button class="btn btn-sm btn-ghost btn-danger" onclick="deletePrint(${p.id})">Remove</button>
      </div>
    </div>`;

  return `
    <div class="board-card" ${draggableAttrs(p.id, boardStatus(p.status))}>
      ${quantityBadge}
      <div class="board-card-title">${esc(p.filename)}</div>
      <div class="board-card-meta">
        <span>⏱ ${totalTime}</span>
        <span>🧵 ${totalFilament}</span>
        <span class="link" onclick="togglePrintCard(${p.id})">${expanded ? 'Collapse' : 'Expand'}</span>
      </div>
      <div class="board-card-meta">${esc(dimensions)}</div>
      ${expanded ? '' : `<div class="board-card-collapsed-actions">${quantityInput}${openButton}</div>`}
      ${completionButtons}
      ${notesHtml(p.notes, `editPrintNotes(event, ${p.id})`)}
      ${problem}
      ${expanded ? details : ''}
    </div>`;
}

function togglePrintCard(id) {
  toggle(expandedPrints, id);
  renderDetail(activeTicket);
}

// ============================================================
// Actions
// ============================================================
async function updateTicketStatus(id, status) {
  await refresh(await api(`/tickets/${id}`, { method: 'PATCH', body: { status } }));
  toast(`Ticket marked ${TICKET_STATUS_LABELS[status] || status}`);
}

async function closeTicket(id) {
  await api(`/tickets/${id}`, { method: 'PATCH', body: { status: 'closed' } });
  if (activeTicket?.id === id) closeTicketDetail();
  await loadTickets();
  toast('Ticket closed');
}

async function reopenTicket(id) {
  await refresh(await api(`/tickets/${id}`, { method: 'PATCH', body: { status: 'received' } }));
  toast('Ticket reopened');
}

async function deleteTicket(id) {
  if (!confirm('Delete this ticket from the queue? This will not remove the ticket directory from disk.')) return;
  await api(`/tickets/${id}`, { method: 'DELETE' });
  closeTicketDetail();
  await loadTickets();
  toast('Ticket deleted');
}

// Changing a print's status marks the ticket complete once every print is.
async function updatePrintStatus(id, status) {
  let ticket = await api(`/prints/${id}`, { method: 'PATCH', body: { status } });
  if (ticket.status !== 'complete' && ticket.prints.every(p => p.status === 'complete')) {
    ticket = await api(`/tickets/${ticket.id}`, { method: 'PATCH', body: { status: 'complete' } });
    toast('All prints complete! Ticket marked complete.');
  } else {
    toast(`Print marked ${PRINT_STATUS_LABELS[status] || status}`);
  }
  await refresh(ticket);
}

async function updatePrintQuantity(id, value) {
  const quantity = parseInt(value, 10);
  if (!(quantity >= 1)) return toast('Quantity must be at least 1', 'error');
  await refresh(await api(`/prints/${id}`, { method: 'PATCH', body: { quantity } }));
  toast('Quantity updated');
}

// direction: 'increment' or 'decrement'
async function changeCompleted(id, direction) {
  await refresh(await api(`/prints/${id}/${direction}-completed`, { method: 'POST' }));
}

async function deletePrint(id) {
  if (!confirm('Remove this file from the ticket?')) return;
  await refresh(await api(`/prints/${id}`, { method: 'DELETE' }));
  toast('File removed');
}

async function reanalyzePrint(id) {
  toast('Re-scanning model…');
  await refresh(await api(`/prints/${id}/reanalyze`, { method: 'POST' }));
  toast('Re-scan complete');
}

async function openInPrusaSlicer(id) {
  const res = await api(`/prints/${id}/open-in-prusaslicer`, { method: 'POST' });
  if (res.warning) toast(`Opened in PrusaSlicer, but filament not set: ${res.warning}`, 'error');
  else toast(res.message);
}

// "3 new, 1 updated" from counts; empty when they're all zero.
const countSummary = counts => counts.filter(([n]) => n > 0).map(([n, label]) => `${n} ${label}`).join(', ');

async function scanTicketForUpdates(id) {
  toast('Scanning for print updates…');
  const { summary, ticket } = await api(`/tickets/${id}/scan-for-updates`, { method: 'POST' });
  const changes = countSummary([
    [summary.added.length, 'new'],
    [summary.updated.length, 'updated'],
    [summary.removed.length, 'removed'],
  ]);
  toast(changes ? `Scan complete: ${changes}` : 'No changes found');
  if (summary.errors.length) console.warn('Scan errors:', summary.errors);
  await refresh(ticket);
}

// ============================================================
// Modals
// ============================================================
function showModal(title, body) {
  document.getElementById('modalContainer').innerHTML = `
    <div class="modal-overlay" onclick="if (event.target === this) closeModal()">
      <div class="modal">
        <div class="modal-header">
          <div class="modal-title">${title}</div>
          <button class="btn btn-ghost btn-sm" onclick="closeModal()">✕</button>
        </div>
        <div class="modal-body">${body}</div>
      </div>
    </div>`;
}

function closeModal() {
  document.getElementById('modalContainer').innerHTML = '';
}

// New ticket when `ticket` is null, otherwise edit it.
function openTicketForm(ticket = null) {
  showModal(ticket ? `Edit Ticket #${esc(ticketNumber(ticket))}` : 'New Ticket', `
    <div class="form-group">
      <label class="form-label">Title *</label>
      <input class="form-input" id="tf-title" value="${esc(ticket?.title)}" placeholder="e.g. Robotics Club — Arm Parts">
    </div>
    <div class="form-group">
      <label class="form-label">Requester</label>
      <input class="form-input" id="tf-requester" value="${esc(ticket?.requester)}" placeholder="Name or team">
    </div>
    <div class="form-group">
      <label class="form-label">Notes</label>
      <textarea class="form-textarea" id="tf-notes" placeholder="Any special instructions…">${esc(ticket?.notes)}</textarea>
    </div>
    <div class="form-footer">
      <button class="btn" onclick="closeModal()">Cancel</button>
      <button class="btn btn-primary" onclick="submitTicketForm(${ticket ? ticket.id : 'null'})">${ticket ? 'Save Changes' : 'Create Ticket'}</button>
    </div>`);
  document.getElementById('tf-title').focus();
}

async function submitTicketForm(id) {
  const value = name => document.getElementById(`tf-${name}`).value.trim();
  const body = { title: value('title'), requester: value('requester'), notes: value('notes') };
  if (!body.title) return toast('Title is required', 'error');

  const ticket = await api(id ? `/tickets/${id}` : '/tickets', { method: id ? 'PATCH' : 'POST', body });
  closeModal();
  if (id) {
    await refresh(ticket);
  } else {
    await loadTickets();
    await selectTicket(ticket.id);
  }
  toast(id ? 'Ticket updated' : 'Ticket created');
}

// ============================================================
// Import from the print folder
// ============================================================
// Calls onMessage with each line of a streamed newline-delimited JSON response.
async function readNdjson(res, onMessage) {
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  for (;;) {
    const { done, value } = await reader.read();
    buffer += decoder.decode(value, { stream: !done });
    const lines = buffer.split('\n');
    buffer = done ? '' : lines.pop();
    lines.filter(line => line.trim()).forEach(line => onMessage(JSON.parse(line)));
    if (done) return;
  }
}

async function rescanDirectory() {
  const btn = document.getElementById('rescanBtn');
  const label = btn.innerHTML;
  btn.disabled = true;
  btn.innerHTML = '⏳ Scanning for new tickets…';
  showModal('Scanning for New Tickets', '<div id="importProgress">Scanning for new tickets…</div><div id="importFiles"></div>');

  const progress = document.getElementById('importProgress');
  const imported = {};  // ticket id -> filenames
  let summary = null;

  try {
    const res = await fetch('/api/import-from-directory', { method: 'POST' });
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
    await readNdjson(res, msg => {
      const importing = `Importing ticket <strong>#${msg.ticket_id}</strong>…`;
      if (msg.type === 'start') progress.textContent = msg.message;
      if (msg.type === 'ticket') progress.innerHTML = importing;
      if (msg.type === 'file') {
        progress.innerHTML = `${importing}<br>Processing <strong>${esc(msg.filename)}</strong>`;
        if (msg.status === 'completed') (imported[msg.ticket_id] ||= []).push(msg.filename);
      }
      if (msg.type === 'summary') summary = msg.summary;
    });

    progress.textContent = 'Import complete!';
    document.getElementById('importFiles').innerHTML = renderImportedFiles(imported, summary);

    const changes = countSummary([
      [summary.created_tickets, 'new ticket(s)'],
      [summary.updated_tickets, 'updated'],
      [summary.added_prints, 'print(s) added'],
    ]);
    const errors = summary.errors.length ? ` (${summary.errors.length} error(s), see console)` : '';
    if (summary.errors.length) console.warn('Import errors:', summary.errors);
    toast(changes ? `✓ Import complete: ${changes}${errors}` : `No new tickets or prints found${errors}`, errors ? 'error' : 'success');
    if (changes) await loadTickets();
  } catch (err) {
    progress.textContent = 'Import failed!';
    toast('Failed to scan directory: ' + err.message, 'error');
  } finally {
    btn.disabled = false;
    btn.innerHTML = label;
  }
}

function renderImportedFiles(imported, summary) {
  const titles = Object.fromEntries((summary?.tickets || []).map(t => [t.id, t.title]));
  const ids = Object.keys(imported);
  if (!ids.length) return emptyState('No new prints were imported.');
  return ids.map(id => `
    <div class="import-ticket">
      <div class="import-ticket-title">${esc(titles[id] || `Ticket #${id}`)} (${id})</div>
      <ul>${imported[id].map(f => `<li>${esc(f)}</li>`).join('')}</ul>
    </div>`).join('');
}

// ============================================================
// Keyboard shortcuts and startup
// ============================================================
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') closeModal();
  if ((e.metaKey || e.ctrlKey) && e.key === 'n') {
    e.preventDefault();
    openTicketForm();
  }
});

loadTickets().then(showRoute);
