/** Realistic 51-order snapshot for local preview. Production builds do not load this. */

export const sampleElevated = {
  connected: false,
  reason: 'Preview. Not a live Elevated Doors pull.',
  panels: [
    { id: 'today', title: 'Today', endpoint: '', auth: '', items: [], summary: '1 on the board', error: null },
    { id: 'upcoming', title: 'Upcoming', endpoint: '', auth: '', items: [], summary: '4 booked ahead', error: null },
    { id: 'quotes', title: 'Open quotes', endpoint: '', auth: '', items: [], summary: '2 open', error: null },
    { id: 'invoices', title: 'Unpaid invoices', endpoint: '', auth: '', items: [], summary: '1 unpaid', error: null },
  ],
  newDoor: {
    visits: {
      today: [{ customer: 'Preview — Hat', town: 'Medicine Hat', time: '10:30', status: 'scheduled' }],
      upcoming: [{ customer: 'Preview — Redcliff', town: 'Redcliff', time: 'Thu 14:00', status: 'scheduled' }],
      todayCount: 1,
      upcomingCount: 1,
    },
    pipeline: {
      openCount: 4,
      openValueCents: 1860000,
      open: [{ customer: 'Preview — Dunmore', valueCents: 420000, ageDays: 6, status: 'shared' }],
      followUpCount: 2,
      followUp: [{ customer: 'Preview — Dunmore', valueCents: 420000, ageDays: 6, status: 'shared' }],
      followUpDatesTracked: false,
      wonThisMonth: { count: 2, valueCents: 910000 },
    },
    marketing: {
      leadsBySource: {
        week: [{ source: 'widget', count: 3 }],
        month: [{ source: 'widget', count: 8 }, { source: 'office', count: 2 }],
      },
      funnel: { leads: 8, siteVisits: 5, quotes: 4, won: 2, note: 'Door-sale status counts. Not a linked conversion.' },
      adSpend: { spendCents: 0, leads: 0, costPerLeadCents: null, channels: [] },
      gaps: [
        'Google Business, Meta ads, and the website form are not tracked on a new-door lead.',
        'Follow-up dates are not tracked yet.',
        'A lead, a site visit, a quote, and a win are not stored as one path.',
      ],
    },
  },
}


const CUSTOMERS = [
  'Prairie Door Co',
  'North Hill Garage',
  'Jayco',
  'Redcliff Homes',
  'South Hill Doors',
  'Medicine Hat Overhead',
  'Brooks Builders',
  'Taber Doors',
]

function iso(offset) {
  const day = new Date(Date.UTC(2026, 5, 1 + offset))
  return day.toISOString().slice(0, 10)
}

function base(number, offset) {
  return {
    id: `${number}|`,
    sales_order: number,
    sales_order_id: `id-${number}`,
    order_date: iso(offset),
    customer_name: CUSTOMERS[offset % CUSTOMERS.length],
    customer_number: `C${1000 + offset}`,
    customer_po: `JOB-${1400 + offset}`,
    purchase_order: null,
    purchase_order_id: null,
    vendor_name: '',
    vendor_number: '',
    po_status: '',
    po_sent: false,
    po_sent_on: null,
    po_sent_source: null,
    vendor_ack: '',
    vendor_ack_source: null,
    shipped_status: 'Not shipped',
    packing_slip: 'Not shipped',
    packing_slip_in: false,
    received_status: '—',
    requested_date: iso(offset + 21),
    promised_date: iso(offset + 28),
    amount: 900 + (offset % 17) * 175,
    colour: 'red',
    badges: ['No purchase order'],
    stock: 'none',
    note: '',
    upwardor: false,
    credit: false,
  }
}

function sentPo(row, po, vendor, vendorNo, sentOn) {
  return {
    ...row,
    id: `${row.sales_order}|${po}`,
    purchase_order: po,
    vendor_name: vendor,
    vendor_number: vendorNo,
    po_status: 'Open',
    po_sent: true,
    po_sent_on: sentOn,
    po_sent_source: 'bc_order_date',
    received_status: 'Not received',
    colour: 'blue',
    badges: ['PO sent'],
    upwardor: vendorNo === 'UPW',
  }
}

