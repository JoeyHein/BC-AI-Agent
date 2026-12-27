import axios from 'axios';

const API_BASE_URL = import.meta.env.VITE_API_URL || '';

const customerApiClient = axios.create({
  baseURL: API_BASE_URL,
  headers: {
    'Content-Type': 'application/json',
  },
});

// Add request interceptor to include customer auth token
customerApiClient.interceptors.request.use(
  (config) => {
    const token = localStorage.getItem('customerAuthToken');
    if (token) {
      config.headers.Authorization = `Bearer ${token}`;
    }
    return config;
  },
  (error) => Promise.reject(error)
);

// Customer Auth API
export const customerAuthApi = {
  // Login
  login: (email, password) =>
    customerApiClient.post('/api/customer/login', { email, password }),

  // Register
  register: (data) =>
    customerApiClient.post('/api/customer/register', data),

  // Verify email
  verifyEmail: (token) =>
    customerApiClient.get(`/api/customer/verify-email/${token}`),

  // Forgot password
  forgotPassword: (email) =>
    customerApiClient.post('/api/customer/forgot-password', { email }),

  // Reset password
  resetPassword: (token, newPassword) =>
    customerApiClient.post('/api/customer/reset-password', {
      token,
      new_password: newPassword
    }),

  // Get current user
  getMe: () =>
    customerApiClient.get('/api/customer/me'),

  // Update profile
  updateProfile: (data) =>
    customerApiClient.patch('/api/customer/me', data),

  // Change password
  changePassword: (oldPassword, newPassword) =>
    customerApiClient.post('/api/customer/change-password', null, {
      params: { old_password: oldPassword, new_password: newPassword }
    }),
};

