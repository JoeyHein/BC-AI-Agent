import axios from 'axios';

const API_BASE_URL = import.meta.env.VITE_API_URL || '';

const apiClient = axios.create({
  baseURL: API_BASE_URL,
  headers: {
    'Content-Type': 'application/json',
  },
});

// Add request interceptor to include auth token
apiClient.interceptors.request.use(
  (config) => {
    const token = localStorage.getItem('authToken');
    if (token) {
      config.headers.Authorization = `Bearer ${token}`;
    }
    return config;
  },
  (error) => Promise.reject(error)
);

// Quotes API
export const quotesApi = {
  // Get pending reviews
  getPendingReviews: (params = {}) =>
    apiClient.get('/api/quotes/pending-review', { params }),

  // Get all quotes (including approved, rejected, etc.)
  getAllQuotes: (params = {}) =>
    apiClient.get('/api/quotes/pending-review', { params: { ...params, status: 'all' } }),

  // Get specific quote
  getQuote: (quoteId) =>
    apiClient.get(`/api/quotes/${quoteId}`),

  getCustomerApprovals: (params = {}) =>
    apiClient.get('/api/quotes/customer-approvals', { params }),

  convertCustomerApproval: (approvalId, bcQuoteNumber) =>
    apiClient.post(`/api/quotes/customer-approvals/${approvalId}/convert`, {
      bc_quote_number: bcQuoteNumber || null,
    }),

  dismissCustomerApproval: (approvalId) =>
    apiClient.post(`/api/quotes/customer-approvals/${approvalId}/dismiss`),

  getQuotePoIntakes: () =>
    apiClient.get('/api/quotes/quote-po-intakes'),

  acceptQuotePo: (intakeId, bcQuoteNumber) =>
    apiClient.post(`/api/quotes/quote-po-intakes/${intakeId}/accept`, {
      bc_quote_number: bcQuoteNumber || null,
    }),

  dismissQuotePo: (intakeId) =>
    apiClient.post(`/api/quotes/quote-po-intakes/${intakeId}/dismiss`),

  // Approve quote
  approveQuote: (quoteId, { notes = '', bc_customer_id = null, create_in_bc = false } = {}) =>
    apiClient.post(`/api/quotes/${quoteId}/approve`, {
      notes,
      bc_customer_id,
      create_in_bc
    }),

  // Reject quote
  rejectQuote: (quoteId, reason) =>
    apiClient.post(`/api/quotes/${quoteId}/reject`, { reason }),

  // Create quote in Business Central
  createBCQuote: (quoteRequestId) =>
    apiClient.post('/api/quotes/create-bc-quote', {
      quote_request_id: quoteRequestId
    }),

  // Get quote statistics
  getQuoteStats: () =>
    apiClient.get('/api/quotes/stats/summary'),

  // Get learning progress stats
  getLearningProgress: () =>
    apiClient.get('/api/quotes/stats/learning-progress'),
};

// Analytics API
export const analyticsApi = {
  // Dashboard summary
  getDashboardSummary: () =>
    apiClient.get('/api/analytics/dashboard/summary'),

  // Item frequency analysis
  getItemFrequency: () =>
    apiClient.get('/api/analytics/items/frequency'),

  // Item affinity (frequently bought together)
  getItemAffinity: (minSupport = 2) =>
    apiClient.get('/api/analytics/items/affinity', { params: { min_support: minSupport } }),

  // Customer preferences
  getCustomerPreferences: () =>
    apiClient.get('/api/analytics/customers/preferences'),

  // Customer recommendations
  getCustomerRecommendations: (customerNumber) =>
    apiClient.get(`/api/analytics/customers/${customerNumber}/recommendations`),

  // Pricing trends
  getPricingTrends: () =>
    apiClient.get('/api/analytics/pricing/trends'),

  // Demand forecast
  getDemandForecast: (lookbackDays = 90) =>
    apiClient.get('/api/analytics/demand/forecast', { params: { lookback_days: lookbackDays } }),

  // Full report
  getFullReport: () =>
    apiClient.get('/api/analytics/report/full'),
};

// Email Feedback API (for categorization learning)
export const emailFeedbackApi = {
  // Mark email as not a quote request
  markAsNotQuote: (emailId) =>
    apiClient.post(`/api/email-feedback/${emailId}/mark-not-quote`),

  // Provide specific category feedback
  provideFeedback: (emailId, correctCategory, comment = null) =>
    apiClient.post(`/api/email-feedback/${emailId}`, {
      correct_category: correctCategory,
      comment
    }),

  // Get categorization statistics
  getCategorizationStats: () =>
    apiClient.get('/api/email-feedback/stats'),
};

