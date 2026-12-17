"use client";

import Link from "next/link";
import { matterLabel } from "@/lib/hotline-labels";
import Icon from "@/components/Icon";
import styles from "./desk.module.css";
import { useEffect, useState } from "react";
import { clearToken, getToken } from "@/lib/api";

type Assignment = { id: string; matter_code: string };
type Case = {
  id: string;
  session_id?: string;
  status: "recorded" | "draft" | "confirmed" | "submitted_local";
  revision: number;
  result: { action: string; message: string; citations: { clause_id: string; version_id: string }[] };
  draft: { summary: string; missing_fields: string[] } | null;
};

function signOut() {
  clearToken();
  window.location.replace("/");
}

async function desk<T>(path: string, method = "GET", body?: object): Promise<T> {
  const token = getToken();
  if (!token) {
    signOut();
    throw new Error("请先登录并取得政务坐席授权。");
  }
  const response = await fetch("/api/v1/gov12345" + path, {
    method,
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (response.status === 401) signOut();
  if (!response.ok) throw new Error(`操作未完成（${response.status}），请核对权限或刷新状态。`);
  return response.json() as Promise<T>;
}

export default function HotlinePage() {
  const [assignments, setAssignments] = useState<Assignment[]>([]);
  const [assignment, setAssignment] = useState("");
  const [sessionId, setSessionId] = useState<string>();
  const [text, setText] = useState("");
  const [summary, setSummary] = useState("");
  const [item, setItem] = useState<Case | null>(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    desk<Assignment[]>("/assignments").then((rows) => {
      setAssignments(rows);
      setAssignment((rows.find((row) => row.id === "wuhu-policy") ?? rows[0])?.id ?? "");
    }).catch((error: Error) => setMessage(error.message));
  }, []);

  async function perform(request: () => Promise<Case>) {
    setBusy(true);
    setMessage("");
    try {
      const result = await request();
      setItem(result);
      setSummary(result.draft?.summary ?? "");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "操作未完成。");
    } finally {
      setBusy(false);
    }
  }

  function transition(operation: string) {
    if (!item) return;
    const path = `/interactions/${item.id}/${operation === "edit" ? "draft" : operation}`;
    void perform(() => desk(path, operation === "edit" ? "PATCH" : "POST", {
      revision: item.revision, ...(operation === "edit" ? { summary } : {}),
    }));
  }

  function resetConversation() {
    setSessionId(undefined);
    setText("");
    setSummary("");
    setItem(null);
    setMessage("");
  }

  return (
    <main className={styles.page}>
      <header className={styles.header}>
        <div className={styles.brand}>
          <img src="/hotline.svg" alt="" width="36" height="36" />
          12345 热线政策助手
        </div>
        <nav aria-label="工作台导航">
          <Link href="/hotline/qa"><Icon name="chat" size={16} />政策问答</Link>
          <Link href="/hotline/policies"><Icon name="file" size={16} />政策管理</Link>
          <button type="button" className={styles.secondary} onClick={signOut}>
            <Icon name="logout" size={16} />退出登录
          </button>
        </nav>
      </header>
      <div className={styles.workspace}>
        <h1>坐席工作台</h1>
        <p>记录来电诉求，核对答复依据。工单经坐席确认后可提交至内部待分办队列。</p>
        <aside><Icon name="shield" />如有即时危险，请直接联系相应紧急渠道（110 治安、119 消防、120 医疗急救）。</aside>
        <div className={styles.columns}>
          <section className={styles.panel}>
            <div className={styles.row}>
              <h2><Icon name="chat" />来电受理</h2>
              {sessionId && <button type="button" className={styles.secondary} disabled={busy} onClick={resetConversation}>
                <Icon name="plus" size={16} />新会话
              </button>}
            </div>
            <label>授权事项 <select disabled={busy} value={assignment} onChange={(event) => {
              setAssignment(event.target.value);
              resetConversation();
            }}>
              {!assignments.length && <option value="">暂无可用事项</option>}
              {assignments.map((row) => <option key={row.id} value={row.id}>{matterLabel(row)}</option>)}
            </select></label>
            <form onSubmit={(event) => {
              event.preventDefault();
              void perform(async () => {
                const started = await desk<Case>("/interactions", "POST", { assignment_id: assignment, text, session_id: sessionId });
                if (started.session_id) setSessionId(started.session_id);
                setText("");
                return started;
              });
            }}>
              <label>{sessionId ? "诉求或追问" : "来电诉求"} <textarea rows={7} placeholder="请描述事项、所在地区和具体问题，避免填写无关个人信息。" disabled={busy} value={text} maxLength={2000}
                onChange={(event) => setText(event.target.value)} /></label>
              <div className={styles.row}><small>{text.length} / 2000</small>
                <button disabled={busy || !assignment || !text.trim()}><Icon name="spark" size={16} />{busy ? "处理中…" : "分析诉求"}</button>
              </div>
            </form>
            {message && <p role="status" className={styles.error}>{message}</p>}
          </section>
          <section className={styles.panel} aria-live="polite">
            <div className={styles.row}>
              <h2><Icon name="review" />答复与工单</h2>
              {item && <span className={styles.status}>
                {{ recorded: "已记录", draft: "待确认", confirmed: "已确认", submitted_local: "内部待分办" }[item.status]}
              </span>}
            </div>
            {!item ? <div className={styles.empty}>
              <Icon name="file" size={38} />
              <b>{busy ? "正在分析来电诉求…" : "等待受理"}</b>
              <p>分析后可在这里查看答复建议、政策依据和工单草稿。</p>
            </div> : <>
              <p className={styles.response}>{item.result.message}</p>
              {!!item.result.citations.length && <p>政策引用　{item.result.citations.map((ref) => `${ref.clause_id} · ${ref.version_id}`).join("、")}</p>}
              {item.draft && <label>草稿摘要 <textarea rows={5} value={summary} maxLength={2000}
                onChange={(event) => setSummary(event.target.value)} /></label>}
              <div className={styles.actions}>
              {item.status === "recorded" && item.result.action === "answer" &&
                <button disabled={busy} onClick={() => transition("draft")}>生成草稿</button>}
              {item.status === "draft" && <>
                <button className={styles.secondary} disabled={busy || !summary.trim()} onClick={() => transition("edit")}>保存修订</button>
                <button disabled={busy || summary !== item.draft?.summary} onClick={() => transition("confirm")}>人工确认</button>
              </>}
              {item.status === "confirmed" && <button disabled={busy || summary !== item.draft?.summary}
                onClick={() => transition("submit")}>提交到内部队列</button>}
              </div>
            </>}
          </section>
        </div>
      </div>
    </main>
  );
}
