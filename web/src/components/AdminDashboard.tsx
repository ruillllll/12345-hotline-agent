"use client";

import { useCallback, useEffect, useState } from "react";
import { dashboard, type Dashboard, type User } from "@/lib/api";
import Icon, { type IconName } from "./Icon";
import styles from "./admin/admin.module.css";
import OverviewPanel from "./admin/OverviewPanel";
import DeptPanel from "./admin/DeptPanel";
import ReviewPanel from "./admin/ReviewPanel";
import LoopPanel from "./admin/LoopPanel";
import AgentPanel from "./admin/AgentPanel";
import InsightsPanel from "./admin/InsightsPanel";

type Tab = "overview" | "dept" | "review" | "loop" | "insights" | "agent";
const TABS: { key: Tab; label: string; sub: string; icon: IconName }[] = [
  { key: "overview", label: "运行概览", sub: "热线问答数据与审核进度", icon: "grid" },
  { key: "dept", label: "政策知识库", sub: "管理部门与政策文件", icon: "building" },
  { key: "review", label: "答复审核", sub: "核对问答与引用依据", icon: "review" },
  { key: "loop", label: "反馈与优化", sub: "分析反馈和发布策略", icon: "loop" },
  { key: "insights", label: "记忆与实验", sub: "查看记忆与灰度实验", icon: "brain" },
  { key: "agent", label: "部门 Agent", sub: "查看配置与审核结果", icon: "agent" },
];

export default function AdminDashboard({ user, onLogout }: { user: User; onLogout: () => void }) {
  const [tab, setTab] = useState<Tab>("overview");
  const [data, setData] = useState<Dashboard | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [sideOpen, setSideOpen] = useState(false);
  const isSuper = !user.dept_id;

  const refresh = useCallback(async () => {
    try { setData(await dashboard()); setError(""); }
    catch (e) { setError(String(e instanceof Error ? e.message : e)); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { refresh(); }, [refresh]);
  const current = TABS.find(t => t.key === tab)!;

  return <div className={styles.wrap}>
    <aside className={`${styles.sidebar} ${sideOpen ? styles.sidebarMobileOpen : ""}`}>
      <div className={styles.brand}><span className={styles.brandSeal} aria-hidden="true"/><span><b>12345 热线政策助手</b><small>问答管理后台</small></span></div>
      <div className={styles.scopeCard}><span className={styles.scopeIcon}><Icon name={isSuper ? "shield" : "building"} size={17}/></span><span><b>{isSuper ? "全局管理" : "部门管理"}</b><small>{isSuper ? "管理所有部门的政策与策略" : `${user.dept_id} · 仅限本部门`}</small></span></div>
      <nav className={styles.nav}>{TABS.map(t => <button key={t.key} className={`${styles.navItem} ${tab === t.key ? styles.navActive : ""}`} onClick={() => {setTab(t.key);setSideOpen(false)}}>
        <span className={styles.navIcon}><Icon name={t.icon} size={18}/></span><span><b>{t.label}</b><small>{t.sub}</small></span>
        {t.key === "review" && (data?.pending_review_count || 0) > 0 && <em>{data!.pending_review_count}</em>}
      </button>)}</nav>
      <div className={styles.sidebarFoot}><button onClick={onLogout}><Icon name="logout" size={16}/>退出登录</button></div>
    </aside>
    {sideOpen && <button className={styles.backdrop} onClick={() => setSideOpen(false)} aria-label="关闭菜单"/>}
    <section className={styles.workspace}>
      <header className={styles.header}>
        <button className={styles.mobileMenu} aria-label="打开菜单" onClick={() => setSideOpen(true)}><Icon name="menu"/></button>
        <div><div className={styles.breadcrumb}>热线管理 / {isSuper ? "全局" : user.dept_id}</div><h1>{current.label}</h1><p>{current.sub}</p></div>
        <div className={styles.headerRight}><button className={styles.refreshBtn} aria-label="刷新数据" onClick={refresh}><Icon name="refresh" size={16}/>刷新数据</button><div className={styles.avatar}>{user.name.slice(0,1)}</div><div className={styles.userInfo}><b>{user.name}</b><small>{isSuper ? "超级管理员" : "部门管理员"}</small></div></div>
      </header>
      <main className={styles.body}>
        {error && <div className={styles.errorBanner}><Icon name="shield" size={17}/>{error}</div>}
        {loading || !data ? <div className={styles.loading}><span/><b>正在加载热线问答数据</b><small>读取政策、记忆与策略状态</small></div> : <>
          {tab === "overview" && <OverviewPanel data={data} refresh={refresh}/>}
          {tab === "dept" && <DeptPanel data={data} refresh={refresh} user={user}/>}
          {tab === "review" && <ReviewPanel data={data} refresh={refresh}/>}
          {tab === "loop" && <LoopPanel data={data} refresh={refresh} user={user}/>}
          {tab === "insights" && <InsightsPanel user={user}/>}
          {tab === "agent" && <AgentPanel data={data}/>}
        </>}
      </main>
    </section>
  </div>;
}
