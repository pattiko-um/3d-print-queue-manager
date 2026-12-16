// ============================================================
// State
// ============================================================
let tickets = [];
let activeTicketId = null;
let stlFiles = [];
let dragPrintId = null;
let dragTicketId = null;
let showingClosedTickets = false;
const expandedPrints = new Set();
const ticketBoardStatuses = ['received', 'awaiting_input', 'in_process', 'complete'];
const ticketBoardLabels = {
  received: 'Received',
  awaiting_input: 'Awaiting Filament',
  in_process: 'In Progress',
  complete: 'Complete'
};
const printBoardStatuses = ['to_do', 'awaiting_input', 'printing', 'complete'];
const printBoardLabels = {
  to_do: 'To Do',
  awaiting_input: 'Awaiting Input',
  printing: 'Printing',
  complete: 'Complete'
};
const expandedTicketCards = new Set();

function ticketUrl(ticket) {
  const id = ticket.external_ticket_id || ticket.id;
  return ticket.ticket_url || `https://teamdynamix.umich.edu/TDNext/Apps/46/Tickets/TicketDet.aspx?TicketID=${id}`;
}

// ============================================================
// API
// ============================================================
async function api(path, opts = {}) {
  const res = await fetch('/api' + path, {
    headers: { 'Content-Type': 'application/json' },
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || 'Request failed');
  return data;
}

// ============================================================
// Toast
// ============================================================
function toast(msg, type = 'success') {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.className = `show ${type}`;
  setTimeout(() => { el.className = ''; }, 3000);
}

// ============================================================
// Stats
// ============================================================
async function loadStats() {
  try {
    const s = await api('/stats');
    document.getElementById('stat-todo').textContent = s.tickets.received || s.tickets.todo || 0;
    document.getElementById('stat-inprog').textContent = s.tickets.in_process || s.tickets.in_progress || 0;
    document.getElementById('stat-done').textContent = s.tickets.complete || s.tickets.done || 0;
    document.getElementById('stat-time').textContent = formatTime(s.total_time_minutes);
    document.getElementById('stat-filament').textContent = `${(s.total_filament_g/1000).toFixed(2)} kg`;
  } catch(e) {}
}

// ============================================================
// Ticket List
// ============================================================
async function loadTickets() {
  tickets = await api('/tickets');
  renderTicketList();
  loadStats();
}

function renderTicketList() {
  const el = document.getElementById('ticketList');
  if (!tickets.length) {
    el.innerHTML = '<div class="loading" style="padding:16px;text-align:center">No tickets yet</div>';
    return;
  }

  if (showingClosedTickets) {
    const closed = tickets
      .filter(t => (t.status || '') === 'closed')
      .sort((a, b) => new Date(b.closed_at || b.updated_at || b.created_at) - new Date(a.closed_at || a.updated_at || a.created_at));
    el.innerHTML = `
      <div class="section-head">
        <div class="section-label">Closed Tickets</div>
        <button class="btn btn-sm" onclick="showTicketBoard()">Back to board</button>
      </div>
      <div class="ticket-board-delivered">
        ${closed.length === 0 ? `<div class="loading" style="padding:20px;text-align:center;color:var(--text3)">No closed tickets</div>` : closed.map(renderClosedTicketCard).join('')}
      </div>
    `;
    return;
  }

  const groups = ticketBoardStatuses.reduce((acc, status) => {
    acc[status] = tickets.filter(t => (t.status || 'received') === status);
    return acc;
  }, {});

  el.innerHTML = `
    <div class="ticket-board">
      ${ticketBoardStatuses.map(status => renderTicketBoardColumn(status, groups[status])).join('')}
    </div>
  `;
}

function showClosedTickets() {
  showingClosedTickets = true;
  renderTicketList();
}

function showTicketBoard() {
  showingClosedTickets = false;
  renderTicketList();
}

function renderClosedTicketCard(t) {
  const issueLabel = t.issues && t.issues.length ? `<span class="board-card-issue">⚠ ${esc(t.issues.join(', '))}</span>` : '';
  const description = t.description ? `<div class="board-card-description board-card-description-preview">${esc(t.description)}</div>` : '';
  const responsible = t.responsible ? `<div class="board-card-meta"><span>Responsible: ${esc(t.responsible)}</span></div>` : '';
  return `
    <div class="board-card ticket-card delivered-card">
      <div class="board-card-summary">
        <div>
          <div class="board-card-title"><a href="${esc(ticketUrl(t))}" target="_blank" class="ticket-card-title">${esc(t.title)}</a></div>
          <div class="board-card-meta">
            <span style="font-size: 10px; color: var(--text3);">Created ${fmtDate(t.created_at)}</span>
          </div>
          ${responsible}
          ${description}
          <div class="board-card-meta">
            <span>Closed ${fmtDate(t.closed_at)}</span>
          </div>
          <div class="board-card-meta">
            <span class="board-card-pill ${badgeClass(t.status)}">${esc(statusLabel(t.status))}</span>
          </div>
        </div>
        <button class="board-card-toggle" onclick="selectTicket(${t.id})">›</button>
      </div>
      <div class="board-card-actions">
        <span onclick="event.stopPropagation(); reopenTicket(${t.id})" class="board-card-link board-card-reopen-link">Reopen</span>
      </div>
      ${issueLabel}
    </div>
  `;
}

function renderTicketBoardColumn(status, items) {
  const sorted = items.sort((a, b) => new Date(a.created_at) - new Date(b.created_at));
  return `
    <div class="board-column">
      <div class="board-column-header">
        <div class="board-column-title">${esc(ticketBoardLabels[status])}</div>
        <div class="board-column-count">${sorted.length}</div>
      </div>
      <div class="board-column-body"
           id="ticket-board-column-${status}"
           ondragover="allowDrop(event)"
           ondragenter="onDragEnter(event)"
           ondragleave="onDragLeave(event)"
           ondrop="dropTicketCard(event,'${status}')">
        ${sorted.length === 0 ? `<div class="loading" style="padding:20px;text-align:center;color:var(--text3)">No tickets</div>` : sorted.map(renderTicketCard).join('')}
      </div>
    </div>
  `;
}

function renderTicketCard(t) {
  const isActive = t.id === activeTicketId ? 'active' : '';
  const isExpandedCard = expandedTicketCards.has(t.id) ? 'expanded' : '';
  const hasIssues = t.issues && t.issues.length > 0;
  const issueLabel = hasIssues ? `<span class="board-card-issue">⚠ ${esc(t.issues.join(', '))}</span>` : '';
  
  // Calculate print status counts (accounting for quantity)
  const statusCounts = {
    to_do: 0,
    awaiting_input: 0,
    printing: 0,
    complete: 0
  };
  
  if (t.prints) {
    t.prints.forEach(p => {
      const qty = p.quantity || 1;
      const status = p.status || 'to_do';
      if (status === 'complete') {
        statusCounts['complete'] += qty;
      } else if (status === 'printing') {
        statusCounts['printing'] += qty;
      } else if (status === 'awaiting_input') {
        statusCounts['awaiting_input'] += qty;
      } else {
        statusCounts['to_do'] += qty;
      }
    });
  }
  
  // Notes section
  const notesHtml = t.notes ? `<span class="ticket-notes-text" onclick="editTicketNotes(event, ${t.id})" title="Click to edit">${esc(t.notes)}</span>` : `<span class="ticket-notes-text ticket-notes-empty" onclick="editTicketNotes(event, ${t.id})" title="Click to add notes">Add notes…</span>`;
  const showExpanded = expandedTicketCards.has(t.id);
  const descriptionPreview = t.description ? `<div class="board-card-description board-card-description-preview">${esc(t.description)}</div>` : '';
  const expandedDescription = showExpanded && t.description ? `<div class="board-card-expanded-description">${esc(t.description)}</div>` : '';
  const responsible = t.responsible ? `<div class="board-card-meta board-card-meta-row"><span>Responsible: ${esc(t.responsible)}</span></div>` : '<div class="board-card-meta board-card-meta-row"><span>Responsible: Unassigned</span></div>';
  
  return `
    <div class="board-card ticket-card ${isActive} ${isExpandedCard}"
         id="ticket-board-card-${t.id}"
         draggable="true"
         ondragstart="onTicketDragStart(event, ${t.id})">
      <div class="board-card-header">
        <div class="board-card-title"><span onclick="selectTicket(${t.id})" class="ticket-card-title">${esc(t.title)}</span></div>
      </div>
      <div class="board-card-summary">
        <div class="board-card-meta">
          <span style="font-size: 11px; color: var(--text2);">${fmtDate(t.created_at)}</span> | 
          <span>${t.requester ? esc(t.requester) : 'No requester'}</span>
        </div>
        ${responsible}
        ${showExpanded ? '' : descriptionPreview}
        <div class="board-card-meta">
          <span>⏱ ${formatTime(t.remaining_time_minutes)}</span>
          <span>🧵 ${t.remaining_filament_g.toFixed(0)}g</span>
        </div>
        <div class="board-card-actions">
          <span onclick="toggleTicketDetails(event, ${t.id})" class="board-card-link">${expandedTicketCards.has(t.id) ? 'Collapse' : 'Expand'}</span>
        </div>
        <div class="ticket-notes-section">${notesHtml}</div>
        <div class="print-status-grid">
          <div class="print-status-block status-to_do">
            <div class="status-count">${statusCounts['to_do']}</div>
            <div class="status-label">To Do</div>
          </div>
          <div class="print-status-block status-awaiting_input">
            <div class="status-count">${statusCounts['awaiting_input']}</div>
            <div class="status-label">Awaiting</div>
          </div>
          <div class="print-status-block status-printing">
            <div class="status-count">${statusCounts['printing']}</div>
            <div class="status-label">Printing</div>
          </div>
          <div class="print-status-block status-complete">
            <div class="status-count">${statusCounts['complete']}</div>
            <div class="status-label">Done</div>
          </div>
        </div>
      </div>
      ${issueLabel}
      <div class="board-card-details">
        ${expandedDescription}
        ${t.prints && t.prints.length ? t.prints.map(p => `
          <div class="board-card-row ticket-print-row">
            <span class="ticket-print-name">${esc(p.filename)}</span>
            <span class="board-card-pill ${badgeClass('print-'+p.status)}">${esc(printStatusLabel(p.status))}</span>
          </div>
        `).join('') : '<div class="ticket-print-empty">No prints yet</div>'}
        ${t.status !== 'closed' ? `<div class="board-card-detail-actions"><span onclick="event.stopPropagation(); closeTicket(${t.id})" class="board-card-link board-card-close-link">Close ticket</span></div>` : ''}
      </div>
    </div>
  `;
}

// ============================================================
// Ticket Detail
// ============================================================
async function selectTicket(id) {
  activeTicketId = id;
  renderTicketList();
  const ticket = await api(`/tickets/${id}`);
  renderDetail(ticket);
  document.querySelector('.app').classList.add('detail-open');
}

function toggleTicketDetails(event, ticketId) {
  event.stopPropagation();
  if (expandedTicketCards.has(ticketId)) {
    expandedTicketCards.delete(ticketId);
  } else {
    expandedTicketCards.add(ticketId);
  }
  renderTicketList();
}

function renderDetail(ticket) {
  const pane = document.getElementById('detailPane');
  const printsDone = ticket.prints.reduce((sum, p) => {
    const qty = p.quantity || 1;
    return sum + (p.status === 'complete' ? qty : (p.quantity_completed || 0));
  }, 0);
  const printsTotal = ticket.print_count || ticket.prints.reduce((sum, p) => sum + (p.quantity || 1), 0);
  const pct = printsTotal > 0 ? Math.round(printsDone / printsTotal * 100) : 0;
  const attrRows = [
    ['Responsible', ticket.responsible],
    ['Requester', ticket.requester],
    ['Filament', ticket.filament],
    ['Infill Density', ticket.infill_density],
    ['Infill Pattern', ticket.infill_pattern],
    ['Layer Height', ticket.layer_height],
    ['Top/Bottom Fill', ticket.top_and_bottom_fill_pattern],
  ].filter(([, value]) => value && String(value).trim());
  const compactAttrHtml = attrRows.length ? `<div class="detail-header-attrs">${attrRows.map(([label, value]) => `<span class="detail-header-attr"><span class="detail-header-attr-label">${esc(label)}</span><span class="detail-header-attr-value">${esc(value)}</span></span>`).join('')}</div>` : '';

  pane.innerHTML = `
    <div class="detail-header">
      <div class="detail-header-top">
        <button class="btn btn-sm btn-ghost btn-back" onclick="closeTicketDetail()">← Back</button>
      </div>
      <div class="detail-title-area">
        <div class="detail-ticket-id">TICKET #${String(ticket.id).padStart(4,'0')}</div>
        <div class="detail-title">${esc(ticket.title)}</div>
        <div class="detail-meta">
          ${ticket.requester ? `<div class="detail-meta-item">from <strong>${esc(ticket.requester)}</strong></div>` : ''}
          <div class="detail-meta-item">created <strong>${fmtDate(ticket.created_at)}</strong></div>
          ${ticket.status === 'closed'
            ? `<div class="detail-meta-item"><strong>Closed</strong></div>`
            : `<select class="status-select" onchange="updateTicketStatus(${ticket.id}, this.value)">
                 <option value="received" ${ticket.status==='received'?'selected':''}>Received</option>
                 <option value="awaiting_input" ${ticket.status==='awaiting_input'?'selected':''}>Awaiting Filament</option>
                 <option value="in_process" ${ticket.status==='in_process'?'selected':''}>In Progress</option>
                 <option value="complete" ${ticket.status==='complete'?'selected':''}>Complete</option>
               </select>`}
        </div>
        ${compactAttrHtml}
      </div>
      <div class="detail-actions">
        <button class="btn btn-sm" onclick="scanTicketForUpdates(${ticket.id})">🔄 Scan for updates</button>
        <button class="btn btn-sm" onclick="openEditTicketModal(${ticket.id})">Edit</button>
        <button class="btn btn-sm btn-ghost btn-danger" onclick="deleteTicket(${ticket.id})">Delete</button>
        ${ticket.status === 'closed' ? `<button class="btn btn-sm btn-primary" onclick="reopenTicket(${ticket.id})">Reopen Ticket</button>` : `<button class="btn btn-sm btn-primary" onclick="closeTicket(${ticket.id})">Close Ticket</button>`}
      </div>
    </div>
    <div class="detail-body">
      <div class="detail-description-card">
        <div class="detail-section-label">Description</div>
        <div class="detail-description">${esc(ticket.description || 'No description provided.')}</div>
      </div>

      ${ticket.notes ? `<div class="notes-block" onclick="editDetailTicketNotes(event, ${ticket.id})" title="Click to edit">${esc(ticket.notes)}</div>` : `<div class="notes-block notes-block-empty" onclick="editDetailTicketNotes(event, ${ticket.id})" title="Click to add notes">Add notes…</div>`}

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

      <div class="board">
        ${renderBoardColumns(ticket.prints)}
      </div>
    </div>
  `;
}

function renderBoardColumns(prints) {
  const groups = printBoardStatuses.reduce((acc, status) => {
    acc[status] = [];
    return acc;
  }, {});

  prints.forEach(p => {
    const key = printBoardStatuses.includes(p.status) ? p.status : 'to_do';
    groups[key].push(p);
  });

  // Sort prints within each status by updated_at (newest first)
  Object.keys(groups).forEach(status => {
    groups[status].sort((a, b) => new Date(b.created_at) - new Date(a.created_at));
  });

  return printBoardStatuses.map(status => renderBoardColumn(status, groups[status])).join('');
}

function renderBoardColumn(status, prints) {
  return `
    <div class="board-column">
      <div class="board-column-header">
        <div class="board-column-title">${esc(printBoardLabels[status])}</div>
        <div class="board-column-count">${prints.length}</div>
      </div>
      <div class="board-column-body"
           id="board-column-${status}"
           ondragover="allowDrop(event)"
           ondragenter="onDragEnter(event)"
           ondragleave="onDragLeave(event)"
           ondrop="dropCard(event,'${status}')">
        ${prints.length === 0
          ? `<div class="loading" style="padding:20px;text-align:center;color:var(--text3)">No prints</div>`
          : prints.map(renderBoardCard).join('')}
      </div>
    </div>
  `;
}

function renderBoardCard(p) {
  const hasError = !!p.parse_error;
  const hasIssues = p.issues && p.issues.length > 0;
  const issueText = hasError ? p.parse_error : hasIssues ? p.issues.join(', ') : '';
  
  // Account for quantity in calculations
  const qty = p.quantity || 1;
  const qty_completed = p.quantity_completed || 0;
  const effective_qty = qty - qty_completed; // Remaining copies for this print
  
  const timeLabel = p.time_formatted || formatTime(p.time_minutes);
  const totalTime = p.time_minutes ? (p.time_minutes * effective_qty) : 0;
  const totalTimeFmt = formatTime(totalTime);
  
  const filamentLabel = p.filament_mass_g != null ? `${(p.filament_mass_g * effective_qty).toFixed(0)}g` : '—';
  const dimensionLabel = p.size_x_mm && p.size_y_mm && p.size_z_mm
    ? `${p.size_x_mm}×${p.size_y_mm}×${p.size_z_mm} mm`
    : 'Dimensions unknown';
  const expanded = expandedPrints.has(p.id) ? 'expanded' : '';
  
  // Quantity badge
  const badgeValue = p.status === 'printing' ? `${qty_completed}/${qty}` : qty;
  const qtyBadge = qty > 1 ? `<div class="quantity-badge">${badgeValue}</div>` : '';
  const toggleText = expanded ? 'Collapse' : 'Expand';
  const collapsedActions = !expanded ? `
    <div class="board-card-collapsed-actions">
      <div class="board-card-field board-card-field-inline">
        <span class="board-card-field-label">Qty</span>
        <input type="number" min="1" value="${qty}" class="form-input" style="width: 60px;" onchange="updatePrintQuantity(${p.id}, this.value)">
      </div>
      <button class="btn btn-sm btn-ghost" onclick="openInPrusaSlicer(${p.id})" title="Open in PrusaSlicer">🖨️ Open</button>
    </div>` : '';
  
  // Completion buttons for printing status
  const completionButtons = p.status === 'printing' && qty > 1 ? `
    <div class="completion-buttons">
      <button class="btn btn-sm btn-ghost" onclick="incrementCompleted(${p.id})" title="Mark one more completed">+1</button>
      <button class="btn btn-sm btn-ghost" onclick="decrementCompleted(${p.id})" title="Unmark one completed" ${qty_completed <= 0 ? 'disabled' : ''}>-1</button>
    </div>
  ` : '';
  
  // Notes section
  const notesHtml = p.notes ? `<span class="print-notes-text" onclick="editPrintNotes(event, ${p.id})" title="Click to edit">${esc(p.notes)}</span>` : `<span class="print-notes-text print-notes-empty" onclick="editPrintNotes(event, ${p.id})" title="Click to add notes">Add notes…</span>`;

  return `
    <div class="board-card ${expanded}" id="board-card-${p.id}"
         draggable="true"
         ondragstart="onDragStart(event, ${p.id})">
      <div class="board-card-summary">
        <div>
          <div class="board-card-title">${esc(p.filename)}</div>
          <div class="board-card-meta">
            <span>⏱ ${totalTimeFmt}</span>
            <span>🧵 ${filamentLabel}</span>
            <span class="board-card-link" onclick="toggleCardDetails(event, ${p.id})">${toggleText}</span>
          </div>
          <div class="board-card-meta">
            <span>${esc(dimensionLabel)}</span>
          </div>
        </div>
        ${qtyBadge}
      </div>
      ${collapsedActions}
      ${completionButtons}
      <div class="print-notes-section">${notesHtml}</div>
      ${issueText ? `<div class="${hasError ? 'board-card-error' : 'board-card-issue'}">⚠ ${esc(issueText)}</div>` : ''}
      <div class="board-card-details">
        <div class="board-card-row">
          <div class="board-card-field">
            <span class="board-card-field-label">Dimensions</span>
            <span class="board-card-field-value">${esc(dimensionLabel)}</span>
          </div>
          <div class="board-card-field">
            <span class="board-card-field-label">Volume</span>
            <span class="board-card-field-value">${p.volume_mm3 != null ? p.volume_mm3.toFixed(0) + ' mm³' : '—'}</span>
          </div>
        </div>
        <div class="board-card-row">
          <div class="board-card-field">
            <span class="board-card-field-label">Print Time (per copy)</span>
            <span class="board-card-field-value">${timeLabel} ${p.time_minutes != null ? `(${p.time_minutes.toFixed(0)} min)` : ''}</span>
          </div>
          <div class="board-card-field">
            <span class="board-card-field-label">Filament (per copy)</span>
            <span class="board-card-field-value">${p.filament_mass_g != null ? `${p.filament_mass_g.toFixed(0)}g` : '—'} / ${p.filament_length_m != null ? `${p.filament_length_m}m` : '—'}</span>
          </div>
        </div>
        <div class="board-card-row">
          <div class="board-card-field">
            <span class="board-card-field-label">Total Time</span>
            <span class="board-card-field-value">${totalTimeFmt}</span>
          </div>
          <div class="board-card-field">
            <span class="board-card-field-label">Total Filament</span>
            <span class="board-card-field-value">${filamentLabel}</span>
          </div>
        </div>
        <div class="board-card-row">
          <div class="board-card-field">
            <span class="board-card-field-label">Layers</span>
            <span class="board-card-field-value">${p.layer_count != null ? p.layer_count.toLocaleString() : '—'}</span>
          </div>
          <div class="board-card-field">
            <span class="board-card-field-label">Triangles</span>
            <span class="board-card-field-value">${p.triangle_count != null ? p.triangle_count.toLocaleString() : '—'}</span>
          </div>
        </div>
        <div class="board-card-row">
          <div class="board-card-field" style="flex: 1;">
            <span class="board-card-field-label">Quantity</span>
            <input type="number" min="1" value="${qty}" class="form-input" style="width: 60px;" onchange="updatePrintQuantity(${p.id}, this.value)">
          </div>
          ${p.status === 'printing' ? `
          <div class="board-card-field" style="flex: 1;">
            <span class="board-card-field-label">Completed</span>
            <span class="board-card-field-value">${qty_completed}/${qty}</span>
          </div>
          ` : ''}
        </div>
        <div class="board-card-actions">
          <select class="status-select" onchange="updatePrintStatus(${p.id}, this.value)">
            <option value="to_do" ${p.status==='to_do'?'selected':''}>To Do</option>
            <option value="awaiting_input" ${p.status==='awaiting_input'?'selected':''}>Awaiting Input</option>
            <option value="queued" ${p.status==='queued'?'selected':''}>Queued</option>
            <option value="printing" ${p.status==='printing'?'selected':''}>Printing</option>
            <option value="complete" ${p.status==='complete'?'selected':''}>Complete</option>
          </select>
          <button class="btn btn-sm btn-ghost" onclick="reanalyzePrint(${p.id})" title="Re-run analysis">↺ Re-scan</button>
          <button class="btn btn-sm btn-ghost" onclick="openInPrusaSlicer(${p.id})" title="Open in PrusaSlicer">🖨️ Open</button>
          <button class="btn btn-sm btn-ghost btn-danger" onclick="deletePrint(${p.id})">Remove</button>
        </div>
      </div>
    </div>
  `;
}

function toggleCardDetails(event, printId) {
  event.stopPropagation();
  if (expandedPrints.has(printId)) {
    expandedPrints.delete(printId);
  } else {
    expandedPrints.add(printId);
  }
  const ticket = activeTicketId ? api(`/tickets/${activeTicketId}`) : null;
  if (ticket) {
    ticket.then(renderDetail);
  }
}

function onDragStart(evt, printId) {
  dragPrintId = printId;
  evt.dataTransfer.setData('text/plain', String(printId));
  evt.dataTransfer.effectAllowed = 'move';
  const el = document.getElementById(`board-card-${printId}`);
  if (el) el.classList.add('dragging');
}

function onTicketDragStart(evt, ticketId) {
  dragTicketId = ticketId;
  evt.dataTransfer.setData('text/plain', String(ticketId));
  evt.dataTransfer.effectAllowed = 'move';
  const el = document.getElementById(`ticket-board-card-${ticketId}`);
  if (el) el.classList.add('dragging');
}

function allowDrop(evt) {
  evt.preventDefault();
}

function onDragEnter(evt) {
  evt.preventDefault();
  evt.currentTarget.classList.add('dragover');
}

function onDragLeave(evt) {
  evt.currentTarget.classList.remove('dragover');
}

async function dropCard(evt, status) {
  evt.preventDefault();
  evt.currentTarget.classList.remove('dragover');
  const payload = evt.dataTransfer.getData('text/plain');
  const printId = dragPrintId || Number(payload);
  if (!printId) return;
  const card = document.getElementById(`board-card-${printId}`);
  if (card) card.classList.remove('dragging');
  dragPrintId = null;
  await updatePrintStatus(Number(printId), status);
}

async function dropTicketCard(evt, status) {
  evt.preventDefault();
  evt.currentTarget.classList.remove('dragover');
  const payload = evt.dataTransfer.getData('text/plain');
  const ticketId = dragTicketId || Number(payload);
  if (!ticketId) return;
  const card = document.getElementById(`ticket-board-card-${ticketId}`);
  if (card) card.classList.remove('dragging');
  dragTicketId = null;
  await updateTicketStatus(Number(ticketId), status);
}

// ============================================================
// Actions
// ============================================================
async function updateTicketStatus(id, status) {
  await api(`/tickets/${id}`, { method: 'PATCH', body: { status } });
  await loadTickets();
  if (activeTicketId === id) {
    const t = await api(`/tickets/${id}`);
    renderDetail(t);
  }
  toast(`Ticket marked ${statusLabel(status)}`);
}

function closeTicketDetail() {
  activeTicketId = null;
  document.querySelector('.app').classList.remove('detail-open');
  renderTicketList();
  document.getElementById('detailPane').innerHTML = `
    <div class="detail-empty">
      <div class="detail-empty-icon">⬡</div>
      <p>Select a ticket to view details</p>
    </div>`;
}

async function updatePrintStatus(printId, status) {
  await api(`/prints/${printId}`, { method: 'PATCH', body: { status } });
  let t = await api(`/tickets/${activeTicketId}`);
  
  // Auto-complete ticket if all prints are complete
  const allComplete = t.prints.every(p => p.status === 'complete');
  if (allComplete && t.status !== 'complete') {
    await api(`/tickets/${activeTicketId}`, { method: 'PATCH', body: { status: 'complete' } });
    t = await api(`/tickets/${activeTicketId}`);
    toast('All prints complete! Ticket marked complete.');
  } else {
    toast(`Print marked ${printStatusLabel(status)}`);
  }
  
  renderDetail(t);
  await loadStats();
  await loadTickets();
}

async function deleteTicket(id) {
  if (!confirm('Delete this ticket from the queue? This will not remove the ticket directory from disk.')) return;
  await api(`/tickets/${id}`, { method: 'DELETE' });
  activeTicketId = null;
  document.querySelector('.app').classList.remove('detail-open');
  document.getElementById('detailPane').innerHTML = `
    <div class="detail-empty">
      <div class="detail-empty-icon">⬡</div>
      <p>Select a ticket to view details</p>
    </div>`;
  await loadTickets();
  toast('Ticket deleted');
}

async function deletePrint(id) {
  if (!confirm('Remove this file from the ticket?')) return;
  const ticket = await api(`/prints/${id}`, { method: 'DELETE' });
  renderDetail(ticket);
  await loadTickets();
  toast('File removed');
}

async function reanalyzePrint(id) {
  toast('Re-scanning STL…');
  const ticket = await api(`/prints/${id}/reanalyze`, { method: 'POST' });
  renderDetail(ticket);
  toast('Re-scan complete');
}

async function openInPrusaSlicer(id) {
  try {
    const res = await api(`/prints/${id}/open-in-prusaslicer`, { method: 'POST' });
    if (res.warning) toast(`Opened in PrusaSlicer, but filament not set: ${res.warning}`, 'error');
    else toast(res.message);
  } catch (e) {
    toast('Failed to open in PrusaSlicer', 'error');
  }
}

async function updatePrintQuantity(printId, quantity) {
  const qty = parseInt(quantity);
  if (qty < 1 || isNaN(qty)) {
    toast('Quantity must be at least 1', 'error');
    return;
  }
  
  await api(`/prints/${printId}`, { method: 'PATCH', body: { quantity: qty } });
  const ticket = await api(`/tickets/${activeTicketId}`);
  renderDetail(ticket);
  await loadStats();
  await loadTickets();
  toast('Quantity updated');
}

async function closeTicket(ticketId) {
  await api(`/tickets/${ticketId}`, { method: 'PATCH', body: { status: 'closed' } });
  activeTicketId = null;
  document.querySelector('.app').classList.remove('detail-open');
  document.getElementById('detailPane').innerHTML = `
    <div class="detail-empty">
      <div class="detail-empty-icon">⬡</div>
      <p>Select a ticket to view details</p>
    </div>`;
  await loadTickets();
  toast('Ticket closed');
}

async function reopenTicket(ticketId) {
  await api(`/tickets/${ticketId}`, { method: 'PATCH', body: { status: 'received' } });
  if (activeTicketId === ticketId) {
    const ticket = await api(`/tickets/${ticketId}`);
    renderDetail(ticket);
  }
  await loadTickets();
  await loadStats();
  toast('Ticket reopened');
}

async function incrementCompleted(printId) {
  await api(`/prints/${printId}/increment-completed`, { method: 'POST' });
  const ticket = await api(`/tickets/${activeTicketId}`);
  renderDetail(ticket);
  await loadStats();
  await loadTickets();
}

async function decrementCompleted(printId) {
  await api(`/prints/${printId}/decrement-completed`, { method: 'POST' });
  const ticket = await api(`/tickets/${activeTicketId}`);
  renderDetail(ticket);
  await loadStats();
  await loadTickets();
}

function editPrintNotes(event, printId) {
  event.stopPropagation();
  const section = document.querySelector(`#board-card-${printId} .print-notes-section`);
  if (!section) return;
  
  const currentNotes = section.textContent.trim();
  const isEmpty = section.querySelector('.print-notes-empty') !== null;
  const notesText = isEmpty ? '' : currentNotes;
  
  section.innerHTML = `
    <textarea class="print-notes-textarea" id="notes-textarea-${printId}" autofocus>${esc(notesText)}</textarea>
  `;
  
  const textarea = document.getElementById(`notes-textarea-${printId}`);
  textarea.focus();
  textarea.select();
  
  async function savePrintNotes() {
    const newNotes = textarea.value.trim();
    await api(`/prints/${printId}`, { method: 'PATCH', body: { notes: newNotes } });
    const ticket = await api(`/tickets/${activeTicketId}`);
    renderDetail(ticket);
  }
  
  textarea.addEventListener('blur', savePrintNotes);
  textarea.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      savePrintNotes();
    }
  });
}