export function buildSampleBoard() {
  const rows = []
  let offset = 0
  for (let n = 1374; n <= 1424; n += 1) {
    const number = `SO-${String(n).padStart(6, '0')}`
    const row = base(number, offset)
    offset += 1
    if (number === 'SO-001374') {
      row.shipped_status = 'No lines'
      row.packing_slip = 'No lines'
      row.customer_name = 'Prairie Door Co'
      row.customer_po = 'HOLD-1374'
      row.amount = 0
    } else if (number === 'SO-001417') {
      row.customer_name = 'Redcliff Homes'
      row.customer_po = 'CM-1417'
      row.amount = -80
      row.credit = true
      row.badges = ['No purchase order', 'Credit']
      row.shipped_status = 'Not shipped'
      row.note = ''
    } else if (['SO-001375', 'SO-001381', 'SO-001407', 'SO-001416', 'SO-001424'].includes(number)) {
      row.colour = 'green'
      row.stock = 'full'
      row.badges = ['All from stock']
      row.note = 'Pulled from stock.'
      row.shipped_status = 'Not shipped'
    } else if (number === 'SO-001410') {
      row.customer_name = 'Jayco'
      row.customer_po = 'JAY-8841'
      row.stock = 'partial'
      row.note = 'All in stock except the tracks'
      row.colour = 'red'
      row.badges = ['Part from stock', 'No purchase order']
      row.amount = 2460
    } else if (number === 'SO-001421' || number === 'SO-001422') {
      const named = number === 'SO-001421' ? 'North Hill Garage' : 'South Hill Doors'
      Object.assign(row, sentPo(row, 'PO-001136', 'Upwardor', 'UPW', '2026-10-02'), {
        customer_name: named,
        vendor_ack: number === 'SO-001421' ? 'S-ORD117342' : 'SO-888714 / SO-888715',
        vendor_ack_on: number === 'SO-001421' ? '2026-12-14' : '2026-12-04',
        vendor_ack_source: 'audit',
      })
    } else if (number === 'SO-001400') {
      rows.push(sentPo({ ...row, customer_name: 'Brooks Builders' }, 'PO-001400', 'Upwardor', 'UPW', '2026-09-12'))
      rows.push({
        ...row,
        id: 'SO-001400|PO-001401',
        customer_name: 'Brooks Builders',
        purchase_order: 'PO-001401',
        vendor_name: 'Elton',
        vendor_number: 'ELT',
        po_status: 'Draft',
        po_sent: false,
        received_status: 'Not received',
        colour: 'red',
        badges: ['Not sent'],
        status_label: 'Not sent',
      })
      continue
    } else if (number === 'SO-001390') {
      Object.assign(row, {
        purchase_order: 'PO-001390',
        vendor_name: 'Upwardor',
        vendor_number: 'UPW',
        po_status: 'Draft',
        received_status: 'Not received',
        colour: 'red',
        badges: ['Not sent'],
        status_label: 'Not sent',
        upwardor: true,
      })
    } else if (number === 'SO-001395') {
      Object.assign(row, sentPo(row, 'PO-001395', 'Upwardor', 'UPW', '2026-09-20'), {
        colour: 'purple',
        badges: ['Upwardor shipped'],
        packing_slip_in: true,
        packing_slip: 'Packing slip in · Not shipped',
        vendor_ack: 'Acknowledged by Cardinal · 201042',
        vendor_ack_on: '',
        vendor_ack_source: 'staff',
      })
    } else if (number === 'SO-001405') {
      Object.assign(row, sentPo(row, 'PO-001405', 'Upwardor', 'UPW', '2026-08-18'), {
        colour: 'green',
        badges: ['Received'],
        received_status: 'Received',
        shipped_status: 'Partial',
        packing_slip: 'Partial',
      })
    } else if (offset % 4 === 0) {
      Object.assign(row, {
        purchase_order: `PO-${String(1000 + n).padStart(6, '0')}`,
        vendor_name: 'Upwardor',
        vendor_number: 'UPW',
        po_status: 'Draft',
        received_status: 'Not received',
        colour: 'red',
        badges: ['Not sent'],
        status_label: 'Not sent',
        upwardor: true,
      })
    } else if (offset % 4 === 1) {
      // left red: no purchase order
    } else {
      const po = `PO-${String(1100 + n).padStart(6, '0')}`
      Object.assign(row, sentPo(row, po, offset % 3 === 0 ? 'Elton' : 'Upwardor', offset % 3 === 0 ? 'ELT' : 'UPW', row.order_date))
    }
    rows.push(row)
  }

  for (let i = 0; i < rows.length; i += 1) rows[i] = decorate(rows[i])
  const overdue = rows.find((row) => row.colour === 'blue' && !row.vendor_ack && row.purchase_order)
  if (overdue) {
    overdue.ack_overdue = true
    overdue.ack_overdue_days = 6
    overdue.ack_reminder_on = '2026-12-13'
    overdue.communications = [{
      message_id: 'sample-1',
      so_number: overdue.sales_order,
      direction: 'outbound',
      occurred_at: '2026-12-13',
      subject: 'Acknowledgement needed',
      kind: 'reminder',
      snippet: 'Could you please send the acknowledgement',
      web_link: '',
      attachment_names: [],
      attachments: [],
    }]
  }

  rows.sort((a, b) => {
    const band = (item) => (item.status_label === 'No PO' || item.status_label === 'Not sent' ? 0 : item.status_label === 'Sent' ? 1 : item.status_label === 'Shipped' ? 2 : 3)
    return (
      band(a) - band(b)
      || (a.order_date || '').localeCompare(b.order_date || '')
      || a.sales_order.localeCompare(b.sales_order)
      || (a.purchase_order || '').localeCompare(b.purchase_order || '')
    )
  })

  const counts = { red: 0, blue: 0, purple: 0, green: 0 }
  rows.forEach((row) => { counts[row.colour] = (counts[row.colour] || 0) + 1 })
  const seen = new Set()
  let amount = 0
  rows.forEach((row) => {
    if (seen.has(row.sales_order)) return
    seen.add(row.sales_order)
    amount += row.amount || 0
  })

  return {
    generated_at: new Date().toISOString(),
    sales_order_count: 51,
    row_count: rows.length,
    unique_sales_orders: seen.size,
    sales_orders_missing: [],
    counts_match: seen.size === 51,
    colour_counts: counts,
    sales_order_amount_total: Math.round(amount * 100) / 100,
    linking_note: 'One purchase order can cover several sales orders. PO-001136 is on both SO-001421 and SO-001422.',
    warnings: [
      { code: 'never_sent', sales_order: 'SO-001400', purchase_order: 'PO-001401', message: 'PO-001401 exists and has not been sent' },
      { code: 'ambiguous_po', sales_order: '', purchase_order: 'PO-001136', message: 'PO-001136 is linked to 2 sales orders' },
    ],
    scorecard: [
      { vendor: 'Upwardor', ack_count: 4, ack_days_median: 2, ack_target_days: 3, late_acks: 1, ship_count: 1, ship_days_median: 18, ship_target_days: 21, late_ships: 0 },
      { vendor: 'Elton', ack_count: 2, ack_days_median: 1, ack_target_days: 3, late_acks: 0, ship_count: 0, ship_days_median: null, ship_target_days: null, late_ships: 0 },
    ],
    ship_schedule: [
      { sales_order: 'SO-001421', purchase_order: 'PO-001136', vendor_name: 'Upwardor', promised_ship_on: '2027-01-04', promised_ship_source: 'ack_plus_3_weeks' },
      { sales_order: 'SO-001422', purchase_order: 'PO-001136', vendor_name: 'Nice', promised_ship_on: '2026-12-18', promised_ship_source: 'vendor' },
    ],
    packing_slip_draft: {
      status: 'draft',
      sent: false,
      subject: 'Friday packing slips',
      body: 'PO-001059  SO-001410  Jayco',
      line_count: 1,
    },
    ship_notices: [
      {
        status: 'draft',
        sent: false,
        sales_order: 'SO-001410',
        customer_name: 'Jayco',
        purchase_order: 'PO-001059',
        subject: 'Your order SO-001410 has shipped',
        body: 'Hello Jayco,\n\nYour order SO-001410 has shipped (purchase order PO-001059).\n',
      },
    ],
    drift: {
      snapshot: true,
      mismatch_count: 1,
      mismatches: [
        { sales_order: 'SO-001390', purchase_order: 'PO-001390', kind: 'colour', excel_colour: 'blue', board_colour: 'red' },
      ],
    },
    sent_note: 'The send date is the purchase order date when Business Central status is Open. A 9 December batch email is not shown as the send date.',
    legend: [
      { colour: 'red', label: 'No PO or not sent', detail: 'Nothing is ordered, or the purchase order has not been sent.' },
      { colour: 'blue', label: 'PO sent', detail: 'Released, or the vendor has acknowledged it.' },
      { colour: 'purple', label: 'Upwardor shipped', detail: 'Upwardor has shipped and the packing slip is in.' },
      { colour: 'green', label: 'Stock or received', detail: 'All from stock, or the purchase order is received.' },
    ],
    cache: { hit: false, ttl_seconds: 180, age_seconds: 0, stale: false },
    sync: {
      last_success_at: new Date().toISOString(),
      last_status: 'success',
      last_error: null,
      age_minutes: 2,
      stale: false,
      stale_after_minutes: 30,
      mail: {
        status: 'skipped',
        detail: 'GRAPH_TENANT_ID, GRAPH_CLIENT_ID, and GRAPH_CLIENT_SECRET, with application permission Mail.Read on joey@opendc.ca. The sync reads Sent Items and Inbox only.',
      },
    },
    read_only_business_central: true,
    source: 'portal',
    rows,
  }
}