// Door Configurator API
export const doorConfigApi = {
  // Get full configuration options
  getFullConfig: () =>
    apiClient.get('/api/door-config/full-config'),

  // Get door types
  getDoorTypes: () =>
    apiClient.get('/api/door-config/types'),

  // Get door series for a type
  getDoorSeries: (doorType) =>
    apiClient.get(`/api/door-config/series/${doorType}`),

  // Get colors for a series
  getColors: (seriesId) =>
    apiClient.get(`/api/door-config/colors/${seriesId}`),

  // Get panel designs for a series
  getPanelDesigns: (seriesId) =>
    apiClient.get(`/api/door-config/panel-designs/${seriesId}`),

  // Get window inserts
  getWindowInserts: () =>
    apiClient.get('/api/door-config/window-inserts'),

  // Get glazing options
  getGlazingOptions: (doorType) =>
    apiClient.get(`/api/door-config/glazing-options/${doorType}`),

  // Get track options
  getTrackOptions: () =>
    apiClient.get('/api/door-config/track-options'),

  // Get hardware options
  getHardwareOptions: () =>
    apiClient.get('/api/door-config/hardware-options'),

  // Get operator options
  getOperatorOptions: (doorType) =>
    apiClient.get(`/api/door-config/operator-options/${doorType}`),

  // Get dimension constraints
  getDimensionConstraints: (seriesId) =>
    apiClient.get(`/api/door-config/dimension-constraints/${seriesId}`),

  // Validate configuration
  validateConfig: (config) =>
    apiClient.post('/api/door-config/validate', config),

  // Calculate panels
  calculatePanels: (doorHeight) =>
    apiClient.post('/api/door-config/calculate-panels', null, { params: { door_height: doorHeight } }),

  // Calculate struts
  calculateStruts: (doorWidth, doorHeight, window = 'no') =>
    apiClient.post('/api/door-config/calculate-struts', null, {
      params: { door_width: doorWidth, door_height: doorHeight, window }
    }),

  // Generate quote
  generateQuote: (request) =>
    apiClient.post('/api/door-config/generate-quote', request),

  // Pull an existing BC quote back into the configurator for editing
  loadQuote: (quoteNumber) =>
    apiClient.get(`/api/door-config/load-quote/${encodeURIComponent(quoteNumber)}`),

  // Get part numbers for a single door configuration
  getPartNumbers: (config) =>
    apiClient.post('/api/door-config/get-part-numbers', config),

  // Get part numbers for entire quote (multiple doors)
  getPartsForQuote: (request) =>
    apiClient.post('/api/door-config/get-parts-for-quote', request),

  // Calculate complete door specifications (weight, springs, drums, etc.)
  calculateDoor: (config) =>
    apiClient.post('/api/door-config/calculate-door', config),

  // Get lift type options
  getLiftTypes: () =>
    apiClient.get('/api/door-config/lift-types'),

  // Get spring cycle options
  getSpringCycles: () =>
    apiClient.get('/api/door-config/spring-cycles'),

  // Get drum models
  getDrumModels: () =>
    apiClient.get('/api/door-config/drum-models'),

  // Get commercial window types
  getWindowTypes: () =>
    apiClient.get('/api/door-config/window-types'),

  // Calculate springs only
  calculateSpring: (doorWeight, doorHeight, drumModel = 'D525-216', targetCycles = 10000) =>
    apiClient.post('/api/door-config/calculate-spring', null, {
      params: { door_weight: doorWeight, door_height: doorHeight, drum_model: drumModel, target_cycles: targetCycles }
    }),

  // Get shop drawing geometry (Thermalex formulas)
  getShopDrawingGeometry: (params) =>
    apiClient.get('/api/door-config/shop-drawing-geometry', { params }),

  // Preview shop drawing PDF/DXF directly from config (no saved quote needed)
  previewFramingDrawing: ({ configData, customerName, jobNumber, doorIndex = 0, fmt = "pdf" }) =>
    apiClient.post(
      '/api/door-config/preview-framing-drawing',
      {
        config_data: configData,
        customer_name: customerName || null,
        job_number: jobNumber || null,
        door_index: doorIndex,
        fmt,
      },
      { responseType: "blob" }
    ),
};

