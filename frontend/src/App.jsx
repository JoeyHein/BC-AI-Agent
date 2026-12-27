import { BrowserRouter as Router, Navigate, Routes, Route, useLocation } from 'react-router-dom'
import { AuthProvider, useAuth } from './contexts/AuthContext'
import StaffShell from './components/StaffShell'
import ProtectedRoute from './components/ProtectedRoute'
import Login from './components/Login'
import Dashboard from './components/Dashboard'
import ReviewQueue from './components/ReviewQueue'
import QuoteDetail from './components/QuoteDetail'
import Analytics from './components/Analytics'
import EmailSettings from './components/EmailSettings'
import DoorConfigurator from './components/DoorConfigurator'
import SpringQuoteBuilder from './components/SpringQuoteBuilder'
import CustomerManagement from './components/CustomerManagement'
import ProductionTracker from './components/ProductionTracker'
import OrderManagement from './components/OrderManagement'
import ChatBox from './components/Chat/ChatBox'
import SettingsPage from './components/Settings/SettingsPage'
import InstallReferralQueue from './components/InstallReferralQueue'
import WeeklyEmail from './components/WeeklyEmail'
import BusinessDashboard from './components/BusinessDashboard'
import UpwardorPlan from './components/UpwardorPlan'
import FreightEstimatePage from './components/FreightEstimate'
import CustomerDetail from './components/CustomerDetail'
import QuoteLeads from './components/QuoteLeads'
import QuoteSearch from './components/QuoteSearch'
import QuotingAnalytics from './pages/QuotingAnalytics'
import OrderAgeTracker from './pages/OrderAgeTracker'
import PurchasingDashboard from './components/Purchasing/PurchasingDashboard'
import OpsDispatch from './pages/OpsDispatch'
import CutWorkOrders from './components/Purchasing/CutWorkOrders'
import { ResetPassword, SetupAccount } from './components/SetupAccount'
import { showChat, showDashboard } from './utils/access'
import ShopTvBoard from './components/ShopTvBoard'
import OrderBoard from './components/OrderBoard'
import DelayAlerts from './components/DelayAlerts'
import GuardianInventory from './components/GuardianInventory'
import GuardianInventoryTv from './components/GuardianInventoryTv'

function HomeGate() {
  const { user, loading, can } = useAuth()
  if (loading) {
    return (
      <div className="flex justify-center items-center h-64">
        <div className="text-gray-500">Loading...</div>
      </div>
    )
  }
  if (!user) return <Navigate to="/login" replace />
  if (showDashboard(user)) return <Dashboard />
  if (can('configurator.use') || can('quotes.edit')) return <Navigate to="/door-configurator" replace />
  return (
    <div className="bg-white shadow rounded-lg p-6">
      <h1 className="text-xl font-semibold text-gray-900">Welcome</h1>
      <p className="mt-2 text-sm text-gray-600">Your login does not include the dashboard. Use the menu for the pages you can open.</p>
    </div>
  )
}