function editTicketNotes(event, ticketId) {
  event.stopPropagation();
  const section = document.querySelector(`#ticket-board-card-${ticketId} .ticket-notes-section`);
  if (!section) return;
  
  const currentNotes = section.textContent.trim();
  const isEmpty = section.querySelector('.ticket-notes-empty') !== null;
  const notesText = isEmpty ? '' : currentNotes;
  
  section.innerHTML = `
    <textarea class="ticket-notes-textarea" id="ticket-notes-textarea-${ticketId}" autofocus>${esc(notesText)}</textarea>
  `;
  
  const textarea = document.getElementById(`ticket-notes-textarea-${ticketId}`);
  textarea.focus();
  textarea.select();
  
  async function saveTicketNotes() {
    const newNotes = textarea.value.trim();
    await api(`/tickets/${ticketId}`, { method: 'PATCH', body: { notes: newNotes } });
    await loadTickets();
    if (activeTicketId === ticketId) {
      const t = await api(`/tickets/${ticketId}`);
      renderDetail(t);
    }
  }
  
  textarea.addEventListener('blur', saveTicketNotes);
  textarea.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      saveTicketNotes();
    }
  });
}

function editDetailTicketNotes(event, ticketId) {
  event.stopPropagation();
  const block = document.querySelector('#detailPane .notes-block');
  if (!block) return;
  
  const currentNotes = block.textContent.trim();
  const isEmpty = block.classList.contains('notes-block-empty');
  const notesText = isEmpty ? '' : currentNotes;
  
  block.innerHTML = `
    <textarea class="detail-notes-textarea" id="detail-notes-textarea-${ticketId}" autofocus>${esc(notesText)}</textarea>
  `;
  
  const textarea = document.getElementById(`detail-notes-textarea-${ticketId}`);
  textarea.focus();
  textarea.select();
  
  async function saveDetailTicketNotes() {
    const newNotes = textarea.value.trim();
    await api(`/tickets/${ticketId}`, { method: 'PATCH', body: { notes: newNotes } });
    const t = await api(`/tickets/${ticketId}`);
    renderDetail(t);
    await loadTickets();
  }
  
  textarea.addEventListener('blur', saveDetailTicketNotes);
  textarea.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      saveDetailTicketNotes();
    }
  });
}

