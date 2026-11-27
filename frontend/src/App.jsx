import { useCallback, useEffect, useState } from "react";
import { api as realApi } from "./api/client.js";
import Dashboard from "./pages/Dashboard.jsx";
import Login from "./pages/Login.jsx";
import { applyTheme } from "./lib/theme.js";

export default function App({ api = realApi }) {
  const [auth, setAuth] = useState({ loading: true, email: null, role: null, theme: "system", error: null });

  useEffect(() => {
    api
      .status()
      .then((s) => {
        const theme = s.theme ?? "system";
        if (s.authenticated) applyTheme(theme);
        setAuth({ loading: false, email: s.authenticated ? s.email : null, role: s.role ?? "member", theme, error: null });
      })
      .catch((e) => setAuth({ loading: false, email: null, role: null, theme: "system", error: e.message }));
  }, [api]);

  const signedOut = useCallback(
    () => setAuth({ loading: false, email: null, role: null, theme: "system", error: null }),
    []
  );
  const changeTheme = useCallback((theme) => {
    applyTheme(theme);
    setAuth((a) => ({ ...a, theme }));
  }, []);
  const logout = async () => {
    try {
      await api.logout();
    } finally {
      signedOut();
    }
  };

  if (auth.loading) return <p className="boot">Loading…</p>;
  if (!auth.email) return <Login loginUrl={api.loginUrl} error={auth.error} />;
  return (
    <Dashboard
      api={api}
      user={auth.email}
      role={auth.role}
      theme={auth.theme}
      onThemeChange={changeTheme}
      onUnauthorized={signedOut}
      onLogout={logout}
    />
  );
}