function AppContent() {
  const { user, isAuthenticated } = useAuth()
  const location = useLocation()
  const shopTv = location.pathname === '/shop-tv'
  const orderTv = location.pathname === '/order-board/tv'
  const guardianTv = location.pathname === '/guardian-inventory/tv'
  const orderDesk = location.pathname === '/order-board'
  const sampleDesk = import.meta.env.DEV && orderDesk && new URLSearchParams(location.search).get('sample') === '1'

  // Handler for when chat actions are taken (refresh data as needed)
  const handleChatAction = (actions) => {
    // Actions like scheduling might need data refresh
    // Components using react-query will auto-refresh on focus
    // This handler can be extended for additional refresh logic
    console.log('Chat actions taken:', actions)
  }

  return (
    <div className={shopTv ? 'h-screen overflow-hidden bg-[#071629]' : orderTv || guardianTv ? 'h-screen overflow-hidden bg-slate-100' : 'min-h-screen bg-gray-100'}>
      <StaffShell>
      <main className={shopTv || orderTv || guardianTv ? 'h-screen overflow-hidden' : orderDesk ? 'w-full px-3 py-4 sm:px-4 lg:px-6' : 'max-w-7xl mx-auto py-6 sm:px-6 lg:px-8'}>
        <Routes>
          <Route path="/login" element={<Login />} />
          <Route path="/setup" element={<SetupAccount />} />
          <Route path="/reset-password" element={<ResetPassword />} />

          {/* Protected routes */}
          <Route path="/" element={<HomeGate />} />

          <Route path="/reviews" element={
            <ProtectedRoute permission="quotes.view">
              <ReviewQueue />
            </ProtectedRoute>
          } />

          <Route path="/reviews/:id" element={
            <ProtectedRoute permission="quotes.edit">
              <QuoteDetail />
            </ProtectedRoute>
          } />

          <Route path="/analytics" element={
            <ProtectedRoute anyOf={['quotes.view', 'sales_orders.view']}>
              <Analytics />
            </ProtectedRoute>
          } />
          <Route path="/analytics/quoting" element={
            <ProtectedRoute permission="quotes.view">
              <QuotingAnalytics />
            </ProtectedRoute>
          } />
          <Route path="/analytics/order-age" element={
            <ProtectedRoute permission="sales_orders.view">
              <OrderAgeTracker />
            </ProtectedRoute>
          } />

          <Route path="/door-configurator" element={
            <ProtectedRoute anyOf={['configurator.use', 'quotes.edit']}>
              <DoorConfigurator />
            </ProtectedRoute>
          } />

          <Route path="/spring-builder" element={
            <ProtectedRoute anyOf={['configurator.use', 'quotes.edit']}>
              <SpringQuoteBuilder />
            </ProtectedRoute>
          } />

          <Route path="/settings" element={
            <ProtectedRoute anyOf={['settings.view', 'pricing.edit', 'users.view', 'inventory.view', 'purchase_orders.view']}>
              <SettingsPage />
            </ProtectedRoute>
          } />

          <Route path="/settings/email" element={
            <ProtectedRoute permission="settings.view">
              <EmailSettings />
            </ProtectedRoute>
          } />

          <Route path="/business" element={
            <ProtectedRoute anyOf={['users.manage', 'quotes.edit', 'sales_orders.edit', 'purchase_orders.view', 'sales_orders.view']}>
              <BusinessDashboard />
            </ProtectedRoute>
          } />
          <Route path="/business/freight" element={
            <ProtectedRoute anyOf={['users.manage', 'quotes.edit', 'sales_orders.edit', 'purchase_orders.view', 'sales_orders.view', 'configurator.use']}>
              <FreightEstimatePage />
            </ProtectedRoute>
          } />
          <Route path="/business/upwardor" element={
            <ProtectedRoute anyOf={['users.manage', 'quotes.edit', 'sales_orders.edit', 'purchase_orders.view', 'sales_orders.view']}>
              <UpwardorPlan />
            </ProtectedRoute>
          } />

          <Route path="/customers" element={
            <ProtectedRoute permission="customers.view">
              <CustomerManagement />
            </ProtectedRoute>
          } />

          <Route path="/customers/:id" element={
            <ProtectedRoute permission="customers.view">
              <CustomerDetail />
            </ProtectedRoute>
          } />

          <Route path="/orders" element={
            <ProtectedRoute permission="sales_orders.view">
              <OrderManagement />
            </ProtectedRoute>
          } />

          <Route path="/quotes" element={
            <ProtectedRoute permission="quotes.view">
              <QuoteSearch />
            </ProtectedRoute>
          } />

          <Route path="/leads" element={
            <ProtectedRoute permission="quotes.view">
              <QuoteLeads />
            </ProtectedRoute>
          } />

          <Route path="/install-referrals" element={
            <ProtectedRoute permission="customers.view">
              <InstallReferralQueue />
            </ProtectedRoute>
          } />

          <Route path="/production" element={
            <ProtectedRoute permission="production.view">
              <ProductionTracker />
            </ProtectedRoute>
          } />

          <Route path="/purchasing" element={
            <ProtectedRoute permission="purchase_orders.view">
              <PurchasingDashboard />
            </ProtectedRoute>
          } />

          <Route path="/ops-dispatch" element={
            <ProtectedRoute anyOf={['purchase_orders.view', 'production.view', 'sales_orders.view']}>
              <OpsDispatch />
            </ProtectedRoute>
          } />

          <Route path="/cut-work-orders" element={
            <ProtectedRoute permission="production.view">
              <CutWorkOrders />
            </ProtectedRoute>
          } />

          <Route path="/weekly-email" element={
            <ProtectedRoute permission="users.manage">
              <WeeklyEmail />
            </ProtectedRoute>
          } />

          <Route path="/shop-tv" element={<ShopTvBoard />} />

          <Route path="/delay-alerts" element={
            <ProtectedRoute permission="sales_orders.view">
              <DelayAlerts />
            </ProtectedRoute>
          } />

          <Route path="/order-board" element={
            sampleDesk ? <OrderBoard /> : (
              <ProtectedRoute permission="sales_orders.view">
                <OrderBoard />
              </ProtectedRoute>
            )
          } />
          <Route path="/order-board/tv" element={<OrderBoard />} />

          <Route path="/guardian-inventory" element={
            <ProtectedRoute anyOf={['inventory.view', 'receiving.view']}>
              <GuardianInventory />
            </ProtectedRoute>
          } />
          <Route path="/guardian-inventory/tv" element={<GuardianInventoryTv />} />
        </Routes>
      </main>
      </StaffShell>

      {/* Global AI Chat Box - only visible when authenticated */}
      {isAuthenticated && showChat(user) && !shopTv && !orderTv && !guardianTv && <ChatBox onAction={handleChatAction} />}
    </div>
  )
}

function App() {
  return (
    <Router>
      <AuthProvider>
        <AppContent />
      </AuthProvider>
    </Router>
  )
}

export default App