async function scanTicketForUpdates(ticketId) {
  toast('Scanning for print updates…');
  try {
    const res = await api(`/tickets/${ticketId}/scan-for-updates`, { method: 'POST' });
    const { summary, ticket } = res;
    
    if (summary.added.length === 0 && summary.updated.length === 0 && summary.removed.length === 0) {
      toast('No changes found');
    } else {
      const msg = [
        summary.added.length > 0 && `${summary.added.length} new`,
        summary.updated.length > 0 && `${summary.updated.length} updated`,
        summary.removed.length > 0 && `${summary.removed.length} removed`,
      ].filter(Boolean).join(', ');
      toast(`Scan complete: ${msg}`);
    }
    
    if (summary.errors && summary.errors.length > 0) {
      console.warn('Scan errors:', summary.errors);
    }
    
    renderDetail(ticket);
    await loadStats();
    await loadTickets();
  } catch (err) {
    toast('Scan failed: ' + err.message, 'error');
  }
}

// ============================================================
// Modals
// ============================================================
function closeModal() {
  document.getElementById('modalContainer').innerHTML = '';
}

function showModal(html) {
  const c = document.getElementById('modalContainer');
  c.innerHTML = `<div class="modal-overlay" onclick="if(event.target===this)closeModal()">${html}</div>`;
}