// Production API
export const productionApi = {
  // Get production API status
  getStatus: () =>
    apiClient.get('/production/status'),

  // Get work centers from BC
  getWorkCenters: (limit = 100) =>
    apiClient.get('/production/work-centers', { params: { limit } }),

  // Get production orders
  getOrders: (params = {}) =>
    apiClient.get('/production/orders', { params }),

  // Get production order components
  getOrderComponents: (orderNo) =>
    apiClient.get(`/production/orders/${orderNo}/components`),

  // Get all components
  getComponents: (params = {}) =>
    apiClient.get('/production/components', { params }),

  // Get specific production order
  getOrder: (orderNo) =>
    apiClient.get(`/production/orders/${orderNo}`),

  // Create production order
  createOrder: (data) =>
    apiClient.post('/production/orders', data),

  // Release production order
  releaseOrder: (orderNo) =>
    apiClient.post(`/production/orders/${orderNo}/release`),

  // Finish production order
  finishOrder: (orderNo) =>
    apiClient.post(`/production/orders/${orderNo}/finish`),

  // Calculate production schedule
  calculateSchedule: (data) =>
    apiClient.post('/production/schedule/calculate', data),

  // Get work center capacity
  getCapacity: (dateFrom, dateTo, workCenter = null) =>
    apiClient.get('/production/schedule/capacity', {
      params: { dateFrom, dateTo, workCenter }
    }),

  // Get lead times
  getLeadTimes: () =>
    apiClient.get('/production/schedule/lead-times'),

  // ==================== Task Completion API ====================

  // Get tasks by date (for shop floor view)
  getTasksByDate: (date, includeMaterials = true) =>
    apiClient.get(`/production/tasks/by-date/${date}`, {
      params: { include_materials: includeMaterials }
    }),

  // Get tasks for a specific production order
  getTasksByOrder: (productionOrderId) =>
    apiClient.get(`/production/tasks/order/${productionOrderId}`),

  // Mark a task as complete
  completeTask: (taskId, userId = null, quantityCompleted = null) =>
    apiClient.post('/production/tasks/complete', {
      taskId,
      userId,
      quantityCompleted
    }),

  // Mark a line item as picked (for pick/pack orders)
  pickLineItem: (lineItemId, quantityPicked = null, userId = null) =>
    apiClient.post('/production/tasks/pick-item', {
      lineItemId,
      quantityPicked,
      userId
    }),

  // Unmark a line item as picked (reset pick status)
  unpickLineItem: (lineItemId, userId = null) =>
    apiClient.post('/production/tasks/unpick-item', {
      lineItemId,
      userId
    }),

  // Ship a completed order (supports both production orders and pick/pack sales orders)
  shipOrder: (salesOrderId, userId = null) =>
    apiClient.post(`/production/tasks/sales-order/${salesOrderId}/ship`, {
      userId
    }),

  // Get order components with material availability
  getComponentsWithAvailability: (productionOrderId, orderNo) =>
    apiClient.get(`/production/tasks/order/${productionOrderId}/components`, {
      params: { order_no: orderNo }
    }),

  // Get daily summary for dashboard
  getDailySummary: (date) =>
    apiClient.get(`/production/tasks/summary/${date}`),

  // ==================== Scheduling API ====================

  // Get all open sales orders with work orders for the side panel
  // If onlyUnscheduled=true (default), filters to only orders with unscheduled tasks
  getOpenOrders: (onlyUnscheduled = true) =>
    apiClient.get('/production/tasks/open-orders', {
      params: { only_unscheduled: onlyUnscheduled }
    }),

  // Get unscheduled orders for the side panel (legacy)
  getUnscheduledOrders: () =>
    apiClient.get('/production/tasks/unscheduled'),

  // Get all sales orders scheduled for a specific date
  // Used to show SO numbers on calendar dates
  getScheduledByDate: (date) =>
    apiClient.get(`/production/tasks/scheduled-by-date/${date}`),

  // Get all scheduled sales orders grouped by date for a date range
  // Efficient endpoint for calendar display
  getScheduledSummary: (dateFrom, dateTo) =>
    apiClient.get('/production/tasks/scheduled-summary', {
      params: { date_from: dateFrom, date_to: dateTo }
    }),

  // Schedule a sales order to a specific date (drag & drop)
  scheduleOrder: (salesOrderId, scheduledDate) =>
    apiClient.post('/production/tasks/schedule', {
      salesOrderId,
      scheduledDate
    }),

  // Schedule a single production order (for orphan orders)
  scheduleProductionOrder: (productionOrderId, scheduledDate) =>
    apiClient.post('/production/tasks/schedule-production-order', null, {
      params: { productionOrderId, scheduledDate }
    }),

  // Remove an order from the schedule
  unscheduleOrder: (salesOrderId) =>
    apiClient.delete(`/production/tasks/unschedule/${salesOrderId}`),

  // Unschedule ALL orders (clear entire schedule)
  unscheduleAll: () =>
    apiClient.delete('/production/tasks/unschedule-all'),

  // ==================== Work Order Linking API ====================

  // Link a work order to a sales order
  linkWorkOrder: (workOrderId, salesOrderId) =>
    apiClient.post('/production/tasks/link-work-order', {
      workOrderId,
      salesOrderId
    }),

  // Unlink a work order from its sales order
  unlinkWorkOrder: (workOrderId) =>
    apiClient.post(`/production/tasks/unlink-work-order/${workOrderId}`),
};

// Inventory API
export const inventoryApi = {
  // Check availability for items
  checkAvailability: (items, requiredDate = null) =>
    apiClient.post('/inventory/check-availability', { items, requiredDate }),

  // Get inventory levels
  getLevels: (params = {}) =>
    apiClient.get('/inventory/levels', { params }),

  // Get specific item inventory
  getItem: (itemNumber) =>
    apiClient.get(`/inventory/item/${itemNumber}`),

  // Get item movements
  getItemMovements: (itemNumber, days = 30) =>
    apiClient.get(`/inventory/item/${itemNumber}/movements`, { params: { days } }),

  // Get item categories
  getCategories: () =>
    apiClient.get('/inventory/categories'),

  // Get locations
  getLocations: () =>
    apiClient.get('/inventory/locations'),
};

// Orders API (Admin)
export const ordersApi = {
  // Get all orders
  getAll: (params = {}) =>
    apiClient.get('/api/orders', { params }),

  // Get specific order
  getOrder: (orderId) =>
    apiClient.get(`/api/orders/${orderId}`),

  // Update order status
  updateStatus: (orderId, status, notes = '') =>
    apiClient.patch(`/api/orders/${orderId}/status`, { status, notes }),

  // Get order timeline
  getTimeline: (orderId) =>
    apiClient.get(`/api/orders/${orderId}/timeline`),

  // Convert quote to order
  convertQuote: (quoteId) =>
    apiClient.post('/api/orders/convert-quote', { quote_id: quoteId }),

  // Create shipment for order
  createShipment: (orderId, shipmentData) =>
    apiClient.post(`/api/orders/${orderId}/ship`, shipmentData),

  // Create invoice for order
  createInvoice: (orderId) =>
    apiClient.post(`/api/orders/${orderId}/invoice`),

  // Mark a BC order as viewed by a sales agent (clears the NEW badge)
  markViewed: (bcOrderNumber) =>
    apiClient.post(`/api/orders/by-number/${encodeURIComponent(bcOrderNumber)}/mark-viewed`),
};

// AI Chat API
export const chatApi = {
  // Send a message to the AI agent
  sendMessage: (message, context = {}, conversationId = null) =>
    apiClient.post('/api/chat/message', {
      message,
      context,
      conversation_id: conversationId
    }),

  // Get list of conversations
  getConversations: (limit = 20) =>
    apiClient.get('/api/chat/conversations', { params: { limit } }),

  // Get conversation history
  getConversation: (conversationId) =>
    apiClient.get(`/api/chat/conversations/${conversationId}`),

  // Delete a conversation
  deleteConversation: (conversationId) =>
    apiClient.delete(`/api/chat/conversations/${conversationId}`),

  // Clear a conversation (keep it but remove messages)
  clearConversation: (conversationId) =>
    apiClient.post(`/api/chat/conversations/${conversationId}/clear`),
};

