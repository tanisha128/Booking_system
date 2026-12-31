import { QueryClientProvider } from "@tanstack/react-query";
import type { QueryClient } from "@tanstack/react-query";
import { Suspense, lazy } from "react";
import type { ReactNode } from "react";
import {
  BrowserRouter,
  Navigate,
  Outlet,
  Route,
  Routes,
  useLocation,
} from "react-router";

import { createQueryClient } from "./api/queryClient";
import { AuthProvider } from "./auth/AuthProvider";
import { canManage, useAuth, useSignedIn } from "./auth/session";
import { Layout } from "./components/Layout";
import { Button, Empty, ErrorNotice, Loading } from "./components/ui";
import { BookingsPage } from "./pages/BookingsPage";
import { CallDetailPage } from "./pages/CallDetailPage";
import { CallsPage } from "./pages/CallsPage";
import { ChangeRequestsPage } from "./pages/ChangeRequestsPage";
import { HandoffsPage } from "./pages/HandoffsPage";
import { LandingPage } from "./pages/LandingPage";
import { LoginPage } from "./pages/LoginPage";
import { MessagesPage } from "./pages/MessagesPage";
import { SettingsPage } from "./pages/SettingsPage";
import { SignupPage } from "./pages/SignupPage";
import { TestCallPage } from "./pages/TestCallPage";

// The charts library is most of the bundle and only the overview uses it, so staff, who
// never see the overview, never download it.
const OverviewPage = lazy(() =>
  import("./pages/OverviewPage").then((module) => ({
    default: module.OverviewPage,
  })),
);

/** Everything the app needs around it. Tests use this with their own router. */
export function Providers({
  client,
  children,
}: {
  client: QueryClient;
  children: ReactNode;
}) {
  return (
    <QueryClientProvider client={client}>
      <AuthProvider>{children}</AuthProvider>
    </QueryClientProvider>
  );
}

function RequireLogin() {
  const { state } = useAuth();
  const location = useLocation();
  if (state.status === "signed-out") {
    // Visitors who are not signed in see what the product is; any other page asks for a login.
    if (location.pathname === "/") return <LandingPage />;
    return (
      <Navigate
        to="/login"
        replace
        state={{ from: location.pathname + location.search }}
      />
    );
  }
  if (state.status === "loading")
    return <Loading label="Loading your clinic…" />;
  if (state.status === "unreachable") {
    return (
      <div className="mx-auto max-w-md p-6">
        <ErrorNotice error={null} retry={state.retry} />
      </div>
    );
  }
  return <Layout />;
}

function ManagersOnly() {
  const me = useSignedIn();
  if (!canManage(me.role)) return <Navigate to="/bookings" replace />;
  return <Outlet />;
}

function Home() {
  const me = useSignedIn();
  if (!canManage(me.role)) return <Navigate to="/bookings" replace />;
  return (
    <Suspense fallback={<Loading />}>
      <OverviewPage />
    </Suspense>
  );
}

function NotFound() {
  return (
    <div>
      <Empty>There is nothing at this address.</Empty>
      <div className="text-center">
        <Button
          onClick={() => {
            window.history.back();
          }}
        >
          Go back
        </Button>
      </div>
    </div>
  );
}

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route path="/signup" element={<SignupPage />} />
      <Route element={<RequireLogin />}>
        <Route index element={<Home />} />
        <Route path="bookings" element={<BookingsPage />} />
        <Route path="requests" element={<ChangeRequestsPage />} />
        <Route path="settings/*" element={<SettingsPage />} />
        <Route element={<ManagersOnly />}>
          <Route path="calls" element={<CallsPage />} />
          <Route path="calls/:callId" element={<CallDetailPage />} />
          <Route path="handoffs" element={<HandoffsPage />} />
          <Route path="test-call" element={<TestCallPage />} />
          <Route path="messages" element={<MessagesPage />} />
        </Route>
        <Route path="*" element={<NotFound />} />
      </Route>
    </Routes>
  );
}

const client = createQueryClient();

export function App() {
  return (
    <Providers client={client}>
      <BrowserRouter>
        <AppRoutes />
      </BrowserRouter>
    </Providers>
  );
}