function openNewTicketModal() {
  showModal(`
    <div class="modal">
      <div class="modal-header">
        <div class="modal-title">New Ticket</div>
        <button class="btn btn-ghost btn-sm" onclick="closeModal()">✕</button>
      </div>
      <div class="modal-body">
        <div class="form-group">
          <label class="form-label">Title *</label>
          <input class="form-input" id="nt-title" placeholder="e.g. Robotics Club — Arm Parts" autofocus>
        </div>
        <div class="form-group">
          <label class="form-label">Requester</label>
          <input class="form-input" id="nt-req" placeholder="Name or team">
        </div>
        <div class="form-group">
          <label class="form-label">Notes</label>
          <textarea class="form-textarea" id="nt-notes" placeholder="Any special instructions…"></textarea>
        </div>
        <div class="form-footer">
          <button class="btn" onclick="closeModal()">Cancel</button>
          <button class="btn btn-primary" onclick="submitNewTicket()">Create Ticket</button>
        </div>
      </div>
    </div>
  `);
  document.getElementById('nt-title').focus();
}

async function submitNewTicket() {
  const title = document.getElementById('nt-title').value.trim();
  if (!title) { toast('Title is required', 'error'); return; }
  const ticket = await api('/tickets', {
    method: 'POST',
    body: {
      title,
      requester: document.getElementById('nt-req').value.trim(),
      notes: document.getElementById('nt-notes').value.trim(),
    }
  });
  closeModal();
  await loadTickets();
  selectTicket(ticket.id);
  toast('Ticket created');
}