// Settings API
export const settingsApi = {
  // Get a specific setting by key
  getSetting: (key) =>
    apiClient.get(`/api/settings/${key}`),

  // Update a setting
  updateSetting: (key, value, description = null) =>
    apiClient.put(`/api/settings/${key}`, { value, description }),

  // Spring Inventory endpoints
  getSpringInventory: () =>
    apiClient.get('/api/settings/spring-inventory/current'),

  getAvailableSpringSizes: () =>
    apiClient.get('/api/settings/spring-inventory/available-sizes'),

  getAvailableCoils: () =>
    apiClient.get('/api/settings/spring-inventory/coils'),

  getWireSizesForCoil: (coilId) =>
    apiClient.get(`/api/settings/spring-inventory/coils/${coilId}/wire-sizes`),

  updateSpringInventory: (inventory) =>
    apiClient.put('/api/settings/spring-inventory', { inventory }),

  getSpringInventorySummary: () =>
    apiClient.get('/api/settings/spring-inventory/summary'),

  // Pricing Tier endpoints
  getPricingTiers: () =>
    apiClient.get('/api/settings/pricing-tiers/current'),

  updatePricingTiers: (margins) =>
    apiClient.put('/api/settings/pricing-tiers', { margins }),

  getPricingCostAdjustments: () =>
    apiClient.get('/api/settings/pricing-cost-adjustments/current'),

  updatePricingCostAdjustments: (adjustments) =>
    apiClient.put('/api/settings/pricing-cost-adjustments', { adjustments }),

  getPricingCategories: () =>
    apiClient.get('/api/settings/pricing-categories'),

  // Part-number prefix margin overrides
  getPrefixMargins: () =>
    apiClient.get('/api/settings/pricing-prefix-margins/current'),

  updatePrefixMargins: (overrides) =>
    apiClient.put('/api/settings/pricing-prefix-margins', { overrides }),

  // BC Group → Tier mapping
  getBCGroupMapping: () =>
    apiClient.get('/api/settings/bc-group-mapping/current'),

  updateBCGroupMapping: (mapping) =>
    apiClient.put('/api/settings/bc-group-mapping', { mapping }),

  getBCPriceGroups: () =>
    apiClient.get('/api/settings/bc-group-mapping/bc-groups'),

  // Freight config
  getFreightConfig: () =>
    apiClient.get('/api/settings/freight-config/current'),

  updateFreightConfig: (config) =>
    apiClient.put('/api/settings/freight-config', { config }),
};

// Quote Review API (admin)
export const quoteReviewApi = {
  getSnapshots: (params = {}) =>
    apiClient.get('/api/admin/quote-review/snapshots', { params }),

  reviewQuote: (bcQuoteId, data = {}) =>
    apiClient.post(`/api/admin/quote-review/${bcQuoteId}/review`, data),

  analyzePatterns: (limit = 20) =>
    apiClient.post('/api/admin/quote-review/analyze-patterns', { limit }),

  getReviews: (params = {}) =>
    apiClient.get('/api/admin/quote-review/reviews', { params }),

  getReview: (reviewId) =>
    apiClient.get(`/api/admin/quote-review/reviews/${reviewId}`),
};

// Quote Leads API (admin)
export const quoteLeadsApi = {
  list: (params = {}) =>
    apiClient.get('/api/admin/quote-leads', { params }),
  updateStatus: (leadId, data) =>
    apiClient.patch(`/api/admin/quote-leads/${leadId}`, data),
};