export function applyStock(board, soNumber, stock, note) {
  const rows = board.rows.map((row) => {
    if (row.sales_order !== soNumber) return row
    return recolour({ ...row, stock, note })
  })
  return recount({ ...board, rows: sortRows(rows) })
}

function decorate(row) {
  const names = new Set(row.badges || [])
  let label = 'No PO'
  if (names.has('Received')) label = 'Received'
  else if (row.colour === 'green') label = 'Stock'
  else if (row.colour === 'purple') label = 'Shipped'
  else if (row.colour === 'blue') label = 'Sent'
  else if (names.has('Not sent') || names.has('PO not sent') || row.colour === 'unsent') label = 'Not sent'
  const colour = row.colour === 'unsent' ? 'red' : row.colour
  const poDate = row.purchase_order ? (row.po_date || row.po_sent_on || row.order_date) : null
  return {
    ...row,
    colour,
    status_label: label,
    po_date: poDate,
    expected_on: row.expected_on || (row.purchase_order ? row.requested_date : null),
    vendor_ack_on: row.vendor_ack_on != null ? (row.vendor_ack_on || null) : (row.vendor_ack ? row.order_date : null),
    ack_overdue: row.ack_overdue || false,
    ack_overdue_days: row.ack_overdue_days || null,
    ack_reminder_on: row.ack_reminder_on || null,
    communications: row.communications || [],
    work_description: row.work_description || row.vendor_ack || '',
  }
}