// Saved Quotes API
export const savedQuotesApi = {
  // List all saved quotes (optional { search } matches tag name, description, PO, or quote #)
  getAll: (params = {}) =>
    customerApiClient.get('/api/customer/portal/saved-quotes', { params }),

  // Get single saved quote
  get: (id) =>
    customerApiClient.get(`/api/customer/portal/saved-quotes/${id}`),

  // Create new saved quote
  create: (data) =>
    customerApiClient.post('/api/customer/portal/saved-quotes', data),

  // Update saved quote
  update: (id, data) =>
    customerApiClient.put(`/api/customer/portal/saved-quotes/${id}`, data),

  // Delete saved quote
  delete: (id) =>
    customerApiClient.delete(`/api/customer/portal/saved-quotes/${id}`),

  // Duplicate a saved quote — fresh draft, fresh door uids, no BC linkage
  duplicate: (id) =>
    customerApiClient.post(`/api/customer/portal/saved-quotes/${id}/duplicate`),

  // Submit saved quote to BC
  submit: (id) =>
    customerApiClient.post(`/api/customer/portal/saved-quotes/${id}/submit`),

  // Get pricing for a saved quote (creates real BC quote with item lines)
  getPricing: (id) =>
    customerApiClient.post(`/api/customer/portal/saved-quotes/${id}/get-pricing`),

  // Running estimate while the dealer is still designing. Does not create a BC quote.
  pricePreview: (data) =>
    customerApiClient.post('/api/customer/portal/price-preview', data),

  // Confirm a priced quote (marks as submitted)
  confirm: (id) =>
    customerApiClient.post(`/api/customer/portal/saved-quotes/${id}/confirm`),

  // Refresh pricing after config changes
  refreshPricing: (id) =>
    customerApiClient.post(`/api/customer/portal/saved-quotes/${id}/refresh-pricing`),

  // Place order from a priced/submitted quote. customer_po is required.
  placeOrder: (id, customerPo) =>
    customerApiClient.post(`/api/customer/portal/saved-quotes/${id}/place-order`, {
      customer_po: customerPo,
    }),

  // Generate framing shop drawing — returns PDF (or DXF) bytes
  framingDrawing: (id, { fmt = "pdf", doorIndex = 0 } = {}) =>
    customerApiClient.post(
      `/api/customer/portal/saved-quotes/${id}/framing-drawing`,
      null,
      { params: { fmt, door_index: doorIndex }, responseType: "blob" }
    ),

  // Preview framing drawing without a saved quote — sends config_data inline.
  // Used by the "Produce Drawing" button in the configurator (pre-save flow).
  previewFramingDrawing: ({ configData, customerName, jobNumber, doorIndex = 0, fmt = "pdf" }) =>
    customerApiClient.post(
      `/api/door-config/preview-framing-drawing`,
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

// Six-month BC quote history, live reprice, and PO-gated conversion
export const quoteHistoryApi = {
  getAll: (months = 6) =>
    customerApiClient.get('/api/customer/portal/quotes/history', { params: { months } }),

  reprice: (quoteId) =>
    customerApiClient.post(`/api/customer/portal/quotes/history/${quoteId}/reprice`),

  accept: (quoteId) =>
    customerApiClient.post(`/api/customer/portal/quotes/history/${quoteId}/accept`),

  convert: (quoteId, customerPo) =>
    customerApiClient.post(`/api/customer/portal/quotes/${quoteId}/convert`, {
      customer_po: customerPo,
    }),

  duplicate: (quoteId) =>
    customerApiClient.post(`/api/customer/portal/quotes/history/${quoteId}/duplicate`),
};

// BC Quotes API (Customer's BC quotes)
export const bcQuotesApi = {
  // List all BC quotes for customer
  getAll: () =>
    customerApiClient.get('/api/customer/portal/bc-quotes'),

  // Get BC quote details
  get: (quoteId) =>
    customerApiClient.get(`/api/customer/portal/bc-quotes/${quoteId}`),

  // Download quote PDF
  getPdf: (quoteId) =>
    customerApiClient.get(`/api/customer/portal/bc-quotes/${quoteId}/pdf`, {
      responseType: 'blob'
    }),
};

// Orders API
export const ordersApi = {
  // List all orders
  getAll: () =>
    customerApiClient.get('/api/customer/portal/orders'),

  // Get order details with shipments and invoices
  get: (orderId) =>
    customerApiClient.get(`/api/customer/portal/orders/${orderId}`),

  // Get order tracking timeline
  getTracking: (orderId) =>
    customerApiClient.get(`/api/customer/portal/orders/${orderId}/tracking`),

  // Get estimated timelines for order steps
  getEstimatedTimelines: () =>
    customerApiClient.get('/api/customer/portal/orders/estimated-timelines'),

  // Download order acknowledgement PDF
  getAcknowledgementPdf: (orderId) =>
    customerApiClient.get(`/api/customer/portal/orders/${orderId}/acknowledgement`, {
      responseType: 'blob'
    }),

  listDocuments: (orderId) =>
    customerApiClient.get(`/api/customer/portal/orders/${orderId}/documents`),

  downloadDocument: (orderId, docType) =>
    customerApiClient.get(`/api/customer/portal/orders/${orderId}/documents/${docType}`, {
      responseType: 'blob'
    }),

  reorder: (orderId) =>
    customerApiClient.post(`/api/customer/portal/orders/${orderId}/reorder`),
};

// Customer History API
export const historyApi = {
  // Get customer history summary
  get: () =>
    customerApiClient.get('/api/customer/portal/history'),
};

// Re-export door config API for use in customer portal quote builder
// This uses the same endpoints but with customer auth
export const customerDoorConfigApi = {
  // Get full configuration options
  getFullConfig: () =>
    customerApiClient.get('/api/door-config/full-config'),

  // Validate configuration
  validateConfig: (config) =>
    customerApiClient.post('/api/door-config/validate', config),

  // Calculate panels
  calculatePanels: (doorHeight) =>
    customerApiClient.post('/api/door-config/calculate-panels', null, {
      params: { door_height: doorHeight }
    }),

  // Calculate struts
  calculateStruts: (doorWidth, doorHeight, window = 'no') =>
    customerApiClient.post('/api/door-config/calculate-struts', null, {
      params: { door_width: doorWidth, door_height: doorHeight, window }
    }),

  // Get part numbers for a single door configuration
  getPartNumbers: (config) =>
    customerApiClient.post('/api/door-config/get-part-numbers', config),

  // Calculate complete door specifications
  calculateDoor: (config) =>
    customerApiClient.post('/api/door-config/calculate-door', config),

  // Get lift type options
  getLiftTypes: () =>
    customerApiClient.get('/api/door-config/lift-types'),

  // Get spring cycle options
  getSpringCycles: () =>
    customerApiClient.get('/api/door-config/spring-cycles'),

  // Get drum models
  getDrumModels: () =>
    customerApiClient.get('/api/door-config/drum-models'),
};

// Parts Catalog API (Customer browse)
export const catalogApi = {
  browse: (params = {}) =>
    customerApiClient.get('/api/customer/portal/catalog', { params }),
  search: (query, params = {}) =>
    customerApiClient.get('/api/customer/portal/catalog/search', { params: { q: query, ...params } }),
  categories: () =>
    customerApiClient.get('/api/customer/portal/catalog/categories'),
  replacementPanelPackage: (itemNumber, quantity = 1) =>
    customerApiClient.post('/api/customer/portal/catalog/replacement-panel-package', {
      item_number: itemNumber,
      quantity,
    }),
};

// Spring Builder API (Customer)
export const springBuilderApi = {
  calculate: (data) =>
    customerApiClient.post('/api/customer/portal/spring-builder/calculate', data),
  lookup: (data) =>
    customerApiClient.post('/api/customer/portal/spring-builder/lookup', data),
  convert: (data) =>
    customerApiClient.post('/api/customer/portal/spring-builder/convert', data),
  submitSpecialOrder: (data) =>
    customerApiClient.post('/api/customer/portal/spring-builder/special-order', data),
  getSpecialOrders: (params = {}) =>
    customerApiClient.get('/api/customer/portal/special-orders', { params }),
  getDrums: (liftType) =>
    customerApiClient.get('/api/customer/portal/spring-builder/drums', { params: { lift_type: liftType } }),
};

// Parts Cart API
export const cartApi = {
  createQuote: (items) =>
    customerApiClient.post('/api/customer/portal/cart/quote', { items }),
  placeOrder: (bcQuoteId, customerPo) =>
    customerApiClient.post('/api/customer/portal/cart/place-order', {
      bc_quote_id: bcQuoteId,
      customer_po: customerPo,
    }),
};

export const sectionFinderApi = {
  status: () => customerApiClient.get('/api/customer/portal/section-finder'),
  resolve: (answers) => customerApiClient.post('/api/customer/portal/section-finder/resolve', answers),
  review: (answers) => customerApiClient.post('/api/customer/portal/section-finder/review', answers),
};

// Projects API (Home Builder)
export const projectsApi = {
  // List all projects with lot counts
  list: () =>
    customerApiClient.get('/api/customer/portal/projects'),

  // Get project detail + lots
  get: (id) =>
    customerApiClient.get(`/api/customer/portal/projects/${id}`),

  // Create new project
  create: (data) =>
    customerApiClient.post('/api/customer/portal/projects', data),

  // Update project
  update: (id, data) =>
    customerApiClient.patch(`/api/customer/portal/projects/${id}`, data),

  // Add lot(s) to project
  addLots: (id, lots) =>
    customerApiClient.post(`/api/customer/portal/projects/${id}/lots`, lots),

  // Update a lot
  updateLot: (projectId, lotId, data) =>
    customerApiClient.patch(`/api/customer/portal/projects/${projectId}/lots/${lotId}`, data),

  // Delete a lot
  deleteLot: (projectId, lotId) =>
    customerApiClient.delete(`/api/customer/portal/projects/${projectId}/lots/${lotId}`),

  // Release lots
  release: (id, data) =>
    customerApiClient.post(`/api/customer/portal/projects/${id}/release`, data),

  // Get invoice summary
  getInvoiceSummary: (id) =>
    customerApiClient.get(`/api/customer/portal/projects/${id}/invoice-summary`),
};

// Install Pricing API (Customer)
export const installPricingApi = {
  // Calculate install price for a door
  calculate: (data) =>
    customerApiClient.post('/api/customer/portal/install-pricing/calculate', data),

  // Resolve a town to road-km from Medicine Hat and quote travel cost.
  // Backend hits a cached dict first, then Google Distance Matrix.
  travelQuote: (town) =>
    customerApiClient.get('/api/customer/portal/install-travel-quote', { params: { town } }),
};

export const accountDefaultsApi = {
  get: () => customerApiClient.get('/api/customer/portal/account-defaults'),
  save: (fields) => customerApiClient.put('/api/customer/portal/account-defaults', { fields }),
};

export const operatorFitApi = {
  fit: (door) => customerApiClient.post('/api/customer/portal/operators/fit', door),
};

export const installHandoffsApi = {
  list: () => customerApiClient.get('/api/customer/portal/install-handoffs'),
  create: (data) => customerApiClient.post('/api/customer/portal/install-handoffs', data),
};

export const orderingProfileApi = {
  get: () => customerApiClient.get('/api/customer/portal/ordering-profile'),
};

// Install Referrals API (Customer)
export const installReferralsApi = {
  // Create a new install referral
  create: (data) =>
    customerApiClient.post('/api/customer/portal/install-referrals', data),

  // List customer's install referrals
  list: () =>
    customerApiClient.get('/api/customer/portal/install-referrals'),

  // Get a specific install referral
  get: (id) =>
    customerApiClient.get(`/api/customer/portal/install-referrals/${id}`),
};

// Team management — customer admins managing their own staff users
export const customerTeamApi = {
  list: () =>
    customerApiClient.get('/api/customer/portal/team'),

  add: (payload) =>
    customerApiClient.post('/api/customer/portal/team', payload),

  update: (userId, payload) =>
    customerApiClient.patch(`/api/customer/portal/team/${userId}`, payload),

  remove: (userId) =>
    customerApiClient.delete(`/api/customer/portal/team/${userId}`),
};

// Combined customer API export
export const customerApi = {
  auth: customerAuthApi,
  savedQuotes: savedQuotesApi,
  bcQuotes: bcQuotesApi,
  orders: ordersApi,
  history: historyApi,
  doorConfig: customerDoorConfigApi,
  catalog: catalogApi,
  springBuilder: springBuilderApi,
  cart: cartApi,
  projects: projectsApi,
  installReferrals: installReferralsApi,
  installPricing: installPricingApi,
  team: customerTeamApi,
};

export default customerApiClient;