// Customers API (admin)
export const customersApi = {
  getCustomer: (customerId) =>
    apiClient.get(`/api/admin/customers/${customerId}`),

  updatePricingTier: (customerId, pricingTier) =>
    apiClient.patch(`/api/admin/customers/${customerId}/pricing-tier`, {
      pricing_tier: pricingTier,
    }),

  updateFreight: (customerId, { freight_override, freight_percent }) =>
    apiClient.patch(`/api/admin/customers/${customerId}/freight`, {
      freight_override,
      freight_percent,
    }),

  // Pending registrations
  getPendingRegistrations: () =>
    apiClient.get('/api/admin/customers/pending'),

  approveRegistration: (customerId, accountType) =>
    apiClient.post(`/api/admin/customers/${customerId}/approve`, {
      account_type: accountType,
    }),

  declineRegistration: (customerId) =>
    apiClient.post(`/api/admin/customers/${customerId}/decline`),

  changeAccountType: (customerId, accountType) =>
    apiClient.patch(`/api/admin/customers/${customerId}/account-type`, {
      account_type: accountType,
    }),

  // Linked staff users — multiple logins under one BC customer
  getLinkedUsers: (customerId) =>
    apiClient.get(`/api/admin/customers/${customerId}/linked-users`),

  addLinkedUser: (customerId, payload) =>
    apiClient.post(`/api/admin/customers/${customerId}/linked-users`, payload),

  removeLinkedUser: (customerId, linkedId) =>
    apiClient.delete(`/api/admin/customers/${customerId}/linked-users/${linkedId}`),

  updateLinkedUser: (customerId, linkedId, payload) =>
    apiClient.patch(`/api/admin/customers/${customerId}/linked-users/${linkedId}`, payload),

  // Install pricing
  getInstallPricing: (customerId) =>
    apiClient.get(`/api/admin/customers/${customerId}/install-pricing`),

  setInstallPricing: (customerId, data) =>
    apiClient.put(`/api/admin/customers/${customerId}/install-pricing`, data),

  // CRM notes — call/email/meeting history logged by Donna
  getNotes: (customerId, params = {}) =>
    apiClient.get(`/api/admin/customers/${customerId}/notes`, { params }),

  // Global CRM feed — all notes across all customers
  getNotesFeed: (params = {}) =>
    apiClient.get('/api/admin/customers/notes-feed', { params }),

  // Triage — assign an unmatched note to a BC customer
  linkNoteToCustomer: (noteId, bcCustomerId) =>
    apiClient.post(`/api/admin/customers/notes/${noteId}/link`, { bc_customer_id: bcCustomerId }),

  // Travel distances
  getTravelDistances: () =>
    apiClient.get('/api/admin/install-travel-distances'),

  setTravelDistances: (data) =>
    apiClient.put('/api/admin/install-travel-distances', data),

  // Saved-quote configs for one customer (?search= matches name or BC quote #)
  getQuotes: (customerId, params = {}) =>
    apiClient.get(`/api/admin/customers/${customerId}/quotes`, { params }),

  getOrderingProfile: (bcCustomerId) =>
    apiClient.get(`/api/admin/customers/by-bc/${encodeURIComponent(bcCustomerId)}/profile`),

  saveOrderingProfile: (bcCustomerId, data) =>
    apiClient.put(`/api/admin/customers/by-bc/${encodeURIComponent(bcCustomerId)}/profile`, data),

  seedOrderingProfiles: (data = {}) =>
    apiClient.post('/api/admin/customers/profiles/seed', data),

  getProfileQuotingMode: () =>
    apiClient.get('/api/admin/customers/profile-quoting'),

  setProfileQuotingMode: (mode) =>
    apiClient.put('/api/admin/customers/profile-quoting', { mode }),

  getShopDrawingFlags: () =>
    apiClient.get('/api/admin/customers/shop-drawing-flags'),

  setShopDrawingFlags: (modes) =>
    apiClient.put('/api/admin/customers/shop-drawing-flags', modes),

  getInboxModes: () =>
    apiClient.get('/api/admin/customers/inbox-automation'),

  setInboxModes: (modes) =>
    apiClient.put('/api/admin/customers/inbox-automation', modes),

  getQuotePriceOverrides: () =>
    apiClient.get('/api/admin/customers/quote-price-overrides'),

  setQuotePriceOverrides: (data) =>
    apiClient.put('/api/admin/customers/quote-price-overrides', data),
};

// Admin global quote search (cross-customer)
export const adminQuotesApi = {
  search: (params = {}) =>
    apiClient.get('/api/admin/quotes', { params }),

  // BC sales-quote PDF by SQ number (SQ-003132) or BC GUID
  downloadPdfByNumber: (sqNumber) =>
    apiClient.get(`/api/admin/quotes/by-number/${encodeURIComponent(sqNumber)}/pdf`, {
      responseType: 'blob',
    }),
};

// Catalog Builder API (Admin)
export const catalogApi = {
  runPipeline: () => apiClient.post('/api/admin/catalog/run-pipeline'),
  getStaging: (params = {}) => apiClient.get('/api/admin/catalog/staging', { params }),
  getReviewQueue: (params = {}) => apiClient.get('/api/admin/catalog/review-queue', { params }),
  resolveReview: (reviewId, data) => apiClient.post(`/api/admin/catalog/review/${reviewId}`, data),
  getDuplicates: (params = {}) => apiClient.get('/api/admin/catalog/duplicates', { params }),
  getParts: (params = {}) => apiClient.get('/api/admin/catalog/parts', { params }),
  getStats: () => apiClient.get('/api/admin/catalog/stats'),
  getSpecialOrders: (params = {}) => apiClient.get('/api/admin/catalog/special-orders', { params }),
  updateSpecialOrder: (orderId, data) => apiClient.patch(`/api/admin/catalog/special-orders/${orderId}`, data),
  updatePartStatus: (partId, catalogStatus) => apiClient.patch(`/api/admin/catalog/parts/${partId}/status`, { catalog_status: catalogStatus }),
  bulkActivateParts: (data) => apiClient.post('/api/admin/catalog/parts/activate', data),
  getVisibility: () => apiClient.get('/api/admin/catalog/visibility'),
  setVisibility: (visible) => apiClient.post('/api/admin/catalog/visibility', { visible }),
};

// Inventory Agent API (Admin)
export const inventoryAgentApi = {
  runReview: () => apiClient.post('/api/admin/inventory-agent/run'),
  getSignals: (params = {}) => apiClient.get('/api/admin/inventory-agent/signals', { params }),
  getDashboard: () => apiClient.get('/api/admin/inventory-agent/dashboard'),
  acknowledgeSignal: (signalId) => apiClient.post(`/api/admin/inventory-agent/signals/${signalId}/ack`),
};

// PO Agent API (Admin)
export const poAgentApi = {
  runGeneration: () => apiClient.post('/api/admin/po-agent/run'),
  getDrafts: (params = {}) => apiClient.get('/api/admin/po-agent/drafts', { params }),
  approveDraft: (draftId) => apiClient.post(`/api/admin/po-agent/drafts/${draftId}/approve`),
  rejectDraft: (draftId, data) => apiClient.post(`/api/admin/po-agent/drafts/${draftId}/reject`, data),
  getStats: () => apiClient.get('/api/admin/po-agent/stats'),
};

