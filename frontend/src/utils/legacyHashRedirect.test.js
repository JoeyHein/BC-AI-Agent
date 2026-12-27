import assert from 'node:assert/strict'
import test from 'node:test'
import {
  applyLegacyCustomerPortalRedirect,
  legacyHashToPath,
  shouldLeaveCustomerHtml,
} from './legacyHashRedirect.js'

test('legacy hash routes map onto /portal paths', () => {
  assert.equal(legacyHashToPath('#/orders'), '/portal/orders')
  assert.equal(legacyHashToPath('#/orders/SO-1/tracking'), '/portal/orders/SO-1/tracking')
  assert.equal(legacyHashToPath('#/reset-password/abc', '?x=1'), '/portal/reset-password/abc?x=1')
  assert.equal(legacyHashToPath('#/'), '/portal/')
  assert.equal(legacyHashToPath(''), null)
  assert.equal(legacyHashToPath('#orders'), null)
})

test('customer.html without a hash still lands on the clean portal root', () => {
  assert.equal(shouldLeaveCustomerHtml('/customer.html'), true)
  assert.equal(shouldLeaveCustomerHtml('/portal/orders'), false)
})

test('applyLegacyCustomerPortalRedirect rewrites bookmarked hash URLs', () => {
  const calls = []
  const locationLike = {
    pathname: '/customer.html',
    search: '',
    hash: '#/orders',
    replace: (url) => calls.push(url),
  }
  assert.equal(applyLegacyCustomerPortalRedirect(locationLike), '/portal/orders')
  assert.deepEqual(calls, ['/portal/orders'])
})
