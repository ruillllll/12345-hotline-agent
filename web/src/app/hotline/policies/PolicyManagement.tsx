"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import Image from "next/image";
import { hotlineLabel, matterLabel } from "@/lib/hotline-labels";
import Icon from "@/components/Icon";
import { clearToken, login, me, setToken, type User } from "@/lib/api";
import {
  policyRequest, PolicyRequestError,
  type IntakeDetail, type IntakeRow, type IntakeStatus, type PolicyAccess, type PolicyAssignment,
} from "@/lib/gov12345-policy";
import PolicyEditor from "./PolicyEditor";
import styles from "./policies.module.css";

const STATUS: Record<IntakeStatus, string> = {
  in_review: "待审核", approved: "已通过", rejected: "已驳回", published: "已发布",
};
const KIND = { law: "法律", regulation: "法规规章", policy: "政策文件", interpretation: "政策解读" };
const LEVEL = { national: "国家", province: "省", city: "市", county: "区县", street: "街道" };

function readableTime(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("zh-CN", { hour12: false });
}

function SourceLink({ value }: { value: string }) {
  try {
    const url = new URL(value);
    if (url.protocol === "https:" && !url.username && !url.password) {
      return <a href={url.href} target="_blank" rel="noreferrer">{value} ↗</a>;
    }
  } catch {
    // The persisted link is displayed as text if it cannot be safely opened.
  }
  return <span>{value}</span>;
}

function PolicyDetail({ detail, status, assignment, currentUserId, indexConfigured, busy, onDecision }: {
  detail: IntakeDetail;
  status: IntakeStatus;
  assignment: PolicyAssignment;
  currentUserId: string;
  indexConfigured: boolean;
  busy: boolean;
  onDecision: (operation: "approve" | "reject" | "publish") => void;
}) {
  const [verified, setVerified] = useState(false);
  const { policy, version, clauses, source_text: sourceText } = detail.manifest;
  const sameSubmitter = currentUserId === detail.submitted_by;
  return <section className={styles.panel} aria-labelledby="policy-detail-heading">
    <span className={styles.badge + " " + styles[status]}>{STATUS[status]}</span>
    <h2 id="policy-detail-heading">{policy.title}</h2>
    <p className={styles.description}>提交人 {hotlineLabel(detail.submitted_by)} · {readableTime(detail.submitted_at)}</p>
    <dl className={styles.details}>
      <div><dt>发布机关</dt><dd>{policy.issuing_authority}</dd></div>
      <div><dt>文号</dt><dd>{policy.document_number || "未填写"}</dd></div>
      <div><dt>文件类型与层级</dt><dd>{KIND[policy.kind]} · {LEVEL[policy.level]}</dd></div>
      <div><dt>政策标识</dt><dd>{policy.id}</dd></div>
      <div><dt>发布日期</dt><dd>{version.published_on}</dd></div>
      <div><dt>生效区间</dt><dd>{version.effective_from} 起{version.effective_to ? "，" + version.effective_to + " 失效" : ""}</dd></div>
      <div><dt>版本</dt><dd>{version.version} · {version.id}</dd></div>
      <div><dt>前版标识</dt><dd>{version.supersedes_version_id || "首版"}</dd></div>
      <div className={styles.wide}><dt>官方来源</dt><dd><SourceLink value={version.source_url} /></dd></div>
      <div className={styles.wide}><dt>适用范围</dt><dd>{policy.applicable_region_codes.map(hotlineLabel).join("、")} · {hotlineLabel(policy.business_line)} · {hotlineLabel(policy.department_id)} · {policy.matter_codes.map(hotlineLabel).join("、")}</dd></div>
      {policy.interpretation_authority && <div><dt>解释机关</dt><dd>{policy.interpretation_authority}</dd></div>}
    </dl>
    <details className={styles.sourceDetails}>
      <summary>查看原文快照 · {sourceText.length.toLocaleString()} 字</summary>
      <pre className={styles.source}>{sourceText}</pre>
      <p className={styles.hash}>文本校验值 SHA-256 {version.source_sha256}</p>
    </details>
    <section className={styles.section}>
      <h3>条款核对 · {clauses.length} 条</h3>
      <div className={styles.clauses}>{clauses.map((clause) => <article key={clause.id} className={styles.clause}>
        <h3>{clause.locator}{clause.page ? " · 第 " + clause.page + " 页" : ""}</h3>
        <p className={styles.quote}>{clause.text}</p>
      </article>)}</div>
    </section>
    {detail.review && <div className={styles.section}>
      <h3>审核记录</h3>
      <p className={styles.description}>
        {hotlineLabel(detail.review.reviewed_by)} · {readableTime(detail.review.reviewed_at)} · {detail.review.decision === "approved" ? "通过" : "驳回"}
      </p>
    </div>}
    {status === "in_review" && assignment.can_review && <section className={styles.section}>
      <h3>独立审核</h3>
      {sameSubmitter ? <p className={styles.notice}>请由另一位有审核授权的人员核对并作出决定。</p> : <>
        <label className={styles.checkbox}>
          <input type="checkbox" checked={verified} disabled={busy} onChange={(event) => setVerified(event.target.checked)} />
          <span>我已核对官方来源、原文与条款位置，并确认适用范围和日期。</span>
        </label>
        <div className={styles.actions}>
          <button className={styles.button} disabled={busy || !verified} onClick={() => onDecision("approve")}>审核通过</button>
          <button className={styles.danger} disabled={busy} onClick={() => onDecision("reject")}>驳回</button>
        </div>
      </>}
    </section>}
    {status === "approved" && assignment.can_submit && <section className={styles.section}>
      <h3>发布到坐席知识库</h3>
      <p className={styles.description}>发布会核验版本和生效日期，并更新可检索的政策条款。</p>
      {!indexConfigured && <p className={styles.notice}>发布索引尚未就绪，请联系管理员配置后刷新页面。</p>}
      <div className={styles.actions}>
        <button className={styles.button} disabled={busy || !indexConfigured} onClick={() => onDecision("publish")}>发布政策</button>
      </div>
    </section>}
    {status === "published" && <p className={styles.success}>该版本已完成发布。坐席查询时会重新核验当前版本、生效日期与授权范围，历史版本或已失效条款会被筛除。</p>}
    {status === "rejected" && assignment.can_submit && <p className={styles.notice}>请核对材料后重新上传，提交时使用新的版本标识。</p>}
  </section>;
}