// Purchasing tool API (Admin)
export const purchasingApi = {
  getRequirements: (params = {}) => apiClient.get('/api/admin/purchasing/requirements', { params }),
  refreshVendors: () => apiClient.post('/api/admin/purchasing/refresh-vendors'),
  listVendors: () => apiClient.get('/api/admin/purchasing/vendors'),
  assignVendor: (data) => apiClient.put('/api/admin/purchasing/vendor-map', data),
  sendReport: (data = {}) => apiClient.post('/api/admin/purchasing/send-report', data),
  generatePO: (data) => apiClient.post('/api/admin/purchasing/generate-po', data),
  previewCompleteSoPo: (params) => apiClient.get('/api/admin/purchasing/so-complete-po/preview', { params }),
  createCompleteSoPo: (data) => apiClient.post('/api/admin/purchasing/so-complete-po', data),
  listDraftPOs: (params = {}) => apiClient.get('/api/admin/purchasing/draft-pos', { params }),
  validateDraftPo: (poNumber) =>
    apiClient.get(`/api/admin/purchasing/draft-pos/${encodeURIComponent(poNumber)}/validate`),
  createDraftPoReviewDraft: (poNumber, data = {}) =>
    apiClient.post(`/api/admin/purchasing/draft-pos/${encodeURIComponent(poNumber)}/review-draft`, data),
  getDraftPoLines: (poNumber) =>
    apiClient.get(`/api/admin/purchasing/draft-pos/${encodeURIComponent(poNumber)}/lines`),
  updateDraftPoLine: (poNumber, lineId, data) =>
    apiClient.patch(`/api/admin/purchasing/draft-pos/${encodeURIComponent(poNumber)}/lines/${encodeURIComponent(lineId)}`, data),
  deleteDraftPoLine: (poNumber, lineId) =>
    apiClient.delete(`/api/admin/purchasing/draft-pos/${encodeURIComponent(poNumber)}/lines/${encodeURIComponent(lineId)}`),
  addDraftPoLine: (poNumber, data) =>
    apiClient.post(`/api/admin/purchasing/draft-pos/${encodeURIComponent(poNumber)}/lines`, data),
  reorderDraftPoLines: (poNumber, lineIds) =>
    apiClient.post(`/api/admin/purchasing/draft-pos/${encodeURIComponent(poNumber)}/lines/reorder`, { line_ids: lineIds }),
  normalizeDraftPoLines: (poNumber, dryRun = true) =>
    apiClient.post(`/api/admin/purchasing/draft-pos/${encodeURIComponent(poNumber)}/lines/normalize-order`, { dry_run: dryRun }),
  // Morning brief (the narrative the digest email and planning workbook share)
  getBrief: () => apiClient.get('/api/admin/purchasing/brief'),
  runBrief: (params = {}) => apiClient.post('/api/admin/purchasing/brief/run', null, { params }),
  // Cut work orders (yay/nay approval)
  listCutWorkOrders: () => apiClient.get('/api/admin/purchasing/cut-work-orders'),
  approveCutWorkOrder: (data) => apiClient.post('/api/admin/purchasing/cut-work-orders/approve', data),
  rejectCutWorkOrder: (data) => apiClient.post('/api/admin/purchasing/cut-work-orders/reject', data),
  cutWorkOrderHistory: (params = {}) => apiClient.get('/api/admin/purchasing/cut-work-orders/history', { params }),
};

// Install Referrals API (Admin)
export const installReferralsAdminApi = {
  // List all install referrals (filterable by status)
  list: (params = {}) =>
    apiClient.get('/api/admin/install-referrals', { params }),

  // Update an install referral
  update: (id, data) =>
    apiClient.patch(`/api/admin/install-referrals/${id}`, data),
};

export const installHandoffsAdminApi = {
  list: (params = {}) =>
    apiClient.get('/api/admin/install-handoffs', { params }),
  update: (id, data) =>
    apiClient.patch(`/api/admin/install-handoffs/${id}`, data),
};

// Business Metrics API
export const metricsApi = {
  getExecutive: () =>
    apiClient.get('/api/metrics/executive'),

  getOperations: () =>
    apiClient.get('/api/metrics/operations'),

  getShipping: () =>
    apiClient.get('/api/metrics/shipping'),

  getCustomer: (customerNumber) =>
    apiClient.get(`/api/metrics/customer/${customerNumber}`),

  getQuoting: (days = 30) =>
    apiClient.get(`/api/metrics/quoting?days=${days}`),

  getOrderAge: (lookbackDays = 90) =>
    apiClient.get(`/api/metrics/order-age?lookback_days=${lookbackDays}`),

  getSalesAnalytics: (period = '12m', compare = 'prior') =>
    apiClient.get(`/api/metrics/sales-analytics?period=${period}&compare=${compare}`),
};

// Upwardor payable plan ($500K by Christmas). Read-only Business Central, plus admin lever/actuals.
export const upwardorPlanApi = {
  get: () => apiClient.get('/api/metrics/upwardor-plan'),
  updateLever: (body) => apiClient.patch('/api/metrics/upwardor-plan/levers', body),
  updateActuals: (body) => apiClient.patch('/api/metrics/upwardor-plan/actuals', body),
};

// Staff KPI dashboard. Read-only. from/to are YYYY-MM-DD.
export const kpiApi = {
  dashboard: ({ month } = {}) =>
    apiClient.get('/api/kpi/dashboard', { params: month ? { month } : {} }),
  recalculate: ({ month } = {}) =>
    apiClient.post('/api/kpi/recalculate', null, { params: month ? { month } : {} }),
};

