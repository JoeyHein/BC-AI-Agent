import React from 'react'
import ReactDOM from 'react-dom/client'
import { applyLegacyCustomerPortalRedirect } from './utils/legacyHashRedirect'
import CustomerApp from './CustomerApp.jsx'
import './index.css'

applyLegacyCustomerPortalRedirect()

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <CustomerApp />
  </React.StrictMode>,
)