function recolour(row) {
  const badges = []
  if (row.stock === 'partial') badges.push('Part from stock')
  const credit = row.credit ? ['Credit'] : []
  if (row.stock === 'full') {
    const extra = row.purchase_order && !row.po_sent && row.received_status !== 'Received' ? ['PO not sent'] : []
    return decorate({ ...row, colour: 'green', badges: ['All from stock', ...extra, ...credit] })
  }
  if (row.purchase_order && row.received_status === 'Received') {
    return decorate({ ...row, colour: 'green', badges: [...badges, 'Received', ...credit] })
  }
  if (row.purchase_order && row.po_sent && row.upwardor && row.packing_slip_in) {
    return decorate({ ...row, colour: 'purple', badges: [...badges, 'Upwardor shipped', ...credit] })
  }
  if (row.purchase_order && row.po_sent) {
    return decorate({ ...row, colour: 'blue', badges: [...badges, 'PO sent', ...credit] })
  }
  if (row.purchase_order) {
    return decorate({ ...row, colour: 'red', badges: [...badges, 'Not sent', ...credit] })
  }
    return decorate({ ...row, colour: 'red', badges: [...badges, 'No purchase order', ...credit] })
}

function sortRows(rows) {
  return [...rows].sort((a, b) => {
    const band = (item) => (item.status_label === 'No PO' || item.status_label === 'Not sent' ? 0 : item.status_label === 'Sent' ? 1 : item.status_label === 'Shipped' ? 2 : 3)
    return (
      band(a) - band(b)
      || (a.order_date || '').localeCompare(b.order_date || '')
      || a.sales_order.localeCompare(b.sales_order)
      || (a.purchase_order || '').localeCompare(b.purchase_order || '')
    )
  })
}

function recount(board) {
  const counts = { red: 0, blue: 0, purple: 0, green: 0 }
  const seen = new Set()
  board.rows.forEach((row) => {
    counts[row.colour] = (counts[row.colour] || 0) + 1
    seen.add(row.sales_order)
  })
  return {
    ...board,
    colour_counts: counts,
    row_count: board.rows.length,
    unique_sales_orders: seen.size,
    counts_match: seen.size === board.sales_order_count && (board.sales_orders_missing || []).length === 0,
  }
}