// Weekly Email Agent API
export const emailAgentApi = {
  generate: (brief) =>
    apiClient.post('/api/email-agent/generate', brief),

  send: (data) =>
    apiClient.post('/api/email-agent/send', data),

  sendTest: (data) =>
    apiClient.post('/api/email-agent/send-test', data),

  schedule: (data) =>
    apiClient.post('/api/email-agent/schedule', data),

  unschedule: (campaignId) =>
    apiClient.post('/api/email-agent/unschedule', { campaign_id: campaignId }),

  uploadImage: (formData) =>
    apiClient.post('/api/email-agent/upload-image', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    }),

  getAudienceCount: () =>
    apiClient.get('/api/email-agent/audience-count'),

  getHistory: () =>
    apiClient.get('/api/email-agent/history'),
};

// Staff directory (Settings → Users).
export const usersApi = {
  catalog: () => apiClient.get('/api/auth/permission-catalog'),
  list: () => apiClient.get('/api/auth/users'),
  audit: (limit = 40) => apiClient.get('/api/auth/access-audit', { params: { limit } }),
  invite: (body) => apiClient.post('/api/auth/users', body),
  update: (id, body) => apiClient.patch(`/api/auth/users/${id}`, body),
  disable: (id) => apiClient.post(`/api/auth/users/${id}/disable`),
  enable: (id) => apiClient.post(`/api/auth/users/${id}/enable`),
  setupLink: (id) => apiClient.post(`/api/auth/users/${id}/setup-link`),
  passwordReset: (id) => apiClient.post(`/api/auth/users/${id}/password-reset`),
};

// Staff service keys (Settings → Service keys). Admin JWT only.
export const serviceKeysApi = {
  list: () => apiClient.get('/api/admin/service-keys'),
  create: (body) => apiClient.post('/api/admin/service-keys', body),
  revoke: (id) => apiClient.post(`/api/admin/service-keys/${id}/revoke`),
  audit: (limit = 50) => apiClient.get('/api/admin/service-keys/audit', { params: { limit } }),
};

// Partner external API keys (Settings → External API keys). Admin JWT only.
// Create and rotate return plaintext once; list and revoke never do.
export const opsApi = {
  tracker: (params) => apiClient.get('/api/ops/tracker', { params }),
  sync: () => apiClient.post('/api/ops/sync'),
  patchOrder: (soNumber, body) => apiClient.patch(`/api/ops/tracker/orders/${encodeURIComponent(soNumber)}`, body),
  patchLine: (lineId, body) => apiClient.patch(`/api/ops/tracker/lines/${lineId}`, body),
  patchPo: (poNumber, body) => apiClient.patch(`/api/ops/tracker/pos/${encodeURIComponent(poNumber)}`, body),
  audit: (soNumber) => apiClient.get(`/api/ops/tracker/orders/${encodeURIComponent(soNumber)}/audit`),
  actions: (status = 'open') => apiClient.get('/api/ops/actions', { params: { status } }),
  followUp: (body) => apiClient.post('/api/ops/actions', body),
  done: (id) => apiClient.post(`/api/ops/actions/${id}/done`),
  messages: (status) => apiClient.get('/api/ops/messages', { params: status ? { status } : {} }),
  editMessage: (id, body) => apiClient.patch(`/api/ops/messages/${id}`, body),
  approve: (id) => apiClient.post(`/api/ops/messages/${id}/approve`),
  reject: (id) => apiClient.post(`/api/ops/messages/${id}/reject`),
  weekly: (asOf) => apiClient.get('/api/ops/weekly-summary', { params: asOf ? { as_of: asOf } : {} }),
  weeklyLate: () => apiClient.get('/api/ops/weekly-late-updates'),
  draftWeeklyLate: () => apiClient.post('/api/ops/weekly-late-updates/run'),
  purchasingWork: () => apiClient.get('/api/ops/purchasing-work'),
  activity: (params) => apiClient.get('/api/ops/activity', { params }),
  addNote: (body) => apiClient.post('/api/ops/activity', body),
  snoozeAck: (poNumber, followUpOn) => apiClient.post(
    `/api/ops/tracker/pos/${encodeURIComponent(poNumber)}/snooze-ack`,
    { follow_up_on: followUpOn },
  ),
  bookFreight: (poNumber) => apiClient.post(
    `/api/ops/tracker/pos/${encodeURIComponent(poNumber)}/freight-booked`,
  ),
  upwardorRecon: () => apiClient.get('/api/ops/upwardor-recon'),
  upwardorReconRun: (id) => apiClient.get(`/api/ops/upwardor-recon/${id}`),
  upwardorReconPaste: (text) => apiClient.post('/api/ops/upwardor-recon', { text }),
  upwardorReconUpload: (file) => {
    const body = new FormData()
    body.append('file', file)
    return apiClient.post('/api/ops/upwardor-recon', body, {
      headers: { 'Content-Type': undefined },
    })
  },
}

export const externalKeysApi = {
  list: () => apiClient.get('/api/external-keys'),
  create: (body) => apiClient.post('/api/external-keys', body),
  revoke: (id) => apiClient.post(`/api/external-keys/${id}/revoke`),
  rotate: (id) => apiClient.post(`/api/external-keys/${id}/rotate`),
};

export const springBuilderApi = {
  quote: (body) => apiClient.post('/api/spring-builder/quote', body),
}

export const freightEstimatorApi = {
  enabled: () => apiClient.get('/api/freight-estimator/enabled'),
  settings: () => apiClient.get('/api/freight-estimator/settings'),
  saveSettings: (body) => apiClient.put('/api/freight-estimator/settings', body),
  estimate: (body) => apiClient.post('/api/freight-estimator/estimate', body),
}