async function openEditTicketModal(id) {
  const t = await api(`/tickets/${id}`);
  showModal(`
    <div class="modal">
      <div class="modal-header">
        <div class="modal-title">Edit Ticket #${String(id).padStart(4,'0')}</div>
        <button class="btn btn-ghost btn-sm" onclick="closeModal()">✕</button>
      </div>
      <div class="modal-body">
        <div class="form-group">
          <label class="form-label">Title *</label>
          <input class="form-input" id="et-title" value="${esc(t.title)}">
        </div>
        <div class="form-group">
          <label class="form-label">Requester</label>
          <input class="form-input" id="et-req" value="${esc(t.requester || '')}">
        </div>
        <div class="form-group">
          <label class="form-label">Notes</label>
          <textarea class="form-textarea" id="et-notes">${esc(t.notes || '')}</textarea>
        </div>
        <div class="form-footer">
          <button class="btn" onclick="closeModal()">Cancel</button>
          <button class="btn btn-primary" onclick="submitEditTicket(${id})">Save Changes</button>
        </div>
      </div>
    </div>
  `);
}

async function submitEditTicket(id) {
  const title = document.getElementById('et-title').value.trim();
  if (!title) { toast('Title is required', 'error'); return; }
  const ticket = await api(`/tickets/${id}`, {
    method: 'PATCH',
    body: {
      title,
      requester: document.getElementById('et-req').value.trim(),
      notes: document.getElementById('et-notes').value.trim(),
    }
  });
  closeModal();
  await loadTickets();
  renderDetail(ticket);
  toast('Ticket updated');
}

