import { useState, useEffect } from 'react';
import { catalogApi } from '../../api/customerClient';
import { useCart } from '../../contexts/CartContext';

const CATEGORIES = [
  { value: '', label: 'All categories' },
  { value: 'weather_stripping', label: 'Weather stripping' },
  { value: 'windows', label: 'Windows' },
  { value: 'operators', label: 'Operators' },
  { value: 'shafts', label: 'Shafts' },
  { value: 'struts', label: 'Struts' },
  { value: 'tracks', label: 'Tracks' },
  { value: 'replacement_panels', label: 'Replacement panels' },
];

const PANEL_POSITIONS = [
  { value: '', label: 'All panels' },
  { value: 'bottom', label: 'Bottom panels' },
  { value: 'intermediate', label: 'Intermediate panels' },
  { value: 'top', label: 'Top panels' },
];

function errorMessage(err) {
  const detail = err?.response?.data?.detail;
  if (typeof detail === 'string' && detail.trim()) return detail;
  if (err?.response?.status === 503) return 'Business Central is busy — retry';
  return 'Business Central is busy — retry';
}

function positionLabel(position) {
  if (position === 'bottom') return 'Bottom panel';
  if (position === 'intermediate') return 'Intermediate panel';
  if (position === 'top') return 'Top panel';
  return null;
}

