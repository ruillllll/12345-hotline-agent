"use client";

import { useEffect, useRef, useState } from "react";
import { login, setToken, type User } from "@/lib/api";
import Icon from "./Icon";
import styles from "./Login.module.css";

const LOCAL_DEMOS = [
  { label: "热线坐席", user: "hotline_operator", icon: "chat" },
  { label: "政策上传员", user: "policy_admin", icon: "upload" },
  { label: "政策审核员", user: "policy_reviewer", icon: "review" },
] as const;

export default function Login({ onLogin }: { onLogin: (user: User) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [demoMode, setDemoMode] = useState<"pending" | "local" | "standard" | "unavailable">("pending");
  const [fillingAccount, setFillingAccount] = useState<string | null>(null);
  const requestInFlight = useRef(false);

  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 5000);
    async function checkAccounts() {
      try {
        const response = await fetch("/local-demo-accounts", { cache: "no-store", signal: controller.signal });
        if (response.status === 404) {
          if (active) setDemoMode("standard");
          return;
        }
        if (!response.ok) throw new Error("unavailable");
        const result = await response.json() as { enabled?: boolean };
        if (result.enabled !== true && result.enabled !== false) throw new Error("invalid");
        if (active) setDemoMode(result.enabled ? "local" : "standard");
      } catch {
        if (active) setDemoMode("unavailable");
      } finally {
        window.clearTimeout(timer);
      }
    }
    void checkAccounts();
    return () => { active = false; window.clearTimeout(timer); controller.abort(); };
  }, []);

  async function fillLocalAccount(selected: string) {
    if (requestInFlight.current) return;
    requestInFlight.current = true;
    setFillingAccount(selected);
    setError("");
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 8000);
    try {
      const response = await fetch("/local-demo-accounts", {
        method: "POST", cache: "no-store", signal: controller.signal,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username: selected }),
      });
      if (!response.ok) throw new Error("本地演示账号暂不可用，请手动输入或稍后重试。");
      const result = await response.json() as { username?: unknown; password?: unknown };
      if (result.username !== selected || typeof result.password !== "string" || !result.password) {
        throw new Error("未取得有效的本地演示账号，请手动输入或稍后重试。");
      }
      setUsername(selected);
      setPassword(result.password);
    } catch {
      setError("本地演示账号暂不可用，请手动输入或稍后重试。");
    } finally {
      window.clearTimeout(timer);
      requestInFlight.current = false;
      setFillingAccount(null);
    }
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (requestInFlight.current) return;
    requestInFlight.current = true;
    setError(""); setBusy(true);
    try {
      const res = await login(username.trim(), password);
      setToken(res.token);
      onLogin(res.user);
    } catch (err) { setError(String(err instanceof Error ? err.message : err)); }
    finally { requestInFlight.current = false; setBusy(false); }
  }

  const disabled = busy || fillingAccount !== null;
  return (
    <main className={styles.wrap}>
      <div className={styles.scene} aria-hidden="true" />
      <div className={styles.layout}>
        <section className={styles.story}>
          <h1>
            <span className={styles.number}>12345
              <svg viewBox="0 0 116 56" fill="none" stroke="currentColor" strokeWidth="5" strokeLinecap="round" aria-hidden="true">
                <path d="M4 26v4m9-10v16m9-23v30m9-22v14m9-25v36m9-42v48m9-35v22m9-26v30m9-22v14m9-17v20m9-14v8m9-6v4m9-3v2" />
              </svg>
            </span>
            热线政策助手
          </h1>
          <p>为政务服务便民热线坐席提供政策知识问答与办事指引</p>
          <ul className={styles.features}>
            <li><Icon name="search" />政策检索</li>
            <li><Icon name="chat" />多轮问答</li>
            <li><Icon name="shield" />原文核验</li>
          </ul>
        </section>
        <form className={styles.card} onSubmit={submit}>
          <div className={styles.cardHead}>
            <img width="44" height="44" src="/hotline.svg" alt="" />
            <h2>工作台登录</h2>
          </div>
          <label className={styles.field} htmlFor="account">账号</label>
          <div className={styles.inputWrap}>
            <Icon name="person" size={19} />
            <input id="account" required autoComplete="username" disabled={disabled} value={username}
              onChange={e => setUsername(e.target.value)} placeholder="请输入账号" />
          </div>
          <label className={styles.field} htmlFor="password">密码</label>
          <div className={styles.inputWrap}>
            <Icon name="lock" size={19} />
            <input id="password" required autoComplete="current-password" disabled={disabled}
              type={showPassword ? "text" : "password"} value={password}
              onChange={e => setPassword(e.target.value)} placeholder="请输入密码" />
            <button className={styles.eye} type="button" aria-label={showPassword ? "隐藏密码" : "显示密码"}
              onClick={() => setShowPassword(value => !value)}>
              <Icon name={showPassword ? "eyeOff" : "eye"} size={19} />
            </button>
          </div>
          {error && <p role="alert" className={styles.error}>{error}</p>}
          <button className={styles.submit} type="submit" disabled={disabled}>
            {busy ? "正在登录…" : fillingAccount ? "正在填入账号…" : "登录"}
          </button>
          {demoMode === "local" && <>
            <div className={styles.divider}>选择演示角色，自动填入账号和密码</div>
            <div className={styles.demoList}>
              {LOCAL_DEMOS.map(demo => (
                <button key={demo.user} type="button" className={styles.demo}
                  aria-pressed={username === demo.user} disabled={disabled}
                  onClick={() => { setShowPassword(false); void fillLocalAccount(demo.user); }}>
                  <Icon name={demo.icon} size={21}/>
                  {fillingAccount === demo.user ? "填入中…" : demo.label}
                </button>
              ))}
            </div>
          </>}
          {demoMode === "unavailable" && <p role="alert" className={styles.error}>演示账号暂不可用，请手动输入账号和密码。</p>}
        </form>
      </div>
    </main>
  );
}