async function openAddPrintsModal(ticketId) {
  stlFiles = await api('/stl-files');

  const ticket = await api(`/tickets/${ticketId}`);
  const attached = new Set(ticket.prints.map(p => p.filename));
  const available = stlFiles.filter(f => !attached.has(f.filename));
  let selected = new Set();

  function fileRowHtml(f) {
    const sel = selected.has(f.filename);
    return `
      <div class="stl-file-row ${sel ? 'selected' : ''}" onclick="toggleStlFile('${f.filename}')">
        <div class="stl-file-check">${sel ? '✓' : ''}</div>
        <div class="stl-file-name">${esc(f.filename)}</div>
        <div class="stl-file-size">${fmtBytes(f.size_bytes)}</div>
      </div>
    `;
  }

  function renderPicker() {
    const el = document.getElementById('stl-picker');
    if (!available.length) {
      el.innerHTML = `<div class="stl-picker-empty">No new STL files found in stl_files/<br><span style="font-size:10px;color:var(--text3)">Drop .stl files into the stl_files/ directory, then refresh</span></div>`;
      return;
    }
    el.innerHTML = available.map(fileRowHtml).join('');
  }

  window.toggleStlFile = function(name) {
    if (selected.has(name)) selected.delete(name);
    else selected.add(name);
    renderPicker();
  };

  showModal(`
    <div class="modal">
      <div class="modal-header">
        <div class="modal-title">Add STL Files</div>
        <button class="btn btn-ghost btn-sm" onclick="closeModal()">✕</button>
      </div>
      <div class="modal-body">
        <p style="font-size:12px;color:var(--text3);margin-bottom:12px">
          Showing files in <code style="background:var(--surface3);padding:2px 6px;border-radius:3px;font-size:11px">stl_files/</code> not yet attached to this ticket.
        </p>
        <div class="stl-picker" id="stl-picker"></div>
        <div class="form-footer">
          <button class="btn" onclick="closeModal()">Cancel</button>
          <button class="btn btn-primary" onclick="submitAddPrints(${ticketId})">Add Selected</button>
        </div>
      </div>
    </div>
  `);

  renderPicker();

  window.submitAddPrints = async function(tid) {
    if (!selected.size) { toast('Select at least one file', 'error'); return; }
    toast(`Adding ${selected.size} file(s)… analyzing STLs`);
    closeModal();
    for (const filename of selected) {
      await api(`/tickets/${tid}/prints`, { method: 'POST', body: { filename } });
    }
    const ticket = await api(`/tickets/${tid}`);
    renderDetail(ticket);
    await loadTickets();
    toast(`Added ${selected.size} file(s)`);
  };
}