export default function PolicyManagement({ mode }: { mode?: "upload" | "review" }) {
  const heading = mode === "upload" ? "政策上传" : mode === "review" ? "政策审核" : "政策知识管理";
  const [user, setUser] = useState<User | null>(null);
  const [authLoading, setAuthLoading] = useState(true);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [access, setAccess] = useState<PolicyAccess | null>(null);
  const [accessLoading, setAccessLoading] = useState(false);
  const [assignmentId, setAssignmentId] = useState("");
  const [rows, setRows] = useState<IntakeRow[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [detail, setDetail] = useState<IntakeDetail | null>(null);
  const [newDocument, setNewDocument] = useState(mode === "upload");
  const [editorKey, setEditorKey] = useState(0);
  const [editorDirty, setEditorDirty] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [loadingRows, setLoadingRows] = useState(false);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const assignment = access?.assignments.find((item) => item.id === assignmentId);

  const signOut = useCallback(() => {
    clearToken();
    setUser(null);
    setAccess(null);
    setAssignmentId("");
    setRows([]);
    setSelectedId("");
    setDetail(null);
    setNewDocument(false);
    setEditorDirty(false);
    setMessage("");
    setPassword("");
  }, []);

  const reportError = useCallback((caught: unknown) => {
    if (caught instanceof PolicyRequestError && caught.status === 401) signOut();
    setError(caught instanceof Error ? caught.message : "操作未完成，请重试。");
  }, [signOut]);

  useEffect(() => {
    let active = true;
    me().then((current) => { if (active) setUser(current); })
      .catch(() => { if (active) setUser(null); })
      .finally(() => { if (active) setAuthLoading(false); });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (!user) return;
    let active = true;
    setAccessLoading(true);
    policyRequest<PolicyAccess>("/manage/assignments").then((result) => {
      if (!active) return;
      const assignments = result.assignments
        .filter((item) => mode === "upload" ? item.can_submit : mode === "review" ? item.can_review : true)
        .map((item) => ({
          ...item,
          can_submit: mode !== "review" && item.can_submit,
          can_review: mode !== "upload" && item.can_review,
        }));
      setAccess({ ...result, assignments });
      setAssignmentId((current) => assignments.some((item) => item.id === current) ? current : assignments[0]?.id ?? "");
    }).catch((caught: unknown) => { if (active) reportError(caught); })
      .finally(() => { if (active) setAccessLoading(false); });
    return () => { active = false; };
  }, [user, refresh, reportError, mode]);

  useEffect(() => {
    if (!user || !assignmentId) return;
    let active = true;
    setLoadingRows(true);
    policyRequest<IntakeRow[]>("/intake?assignment_id=" + encodeURIComponent(assignmentId)).then((result) => {
      if (active) setRows(mode === "review"
        ? [...result].sort((left, right) => Number(right.status === "in_review") - Number(left.status === "in_review"))
        : result);
    }).catch((caught: unknown) => { if (active) reportError(caught); })
      .finally(() => { if (active) setLoadingRows(false); });
    return () => { active = false; };
  }, [user, assignmentId, refresh, reportError, mode]);

  useEffect(() => {
    if (!user || !assignmentId || !selectedId) return;
    let active = true;
    setLoadingDetail(true);
    setDetail(null);
    policyRequest<IntakeDetail>("/intake/" + encodeURIComponent(selectedId) + "?assignment_id=" + encodeURIComponent(assignmentId)).then((result) => {
      if (active) setDetail(result);
    }).catch((caught: unknown) => { if (active) reportError(caught); })
      .finally(() => { if (active) setLoadingDetail(false); });
    return () => { active = false; };
  }, [user, assignmentId, selectedId, refresh, reportError]);

  async function authenticate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const result = await login(username.trim(), password);
      setToken(result.token);
      setUser(result.user);
      setNewDocument(mode === "upload");
      setPassword("");
    } catch (caught) {
      reportError(caught);
    } finally {
      setBusy(false);
    }
  }

  function canLeaveEditor() {
    if (editorDirty && !window.confirm("当前上传材料尚未提交，离开会丢弃这份草稿。确定继续吗？")) return false;
    setEditorDirty(false);
    return true;
  }

  function changeAssignment(id: string) {
    if (!canLeaveEditor()) return;
    setAssignmentId(id);
    setRows([]);
    setSelectedId("");
    setDetail(null);
    setNewDocument(mode === "upload");
    setError("");
    setMessage("");
  }

  async function decision(operation: "approve" | "reject" | "publish") {
    if (!detail || busy) return;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const publishing = operation === "publish";
      await policyRequest("/intake/" + encodeURIComponent(detail.manifest.version.id) + (publishing ? "/publish" : "/review"), {
        method: "POST",
        body: JSON.stringify({
          assignment_id: assignmentId,
          ...(publishing ? {} : { approve: operation === "approve", verified_official_source: operation === "approve" }),
        }),
      });
      setMessage(publishing ? "政策已发布。" : operation === "approve" ? "审核通过，请由有发布权限的人员完成发布。" : "已驳回该版本。");
      setRefresh((current) => current + 1);
    } catch (caught) {
      reportError(caught);
    } finally {
      setBusy(false);
    }
  }

  const selected = rows.find((row) => row.version_id === selectedId);
  return <>
    <header className={styles.header}>
      <div className={styles.brand}>
        <Image src="/hotline.svg" alt="" width={36} height={36} />
        12345 热线政策助手
      </div>
      {user && <div className={styles.account}>
        <span>{user.name || user.username}</span>
        <button className={styles.secondary} disabled={busy} onClick={() => {
          if (canLeaveEditor()) {
            signOut();
            window.location.replace("/");
          }
        }}><Icon name="logout" size={16} />退出登录</button>
      </div>}
    </header>
    <main className={styles.page}>
      <div className={styles.pageHeading}>
        <div>
          <h1>{heading}</h1>
          <p>{mode === "review" ? "核对政策原文、适用范围和生效日期，完成独立审核。"
            : "上传公开政策文件，经独立审核后发布到坐席知识库。"}</p>
        </div>
        <a href="/hotline/qa" className={styles.back} onClick={(event) => {
          if (!canLeaveEditor()) event.preventDefault();
        }}><Icon name="arrow" size={16} />返回政策问答</a>
      </div>
      {authLoading ? <div className={styles.loading} role="status">正在确认登录状态…</div> : !user ? <section className={styles.panel + " " + styles.login}>
        <h2>账号登录</h2>
        <p className={styles.description}>请使用具备政策提交或独立审核权限的账号。</p>
        <form onSubmit={(event) => void authenticate(event)}>
          <label className={styles.field}>账号
            <input required autoComplete="username" value={username} disabled={busy} onChange={(event) => setUsername(event.target.value)} />
          </label>
          <label className={styles.field}>密码
            <input required type="password" autoComplete="current-password" value={password} disabled={busy}
              onChange={(event) => setPassword(event.target.value)} />
          </label>
          {error && <p className={styles.error} role="alert">{error}</p>}
          <button className={styles.button} disabled={busy}>{busy ? "正在登录…" : "登录"}</button>
        </form>
      </section> : <>
        {error && <p className={styles.error} role="alert">{error}</p>}
        {message && <p className={styles.success} role="status">{message}</p>}
        {!access ? accessLoading ? <div className={styles.loading}>正在加载政策管理权限…</div> : <section className={styles.panel}>
          <h2>政策管理权限加载失败</h2>
          <p className={styles.description}>请核对服务状态和当前账号权限后重试。</p>
          <div className={styles.actions}><button className={styles.secondary} onClick={() => setRefresh((current) => current + 1)}>重新加载</button></div>
        </section> : !access.assignments.length ? <section className={styles.panel}>
          <h2>当前账号暂无{mode === "upload" ? "政策上传" : mode === "review" ? "政策审核" : "政策管理"}事项</h2>
          <p className={styles.description}>请使用具备对应事项授权的账号，或联系管理员配置权限。</p>
        </section> : <>
          <section className={styles.toolbar}>
            <div><label>管理事项
              <select value={assignmentId} disabled={busy} onChange={(event) => changeAssignment(event.target.value)}>
                {access.assignments.map((item) => <option key={item.id} value={item.id}>{item.id === "wuhu-policy" ? matterLabel(item) : hotlineLabel(item.matter_code) + " · " + item.id}</option>)}
              </select>
            </label>
            {assignment && <div className={styles.scope}>
              <span>适用地域<b>{hotlineLabel(assignment.scope.region_code)}</b></span>
              <span>条线<b>{hotlineLabel(assignment.scope.business_line)}</b></span>
              <span>部门<b>{hotlineLabel(assignment.scope.department_id)}</b></span>
            </div>}</div>
            {assignment?.can_submit && <button className={styles.button} disabled={busy} onClick={() => {
              if (!canLeaveEditor()) return;
              setNewDocument(true); setSelectedId(""); setDetail(null); setEditorKey((current) => current + 1); setError(""); setMessage("");
            }}><Icon name="upload" size={17} />上传政策</button>}
          </section>
          {!access.index_configured && <p className={styles.notice}>发布索引尚未就绪。您可以提交材料和审核，发布前请联系管理员完成配置。</p>}
          <div className={styles.layout}>
            <aside className={styles.list} aria-label="政策清单">
              <div className={styles.listHeader}>
                <h2>{mode === "review" ? "审核队列" : "提交记录"}
                  {!loadingRows && <span>{rows.length}</span>}
                </h2>
                <button disabled={busy || loadingRows} onClick={() => setRefresh((current) => current + 1)}>
                  <Icon name="refresh" size={15} />刷新
                </button>
              </div>
              <div className={styles.listRows}>
                {loadingRows ? <p className={styles.empty}>正在加载…</p> : !rows.length ? <p className={styles.empty}>该事项下暂无政策提交。</p> : rows.map((row) =>
                  <button key={row.version_id} disabled={busy} className={styles.listRow + (selectedId === row.version_id ? " " + styles.selected : "")}
                    aria-pressed={selectedId === row.version_id} onClick={() => {
                      if (!canLeaveEditor()) return;
                      setSelectedId(row.version_id); setNewDocument(false); setError(""); setMessage("");
                    }}>
                    <strong>{row.title}</strong>
                    <small>{row.version_id}</small>
                    <span className={styles.rowMeta}>
                      <span className={styles.badge + " " + styles[row.status]}>{STATUS[row.status]}</span>
                      {readableTime(row.submitted_at)}
                    </span>
                  </button>)}
              </div>
            </aside>
            {newDocument && assignment?.can_submit ? <PolicyEditor key={assignment.id + "-" + editorKey} assignment={assignment}
              onBusyChange={setBusy} onDirtyChange={setEditorDirty} onError={reportError} onSubmitted={(id) => {
                setEditorDirty(false);
                setSelectedId(id); setNewDocument(false); setRefresh((current) => current + 1);
                setMessage("材料已提交，等待另一位授权人员独立审核。");
              }} /> : selectedId && loadingDetail ? <section className={styles.panel}><p className={styles.loading}>正在加载政策详情…</p></section>
              : detail && assignment ? <PolicyDetail key={detail.manifest.version.id + "-" + refresh} detail={detail}
                status={selected?.status ?? "in_review"} assignment={assignment} currentUserId={user.id}
                indexConfigured={access.index_configured} busy={busy} onDecision={(operation) => void decision(operation)} />
                : <section className={styles.panel}><div className={styles.placeholder}>
                  <Icon name={assignment?.can_submit ? "file" : "review"} size={32} />
                  <h2>{assignment?.can_submit ? "政策详情" : "政策审核详情"}</h2>
                  <p className={styles.description}>
                    {assignment?.can_submit ? "上传政策原文，或选择一条提交记录查看详情。" : "从审核队列选择政策，核对原文和适用范围。"}
                  </p>
                </div></section>}
          </div>
        </>}
      </>}
    </main>
  </>;
}
