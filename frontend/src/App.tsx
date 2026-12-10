import { Link, Navigate, Route, Routes } from "react-router-dom";
import { AuthGate } from "./auth";
import { ToastProvider } from "./components/toast";
import { AppShell } from "./layout/AppShell";
import { AlertsPage } from "./pages/AlertsPage";
import { AuditLogPage } from "./pages/AuditLogPage";
import { InventoryPage, OrdersPage, ProductsPage } from "./pages/CatalogPages";
import { EventsPage } from "./pages/EventsPage";
import { NotificationsPage } from "./pages/NotificationsPage";
import { OverviewPage } from "./pages/OverviewPage";
import { ReconciliationPage } from "./pages/ReconciliationPage";
import { ShopPage } from "./pages/ShopPage";

function NotFoundPage() {
  return <div className="not-found"><span>404</span><h1>Page not found</h1><p>The page you’re looking for doesn’t exist.</p><Link className="button button-primary" to="/">Back to overview</Link></div>;
}

export default function App() {
  return (
    <ToastProvider>
      <AuthGate>
        <Routes>
          <Route element={<AppShell />}>
            <Route index element={<OverviewPage />} />
            <Route path="products" element={<ProductsPage />} />
            <Route path="inventory" element={<InventoryPage />} />
            <Route path="orders" element={<OrdersPage />} />
            <Route path="events" element={<EventsPage />} />
            <Route path="alerts" element={<AlertsPage />} />
            <Route path="notifications" element={<NotificationsPage />} />
            <Route path="reconciliation" element={<ReconciliationPage />} />
            <Route path="shop" element={<ShopPage />} />
            <Route path="audit" element={<AuditLogPage />} />
            {/* V1 link */}
            <Route path="settings" element={<Navigate to="/shop" replace />} />
            <Route path="*" element={<NotFoundPage />} />
          </Route>
        </Routes>
      </AuthGate>
    </ToastProvider>
  );
}