// ============================================================
// Helpers
// ============================================================
function badgeClass(status) {
  const map = {
    'received': 'badge badge-received',
    'awaiting_input': 'badge badge-awaiting_input',
    'in_process': 'badge badge-in_progress',
    'complete': 'badge badge-done',
    'closed': 'badge badge-done',
    'delivered': 'badge badge-done',
    'print-to_do': 'badge badge-todo',
    'print-awaiting_input': 'badge badge-awaiting_input',
    'print-printing': 'badge badge-in_progress',
    'print-complete': 'badge badge-printed',
  };
  return map[status] || 'badge badge-todo';
}

function statusLabel(s) {
  return {
    received: 'Received',
    awaiting_input: 'Awaiting Filament',
    in_process: 'In Progress',
    complete: 'Complete',
    closed: 'Closed',
    delivered: 'Closed',
    todo: 'Queued',
    done: 'Complete',
  }[s] || s;
}

function printStatusLabel(s) {
  return {
    to_do: 'To Do',
    awaiting_input: 'Awaiting Input',
    queued: 'Queued',
    printing: 'Printing',
    complete: 'Complete',
    todo: 'Queued',
    in_progress: 'Printing',
    printed: 'Complete',
  }[s] || s;
}

function formatTime(mins) {
  if (!mins) return '—';
  const h = Math.floor(mins / 60);
  const m = Math.round(mins % 60);
  if (h > 0) return `${h}h ${m}m`;
  return `${m}m`;
}

