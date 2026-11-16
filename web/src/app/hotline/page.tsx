"use client";

import { useEffect, useState } from "react";
import { getToken } from "@/lib/api";

type Assignment = { id: string; matter_code: string };
type Case = {
  id: string;
  session_id?: string;
  status: "recorded" | "draft" | "confirmed" | "submitted_local";
  revision: number;
  result: { action: string; message: string; citations: { clause_id: string; version_id: string }[] };
  draft: { summary: string; missing_fields: string[] } | null;
};

async function desk<T>(path: string, method = "GET", body?: object): Promise<T> {
  const token = getToken();
  if (!token) throw new Error("请先登录并取得政务坐席授权。");
  const response = await fetch("/api/v1/gov12345" + path, {
    method,
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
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
      setAssignment(rows[0]?.id ?? "");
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
    <main style={{ maxWidth: 760, margin: "2rem auto", padding: "1rem" }}>
      <h1>12345 坐席辅助</h1>
      <p>坐席复核后可提交至内部待分办队列。</p>
      <p>如有即时危险，请直接联系相应紧急渠道（110 治安、119 消防、120 医疗急救）。</p>
      <label>授权事项 <select disabled={busy} value={assignment} onChange={(event) => {
        setAssignment(event.target.value);
        resetConversation();
      }}>
        {assignments.map((row) => <option key={row.id} value={row.id}>{row.matter_code}</option>)}
      </select></label>
      {sessionId && <button type="button" disabled={busy} onClick={resetConversation}>新会话</button>}
      <form onSubmit={(event) => {
        event.preventDefault();
        void perform(async () => {
          const started = await desk<Case>("/interactions", "POST", { assignment_id: assignment, text, session_id: sessionId });
          if (started.session_id) setSessionId(started.session_id);
          setText("");
          return started;
        });
      }}>
        <label>{sessionId ? "诉求或追问" : "诉求"} <textarea disabled={busy} value={text} maxLength={2000}
          onChange={(event) => setText(event.target.value)} /></label>
        <button disabled={busy || !assignment || !text.trim()}>分析诉求</button>
      </form>
      {message && <p role="status">{message}</p>}
      {item && <section>
        <p style={{ whiteSpace: "pre-wrap" }}>{item.result.message}</p>
        <p>政策引用 {item.result.citations.map((ref) => `${ref.clause_id} · ${ref.version_id}`).join("、")}</p>
        <p>工单状态 {item.status}</p>
        {item.draft && <label>草稿摘要 <textarea value={summary} maxLength={2000}
          onChange={(event) => setSummary(event.target.value)} /></label>}
        {item.status === "recorded" && item.result.action === "answer" &&
          <button disabled={busy} onClick={() => transition("draft")}>生成草稿</button>}
        {item.status === "draft" && <>
          <button disabled={busy || !summary.trim()} onClick={() => transition("edit")}>保存修订</button>
          <button disabled={busy || summary !== item.draft?.summary} onClick={() => transition("confirm")}>人工确认</button>
        </>}
        {item.status === "confirmed" && <button disabled={busy || summary !== item.draft?.summary}
          onClick={() => transition("submit")}>提交到内部队列</button>}
      </section>}
    </main>
  );
}
