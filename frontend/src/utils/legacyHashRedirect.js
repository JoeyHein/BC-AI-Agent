/** Map a legacy HashRouter location onto a BrowserRouter path under /portal. */
export const CUSTOMER_PORTAL_BASENAME = '/portal'

export function legacyHashToPath(hash, search = '') {
  if (!hash || typeof hash !== 'string' || !hash.startsWith('#/')) {
    return null
  }
  const path = hash.slice(1)
  const query = search && search !== '?' ? search : ''
  return `${CUSTOMER_PORTAL_BASENAME}${path}${query}`
}

export function shouldLeaveCustomerHtml(pathname) {
  return pathname === '/customer.html' || pathname === '/customer.html/'
}

export function applyLegacyCustomerPortalRedirect(locationLike = window.location) {
  const hashTarget = legacyHashToPath(locationLike.hash, locationLike.search)
  if (hashTarget) {
    const current = `${locationLike.pathname}${locationLike.search}${locationLike.hash}`
    if (current !== hashTarget) {
      locationLike.replace(hashTarget)
      return hashTarget
    }
  }
  if (shouldLeaveCustomerHtml(locationLike.pathname) && !hashTarget) {
    const target = `${CUSTOMER_PORTAL_BASENAME}/${locationLike.search || ''}`
    locationLike.replace(target)
    return target
  }
  return null
}
