import { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { useCart, cartLineKey } from '../../contexts/CartContext';
import { useCustomerAuth } from '../../contexts/CustomerAuthContext';
import { cartApi } from '../../api/customerClient';

function poError(value) {
  const text = (value || '').trim();
  if (!text) return 'Enter a customer PO or job tag before placing the order.';
  if (text.toUpperCase().startsWith('PORTAL-')) {
    return 'PORTAL references cannot be used as a customer PO. Enter your PO number or a job tag.';
  }
  return null;
}

export default function PartsCart() {
  const { items, bcQuoteId, bcQuoteNumber, quotePricing, removeItem, updateQuantity, clearCart, setQuoteResult } = useCart();
  const { isBCLinked } = useCustomerAuth();
  const [loading, setLoading] = useState(false);
  const [ordering, setOrdering] = useState(false);
  const [error, setError] = useState(null);
  const [linePricing, setLinePricing] = useState(null);
  const [packages, setPackages] = useState([]);
  const [orderResult, setOrderResult] = useState(null);
  const [customerPo, setCustomerPo] = useState('');
  const poProblem = poError(customerPo);
  const poReady = !poProblem;

  const grouped = useMemo(() => {
    const packagesMap = new Map();
    const loose = [];
    for (const item of items) {
      if (item.package_id) {
        if (!packagesMap.has(item.package_id)) {
          packagesMap.set(item.package_id, {
            package_id: item.package_id,
            title: item.package_title || 'Package',
            lines: [],
          });
        }
        packagesMap.get(item.package_id).lines.push(item);
      } else {
        loose.push(item);
      }
    }
    return { packages: [...packagesMap.values()], loose };
  }, [items]);

  async function handleGetQuote() {
    setLoading(true);
    setError(null);
    try {
      const res = await cartApi.createQuote(items);
      setQuoteResult(res.data);
      setLinePricing(res.data.line_pricing || []);
      setPackages(res.data.packages || []);
    } catch (e) {
      const detail = e.response?.data?.detail;
      if (typeof detail === 'string') setError(detail);
      else if (Array.isArray(detail) && detail[0]?.msg) setError(detail[0].msg);
      else setError(e.response?.status === 503 ? 'Business Central is busy — retry' : 'Failed to create quote');
    }
    setLoading(false);
  }

  async function handlePlaceOrder() {
    const problem = poError(customerPo);
    if (problem) {
      setError(problem);
      return;
    }
    if (!bcQuoteId) return;
    setOrdering(true);
    setError(null);
    try {
      const res = await cartApi.placeOrder(bcQuoteId, customerPo.trim());
      setOrderResult(res.data);
      clearCart();
    } catch (e) {
      const detail = e.response?.data?.detail;
      setError(typeof detail === 'string' ? detail : 'Failed to place order');
    }
    setOrdering(false);
  }

  if (orderResult) {
    return (
      <div className="max-w-4xl mx-auto p-4">
        <div className="bg-green-50 border border-green-200 rounded-lg p-8 text-center">
          <svg className="mx-auto h-12 w-12 text-green-500 mb-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M5 13l4 4L19 7" />
          </svg>
          <h2 className="text-xl font-bold text-green-800 mb-2">Order Placed!</h2>
          <p className="text-green-700 mb-1">Order Number: <span className="font-mono font-bold">{orderResult.bc_order_number}</span></p>
          {orderResult.stage_label && (
            <p className="text-green-700 mb-1">Status: {orderResult.stage_label}</p>
          )}
          {orderResult.total_amount && (
            <p className="text-green-700 mb-4">Total: ${orderResult.total_amount.toFixed(2)}</p>
          )}
          <div className="flex justify-center gap-3 mt-4">
            <Link to="/orders" className="px-4 py-2 bg-green-600 text-white rounded-lg hover:bg-green-700">
              View My Orders
            </Link>
            <Link to="/catalog" className="px-4 py-2 border border-gray-300 rounded-lg hover:bg-gray-50">
              Continue Shopping
            </Link>
          </div>
        </div>
      </div>
    );
  }

  if (items.length === 0) {
    return (
      <div className="max-w-4xl mx-auto p-4">
        <h1 className="text-2xl font-bold text-gray-900 mb-6">Cart</h1>
        <div className="bg-white rounded-lg border p-8 text-center">
          <p className="text-gray-500 mb-4">Your cart is empty</p>
          <div className="flex justify-center gap-3">
            <Link to="/catalog" className="px-4 py-2 bg-blue-600 text-white rounded-lg hover:bg-blue-700">
              Browse Catalog
            </Link>
            <Link to="/spring-builder" className="px-4 py-2 border border-gray-300 rounded-lg hover:bg-gray-50">
              Spring Builder
            </Link>
          </div>
        </div>
      </div>
    );
  }

  function LineTable({ rows }) {
    return (
      <table className="min-w-full divide-y divide-gray-200">
        <thead className="bg-gray-50">
          <tr>
            <th className="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase">Item</th>
            <th className="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase">Description</th>
            <th className="px-4 py-3 text-center text-xs font-medium text-gray-500 uppercase w-24">Qty</th>
            <th className="px-4 py-3 text-right text-xs font-medium text-gray-500 uppercase">Est. Price</th>
            <th className="px-4 py-3 w-10"></th>
          </tr>
        </thead>
        <tbody className="divide-y divide-gray-200">
          {rows.map(item => {
            const key = cartLineKey(item);
            return (
              <tr key={key} className="hover:bg-gray-50">
                <td className="px-4 py-3 text-sm font-mono font-medium text-gray-900">{item.item_number}</td>
                <td className="px-4 py-3 text-sm text-gray-600">
                  {item.description}
                  {item.panel_position === 'bottom' && (
                    <span className="ml-2 text-[10px] font-semibold text-indigo-700">Bottom panel</span>
                  )}
                </td>
                <td className="px-4 py-3 text-center">
                  <input
                    type="number"
                    min="0.01"
                    step="any"
                    value={item.quantity}
                    onChange={e => updateQuantity(key, parseFloat(e.target.value) || 1)}
                    className="w-16 text-center px-2 py-1 border rounded text-sm"
                  />
                </td>
                <td className="px-4 py-3 text-sm text-right text-gray-600">
                  {item.unit_price_estimate != null ? `$${Number(item.unit_price_estimate).toFixed(2)}` : '-'}
                </td>
                <td className="px-4 py-3 text-center">
                  <button
                    onClick={() => removeItem(key)}
                    className="text-gray-400 hover:text-red-600"
                    title="Remove"
                  >
                    ×
                  </button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    );
  }

  return (
    <div className="max-w-4xl mx-auto p-4 space-y-6">
      <div className="flex items-center justify-between">
        <h1 className="text-2xl font-bold text-gray-900">Cart</h1>
        <button
          onClick={clearCart}
          className="text-sm text-red-600 hover:text-red-800"
        >
          Clear Cart
        </button>
      </div>

      {error && (
        <div className="bg-red-50 text-red-800 p-3 rounded-lg">{error}</div>
      )}

      {grouped.packages.map(pkg => {
        const subtotal = pkg.lines.reduce((sum, line) => (
          sum + (Number(line.unit_price_estimate) || 0) * (Number(line.quantity) || 0)
        ), 0);
        return (
          <div key={pkg.package_id} className="bg-white rounded-lg border overflow-hidden">
            <div className="px-4 py-3 bg-gray-50 border-b flex items-center justify-between">
              <h2 className="text-sm font-semibold text-gray-800">{pkg.title}</h2>
              <span className="text-sm font-mono font-semibold">${subtotal.toFixed(2)}</span>
            </div>
            <LineTable rows={pkg.lines} />
            <p className="px-4 py-2 text-xs text-gray-500">Package subtotal ${subtotal.toFixed(2)}. Freight extra.</p>
          </div>
        );
      })}

      {grouped.loose.length > 0 && (
        <div className="bg-white rounded-lg border overflow-hidden">
          <LineTable rows={grouped.loose} />
        </div>
      )}

      {!quotePricing && (
        <div>
          {!isBCLinked ? (
            <div className="bg-yellow-50 border border-yellow-200 rounded-lg p-4 text-sm text-yellow-800">
              Your account is not linked to Business Central. Please contact support to link your account before requesting a quote.
            </div>
          ) : (
            <button
              onClick={handleGetQuote}
              disabled={loading}
              className="w-full py-3 bg-blue-600 text-white rounded-lg hover:bg-blue-700 disabled:opacity-50 font-medium"
            >
              {loading ? 'Creating Quote...' : 'Get Quote'}
            </button>
          )}
        </div>
      )}

      {quotePricing && (
        <div className="space-y-4">
          <div className="bg-white rounded-lg border p-6">
            <div className="flex items-center justify-between mb-4">
              <h2 className="text-lg font-semibold text-gray-800">Quote Pricing</h2>
              <span className="text-sm text-gray-500 font-mono">Quote #{bcQuoteNumber}</span>
            </div>

            {packages.length > 0 && (
              <div className="mb-4 space-y-2">
                {packages.map(pkg => (
                  <div key={pkg.package_id} className="flex justify-between text-sm">
                    <span>{pkg.title}</span>
                    <span className="font-mono">${Number(pkg.package_subtotal || 0).toFixed(2)}</span>
                  </div>
                ))}
              </div>
            )}

            {linePricing && linePricing.length > 0 && (
              <table className="min-w-full divide-y divide-gray-200 mb-4">
                <thead className="bg-gray-50">
                  <tr>
                    <th className="px-4 py-2 text-left text-xs font-medium text-gray-500 uppercase">Item</th>
                    <th className="px-4 py-2 text-center text-xs font-medium text-gray-500 uppercase">Qty</th>
                    <th className="px-4 py-2 text-right text-xs font-medium text-gray-500 uppercase">Unit Price</th>
                    <th className="px-4 py-2 text-right text-xs font-medium text-gray-500 uppercase">Line Total</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-gray-200">
                  {linePricing.map((line, idx) => (
                    <tr key={idx}>
                      <td className="px-4 py-2 text-sm font-mono">{line.item_number}</td>
                      <td className="px-4 py-2 text-sm text-center">{line.quantity}</td>
                      <td className="px-4 py-2 text-sm text-right">${line.unit_price?.toFixed(2) || '-'}</td>
                      <td className="px-4 py-2 text-sm text-right font-medium">${line.line_total?.toFixed(2) || '-'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}

            <div className="border-t pt-4 space-y-1 text-sm">
              <div className="flex justify-between">
                <span className="text-gray-600">Subtotal</span>
                <span className="font-medium">${quotePricing.subtotal?.toFixed(2)}</span>
              </div>
              {quotePricing.freight > 0 && (
                <div className="flex justify-between">
                  <span className="text-gray-600">Freight</span>
                  <span className="font-medium">${quotePricing.freight?.toFixed(2)}</span>
                </div>
              )}
              {quotePricing.tax > 0 && (
                <div className="flex justify-between">
                  <span className="text-gray-600">Tax</span>
                  <span className="font-medium">${quotePricing.tax?.toFixed(2)}</span>
                </div>
              )}
              <div className="flex justify-between text-base font-bold pt-2 border-t">
                <span>Total</span>
                <span>${quotePricing.total?.toFixed(2)}</span>
              </div>
              <p className="text-xs text-gray-500 pt-1">Freight extra unless shown above.</p>
            </div>
          </div>

          <label className="block text-sm font-medium text-gray-700 mb-1">
            PO or job tag
          </label>
          <input
            type="text"
            value={customerPo}
            onChange={(e) => setCustomerPo(e.target.value)}
            placeholder="PO 4471 or Smith garage"
            className="w-full mb-1 px-3 py-2 border border-gray-300 rounded-md text-sm"
          />
          {customerPo && poProblem && (
            <p className="text-xs text-red-600 mb-3">{poProblem}</p>
          )}
          {!customerPo && (
            <p className="text-xs text-gray-500 mb-3">A customer PO or job tag is required. PORTAL references are not accepted.</p>
          )}
          <button
            onClick={handlePlaceOrder}
            disabled={ordering || !poReady}
            className="w-full py-3 bg-green-600 text-white rounded-lg hover:bg-green-700 disabled:opacity-50 font-medium"
          >
            {ordering ? 'Placing Order...' : 'Place Order'}
          </button>
        </div>
      )}
    </div>
  );
}
