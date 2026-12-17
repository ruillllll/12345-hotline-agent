"use client";

import { useCallback, useEffect, useState } from "react";
import { clearToken, me, type User } from "@/lib/api";
import { destinationForUser } from "@/lib/session-destination";
import Login from "@/components/Login";
import Chat from "@/components/Chat";
import AdminDashboard from "@/components/AdminDashboard";

export default function Home() {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  const destination = user ? destinationForUser(user) : null;

  useEffect(() => {
    me()
      .then(setUser)
      .catch(() => setUser(null))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    if (destination) window.location.replace(destination);
  }, [destination]);

  const onLogin = useCallback((u: User) => setUser(u), []);

  const onLogout = useCallback(() => {
    clearToken();
    setUser(null);
  }, []);

  if (loading || destination) {
    return (
      <div role="status" style={{ minHeight: "100dvh", display: "grid", placeContent: "center", color: "var(--muted)" }}>
        {loading ? "加载中…" : "正在打开工作台…"}
      </div>
    );
  }

  if (!user) {
    return <Login onLogin={onLogin} />;
  }

  if (user.role === "admin") {
    return <AdminDashboard user={user} onLogout={onLogout} />;
  }

  return <Chat user={user} onLogout={onLogout} />;
}