function fmtDate(iso) {
  if (!iso) return '';
  return new Date(iso).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
}

function fmtBytes(b) {
  if (b < 1024) return b + ' B';
  if (b < 1024*1024) return (b/1024).toFixed(0) + ' KB';
  return (b/1024/1024).toFixed(1) + ' MB';
}

function esc(str) {
  return String(str || '')
    .replace(/&/g,'&amp;')
    .replace(/</g,'&lt;')
    .replace(/>/g,'&gt;')
    .replace(/"/g,'&quot;');
}

// ============================================================
// Import from directory
// ============================================================
async function rescanDirectory() {
  const btn = document.getElementById('rescanBtn');
  const original = btn.innerHTML;
  btn.disabled = true;
  btn.innerHTML = '⏳ Scanning for new tickets…';

  showModal(`
    <div class="modal">
      <div class="modal-header">
        <div class="modal-title">Scanning for New Tickets</div>
      </div>
      <div class="modal-body">
        <div id="importProgress">Scanning for new tickets...</div>
        <div id="importFiles" style="margin-top: 16px;"></div>
      </div>
    </div>
  `);

  const progressDiv = document.getElementById('importProgress');
  const filesDiv = document.getElementById('importFiles');
  let currentTicketId = null;
  let summary = null;
  const importedByTicket = {};
  const ticketTitles = {};

  function renderImportedSummary() {
    const ticketIds = Object.keys(importedByTicket);
    if (!ticketIds.length) {
      filesDiv.innerHTML = '<div style="font-size: 12px; color: var(--text3);">No new prints were imported.</div>';
      return;
    }

    filesDiv.innerHTML = ticketIds.map(ticketId => {
      const ticket = importedByTicket[ticketId];
      const title = ticketTitles[ticketId] || `Ticket #${ticketId}`;
      return `
        <div style="margin-bottom: 12px;">
          <div style="font-size: 12px; font-weight: 600; margin-bottom: 4px;">${esc(title)} (${ticketId})</div>
          <div style="font-size: 11px; color: var(--text3);">Imported prints:</div>
          <ul style="margin: 6px 0 0 16px; padding: 0; list-style: disc; color: var(--text);">
            ${ticket.files.map(f => `<li>${esc(f)}</li>`).join('')}
          </ul>
        </div>
      `;
    }).join('');
  }

  try {
    const res = await fetch('/api/import-from-directory', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    });

    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
    if (!res.body) throw new Error('No response body from import endpoint');

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split('\n');
      buffer = lines.pop();
      for (const line of lines) {
        if (!line.trim()) continue;
        const msg = JSON.parse(line);
        if (msg.type === 'start') {
          progressDiv.innerHTML = esc(msg.message);
          continue;
        }
        if (msg.type === 'ticket') {
          currentTicketId = msg.ticket_id;
          progressDiv.innerHTML = `Importing ticket <strong>#${msg.ticket_id}</strong>...`;
          continue;
        }
        if (msg.type === 'file') {
          progressDiv.innerHTML = `Importing ticket <strong>#${msg.ticket_id}</strong>...<br>Processing <strong>${esc(msg.filename)}</strong>`;
          if (msg.status === 'completed') {
            importedByTicket[msg.ticket_id] = importedByTicket[msg.ticket_id] || { files: [] };
            importedByTicket[msg.ticket_id].files.push(msg.filename);
          }
          continue;
        }
        if (msg.type === 'summary') {
          summary = msg.summary;
          if (summary.tickets) {
            summary.tickets.forEach(t => { ticketTitles[t.id] = t.title; });
          }
        }
      }
    }

    if (buffer.trim()) {
      const msg = JSON.parse(buffer);
      if (msg.type === 'summary') {
        summary = msg.summary;
        if (summary.tickets) {
          summary.tickets.forEach(t => { ticketTitles[t.id] = t.title; });
        }
      }
    }

    progressDiv.innerHTML = 'Import complete!';
    renderImportedSummary();

    if (summary) {
      if (summary.created_tickets || summary.updated_tickets || summary.added_prints) {
        const msg = [
          summary.created_tickets > 0 && `${summary.created_tickets} new ticket(s)`,
          summary.updated_tickets > 0 && `${summary.updated_tickets} updated`,
          summary.added_prints > 0 && `${summary.added_prints} print(s) added`,
        ].filter(Boolean).join(', ');
        toast(`✓ Import complete: ${msg}`, 'success');
        await loadTickets();
      } else {
        toast('No new tickets or prints found', 'info');
      }
      if (summary.errors && summary.errors.length > 0) {
        toast(`⚠ ${summary.errors.length} error(s) during import`, 'warning');
        console.log('Import errors:', summary.errors);
      }
    }
  } catch (err) {
    progressDiv.innerHTML = 'Import failed!';
    toast('Failed to scan directory: ' + err.message, 'error');
    console.error(err);
  } finally {
    btn.disabled = false;
    btn.innerHTML = original;
  }
}

// ============================================================
// Keyboard shortcuts
// ============================================================
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') closeModal();
  if ((e.metaKey || e.ctrlKey) && e.key === 'n') {
    e.preventDefault();
    openNewTicketModal();
  }
});

// ============================================================
// Init
// ============================================================
loadTickets();