export default function PartsCatalog() {
  const [parts, setParts] = useState([]);
  const [search, setSearch] = useState('');
  const [category, setCategory] = useState('weather_stripping');
  const [panelPosition, setPanelPosition] = useState('');
  const [loading, setLoading] = useState(false);
  const [pricingTier, setPricingTier] = useState(null);
  const [error, setError] = useState(null);
  const [addedItem, setAddedItem] = useState(null);
  const [count, setCount] = useState(0);
  const { addItem, addItems } = useCart();

  useEffect(() => { loadParts(); }, [category, panelPosition]);

  async function loadParts(query = search) {
    setLoading(true);
    setError(null);
    try {
      const params = { limit: 100 };
      if (category) params.category = category;
      if (category === 'replacement_panels' && panelPosition) params.panel_position = panelPosition;
      const res = query.trim()
        ? await catalogApi.search(query.trim(), params)
        : await catalogApi.browse(params);
      setParts(res.data.items || []);
      setPricingTier(res.data.pricing_tier);
      setCount(res.data.count || 0);
    } catch (e) {
      setParts([]);
      setCount(0);
      setError(errorMessage(e));
    }
    setLoading(false);
  }

  async function handleSearch(e) {
    e.preventDefault();
    loadParts(search);
  }

  async function addPanelPackage(part) {
    try {
      const res = await catalogApi.replacementPanelPackage(part.item_number, 1);
      addItems(res.data.cart_items || []);
      setAddedItem(part.item_number);
      setTimeout(() => setAddedItem(null), 2000);
    } catch (e) {
      setError(errorMessage(e));
    }
  }

  return (
    <div className="max-w-6xl mx-auto p-4 space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-gray-900">Catalog</h1>
          <p className="text-sm text-gray-500 mt-0.5">Live inventory priced for your account</p>
        </div>
        {pricingTier && (
          <span className="px-3 py-1 bg-blue-100 text-blue-800 rounded-full text-sm font-medium capitalize">
            {pricingTier} Tier
          </span>
        )}
      </div>

      <div className="flex flex-wrap gap-2">
        {CATEGORIES.map((c) => (
          <button
            key={c.value || 'all'}
            type="button"
            onClick={() => {
              setCategory(c.value);
              if (c.value !== 'replacement_panels') setPanelPosition('');
            }}
            className={`px-3 py-1.5 rounded-full text-sm font-medium border ${
              category === c.value
                ? 'bg-blue-600 text-white border-blue-600'
                : 'bg-white text-gray-700 border-gray-300 hover:border-gray-400'
            }`}
          >
            {c.label}
          </button>
        ))}
      </div>

      {category === 'replacement_panels' && (
        <div className="flex flex-wrap gap-2">
          {PANEL_POSITIONS.map((p) => (
            <button
              key={p.value || 'all-panels'}
              type="button"
              onClick={() => setPanelPosition(p.value)}
              className={`px-3 py-1 rounded-full text-xs font-medium border ${
                panelPosition === p.value
                  ? 'bg-slate-800 text-white border-slate-800'
                  : 'bg-white text-gray-600 border-gray-300'
              }`}
            >
              {p.label}
            </button>
          ))}
        </div>
      )}

      <form onSubmit={handleSearch} className="flex gap-2">
        <input
          type="text"
          value={search}
          onChange={e => setSearch(e.target.value)}
          placeholder="Search by part number or description..."
          className="flex-1 px-3 py-2 border border-gray-300 rounded-lg focus:ring-2 focus:ring-blue-500 focus:border-blue-500"
        />
        <button
          type="submit"
          className="px-4 py-2 bg-blue-600 text-white rounded-lg hover:bg-blue-700"
        >
          Search
        </button>
      </form>

      {error && (
        <div className="bg-amber-50 border border-amber-200 rounded-lg p-4 flex items-center justify-between gap-3">
          <p className="text-amber-900 text-sm">{error}</p>
          <button
            type="button"
            onClick={() => loadParts()}
            className="px-3 py-1.5 bg-amber-600 text-white rounded-lg text-sm hover:bg-amber-700"
          >
            Retry
          </button>
        </div>
      )}

      {loading ? (
        <div className="text-center py-8 text-gray-500">Loading inventory...</div>
      ) : !error && parts.length === 0 ? (
        <div className="text-center py-8 text-gray-500">
          No parts found. {search ? 'Try a different search term.' : 'This category has no matching inventory.'}
        </div>
      ) : !error ? (
        <div className="bg-white rounded-lg border overflow-hidden">
          <table className="min-w-full divide-y divide-gray-200">
            <thead className="bg-gray-50">
              <tr>
                <th className="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase">Part Number</th>
                <th className="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase">Description</th>
                <th className="px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase">Category</th>
                <th className="px-4 py-3 text-right text-xs font-medium text-gray-500 uppercase">Price</th>
                <th className="px-4 py-3 w-36"></th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-200">
              {parts.map(part => (
                <tr key={part.item_number} className="hover:bg-gray-50">
                  <td className="px-4 py-3 text-sm font-mono font-medium text-gray-900">{part.item_number}</td>
                  <td className="px-4 py-3 text-sm text-gray-600">
                    {part.description}
                    {part.is_bottom_panel && (
                      <span className="ml-2 inline-flex px-2 py-0.5 rounded-full text-[10px] font-semibold bg-indigo-100 text-indigo-800">
                        Bottom panel
                      </span>
                    )}
                    {!part.is_bottom_panel && positionLabel(part.panel_position) && (
                      <span className="ml-2 inline-flex px-2 py-0.5 rounded-full text-[10px] font-semibold bg-gray-100 text-gray-700">
                        {positionLabel(part.panel_position)}
                      </span>
                    )}
                  </td>
                  <td className="px-4 py-3 text-sm text-gray-600">{part.category_label || part.category}</td>
                  <td className="px-4 py-3 text-sm text-right text-gray-900">
                    {part.unit_price != null ? `$${Number(part.unit_price).toFixed(2)}` : '—'}
                  </td>
                  <td className="px-4 py-3 text-center">
                    {addedItem === part.item_number ? (
                      <span className="text-green-600 text-xs font-medium">Added!</span>
                    ) : part.category === 'replacement_panels' ? (
                      <button
                        onClick={() => addPanelPackage(part)}
                        className="px-3 py-1 text-xs bg-blue-600 text-white rounded hover:bg-blue-700"
                      >
                        Add package
                      </button>
                    ) : (
                      <button
                        onClick={() => {
                          addItem({
                            item_number: part.item_number,
                            description: part.description,
                            quantity: 1,
                            unit_price_estimate: part.unit_price,
                            source: 'catalog',
                          });
                          setAddedItem(part.item_number);
                          setTimeout(() => setAddedItem(null), 2000);
                        }}
                        className="px-3 py-1 text-xs bg-blue-600 text-white rounded hover:bg-blue-700"
                      >
                        Add to Cart
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {!error && <p className="text-xs text-gray-400">{count} results</p>}
    </div>
  );
}