export const orderBoardApi = {
  board: (headers = {}) => apiClient.get('/api/order-board', { headers }),
  communications: (poNumber, headers = {}) => apiClient.get('/api/order-board/communications', { headers, params: { po: poNumber } }),
  elevated: (headers = {}) => apiClient.get('/api/order-board/elevated', { headers }),
  save: (soNumber, body) => apiClient.patch(`/api/order-board/orders/${encodeURIComponent(soNumber)}`, body),
  tokens: () => apiClient.get('/api/order-board/kiosk-tokens'),
  createKiosk: (body) => apiClient.post('/api/order-board/kiosk-tokens', body),
  revokeKiosk: (id) => apiClient.post(`/api/order-board/kiosk-tokens/${id}/revoke`),
}

export const guardianInventoryApi = {
  dashboard: () => apiClient.get('/api/guardian-inventory/dashboard'),
  onHand: () => apiClient.get('/api/guardian-inventory/on-hand'),
  skus: (params = {}) => apiClient.get('/api/guardian-inventory/skus', { params }),
  createSku: (body) => apiClient.post('/api/guardian-inventory/skus', body),
  updateSku: (sku, body) => apiClient.patch(`/api/guardian-inventory/skus/${encodeURIComponent(sku)}`, body),
  archiveSku: (sku) => apiClient.delete(`/api/guardian-inventory/skus/${encodeURIComponent(sku)}`),
  importSkus: (body) => apiClient.post('/api/guardian-inventory/skus/import', body),
  syncFromBc: () => apiClient.post('/api/guardian-inventory/skus/sync-from-bc'),
  ledger: (params = {}) => apiClient.get('/api/guardian-inventory/ledger', { params }),
  transfers: (params = {}) => apiClient.get('/api/guardian-inventory/transfers', { params }),
  postMovement: (body) => apiClient.post('/api/guardian-inventory/movements', body),
  postBatch: (body) => apiClient.post('/api/guardian-inventory/movements/batch', body),
  startCount: (body) => apiClient.post('/api/guardian-inventory/counts', body),
  saveCountLines: (id, body) => apiClient.put(`/api/guardian-inventory/counts/${id}/lines`, body),
  previewCount: (id) => apiClient.get(`/api/guardian-inventory/counts/${id}`),
  postCount: (id) => apiClient.post(`/api/guardian-inventory/counts/${id}/post`),
  reconcile: (body) => apiClient.post('/api/guardian-inventory/reconcile', body),
  report: (params = {}) => apiClient.get('/api/guardian-inventory/reports', { params }),
  reportCsv: (params = {}) => apiClient.get('/api/guardian-inventory/reports', { params: { ...params, format: 'csv' }, responseType: 'blob' }),
  tvSummary: (headers = {}) => apiClient.get('/api/guardian-inventory/tv-summary', { headers }),
  tokens: () => apiClient.get('/api/guardian-inventory/kiosk-tokens'),
  createKiosk: (body) => apiClient.post('/api/guardian-inventory/kiosk-tokens', body),
  revokeKiosk: (id) => apiClient.post(`/api/guardian-inventory/kiosk-tokens/${id}/revoke`),
}

export const shopTvApi = {
  enabled: () => apiClient.get('/api/shop-tv/enabled'),
  settings: () => apiClient.get('/api/shop-tv/settings'),
  saveSettings: (body) => apiClient.put('/api/shop-tv/settings', body),
  createKiosk: (body) => apiClient.post('/api/shop-tv/kiosk-tokens', body),
  revokeKiosk: (id) => apiClient.post(`/api/shop-tv/kiosk-tokens/${id}/revoke`),
  acceptIncoming: (id) => apiClient.post(`/api/shop-tv/incoming/reviews/${id}/accept`),
  fixIncoming: (id, poNumber) => apiClient.post(`/api/shop-tv/incoming/reviews/${id}/fix`, { po_number: poNumber }),
  rejectIncoming: (id) => apiClient.post(`/api/shop-tv/incoming/reviews/${id}/reject`),
};

export const opsDispatchApi = {
  summary: () => apiClient.get('/api/admin/ops-dispatch'),
  approvePackingSlip: (id, toEmail) =>
    apiClient.post(`/api/admin/ops-dispatch/packing-slips/${id}/approve`, { to_email: toEmail || null }),
  rejectPackingSlip: (id) =>
    apiClient.post(`/api/admin/ops-dispatch/packing-slips/${id}/reject`),
  packingSlipPdf: (id) =>
    apiClient.get(`/api/admin/ops-dispatch/packing-slips/${id}/pdf`, { responseType: 'blob' }),
  approveBcChange: (id) => apiClient.post(`/api/admin/ops-dispatch/bc-changes/${id}/approve`),
  rejectBcChange: (id) => apiClient.post(`/api/admin/ops-dispatch/bc-changes/${id}/reject`),
};

// Delay-only customer alerts. Scan and list never send mail.
export const delayAlertsApi = {
  list: (params = {}) => apiClient.get('/api/admin/delay-alerts', { params }),
  scan: () => apiClient.post('/api/admin/delay-alerts/scan'),
  update: (id, body) => apiClient.patch(`/api/admin/delay-alerts/${id}`, body),
  approve: (id) => apiClient.post(`/api/admin/delay-alerts/${id}/approve`),
  dismiss: (id) => apiClient.post(`/api/admin/delay-alerts/${id}/dismiss`),
  snooze: (id, body = { days: 7 }) => apiClient.post(`/api/admin/delay-alerts/${id}/snooze`, body),
  markSent: (id) => apiClient.post(`/api/admin/delay-alerts/${id}/mark-sent`),
  retrigger: (id) => apiClient.post(`/api/admin/delay-alerts/${id}/retrigger`),
};

export default apiClient;
