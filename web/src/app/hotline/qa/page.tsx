"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { clearToken, getToken } from "@/lib/api";
import { hotlineLabel, matterLabel } from "@/lib/hotline-labels";
import Icon from "@/components/Icon";
import styles from "./qa.module.css";

const examples = [
  { icon: "building", title: "物业管理", question: "物业管理条例规定了哪些业主权利？" },
  { icon: "file", title: "市容环境", question: "生活垃圾分类投放有哪些规定？" },
  { icon: "shield", title: "消费维权", question: "网络交易平台有哪些信息公示规定？" },
] as const;

type Assignment = {
  id: string;
  matter_code: string;
  scope?: { region_code: string; business_line: string; department_id: string };
};
type Reference = { policy_id: string; version_id: string; clause_id: string };
type Evidence = {
  reference: Reference;
  status: string;
  text?: string;
  locator?: string;
  source?: string;
};
type Interaction = {
  id: string;
  revision: number;
  session_id?: string;
  result: { action: string; message: string; citations: Reference[] };
};
type Message = {
  id: string;
  role: "user" | "assistant";
  content: string;
  interactionId?: string;
  revision?: number;
  followupError?: string;
  action?: string;
  citations?: Reference[];
  evidence?: Evidence[];
  evidenceOpen?: boolean;
  evidenceLoading?: boolean;
  evidenceError?: string;
};

class LoginRequired extends Error {}
class RequestError extends Error {
  constructor(readonly status: number, message: string) { super(message); }
}

function returnToLogin() {
  clearToken();
  window.location.replace("/");
}

async function hotline<T>(path: string, options: RequestInit = {}): Promise<T> {
  const token = getToken();
  if (!token) {
    returnToLogin();
    throw new LoginRequired();
  }
  const headers = new Headers(options.headers);
  headers.set("Authorization", "Bearer " + token);
  if (options.body) headers.set("Content-Type", "application/json");
  const response = await fetch("/api/v1/gov12345" + path, { ...options, headers, cache: "no-store" });
  if (response.status === 401) {
    returnToLogin();
    throw new LoginRequired();
  }
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = body && typeof body === "object" && "detail" in body ? body.detail : null;
    throw new RequestError(response.status, typeof detail === "string" ? detail : "请求未完成，请稍后重试。");
  }
  return body as T;
}

function isWuhuAssignment(assignment: Assignment) {
  return assignment.id === "wuhu-policy"
    || (assignment.scope?.region_code === "wuhu" && assignment.matter_code === "general-policy");
}

function assignmentLabel(assignment: Assignment) {
  return isWuhuAssignment(assignment) ? "芜湖政策咨询" : matterLabel(assignment);
}

function SourceLink({ source }: { source: string }) {
  try {
    const url = new URL(source);
    if (url.protocol === "https:" && !url.username && !url.password) {
      return <a href={url.href} target="_blank" rel="noreferrer">查看官方来源 ↗</a>;
    }
  } catch {
    // Render unexpected source formats as ordinary text.
  }
  return <span>{source}</span>;
}

const feedbackReasons = {
  retrieval: "检索依据不相关", intent: "问题理解有误", generation: "答复内容有误",
  knowledge_gap: "缺少政策资料", compliance: "合规问题", routing: "分办有误", ticket_extraction: "工单要素有误",
} as const;
type FeedbackReason = keyof typeof feedbackReasons;
type Disposition = "accepted" | "rejected" | "edited";

// 与服务端的政策依据追问匹配范围一致，普通新问题不计作追问。
const policyFollowup = /^(?:(?:刚才|之前|前面|上面|上一条)(?:提到的|说的|的)?)?(?:(?:这|那|该)(?:一)?条(?:政策|规定|条款)?的?)?(?:原文|(?:政策)?依据)(?:是什么|是哪一条|呢)?[?。]?$/;

function recordSignal(interactionId: string, revision: number, kind: "copy" | "followup") {
  return hotline<{ id: string }>("/interactions/" + encodeURIComponent(interactionId) + "/signals", {
    method: "POST", body: JSON.stringify({ revision, kind }),
  });
}

function Thumb({ down = false }: { down?: boolean }) {
  return <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path transform={down ? "rotate(180 12 12)" : undefined}
      d="M3 10h4v11H3zM7 10l5-8c2 0 3 1.5 2.5 4L14 9h5a2 2 0 0 1 2 2.5l-1.7 7.8a2 2 0 0 1-2 1.7H7" />
  </svg>;
}

function AnswerActions({ interactionId, revision, content, onFollowup }: {
  interactionId: string; revision: number; content: string; onFollowup?: () => void;
}) {
  const [correcting, setCorrecting] = useState(false);
  const [reasons, setReasons] = useState<FeedbackReason[]>([]);
  const [saving, setSaving] = useState(false);
  const [recorded, setRecorded] = useState("");
  const [feedbackError, setFeedbackError] = useState("");
  const [copyStatus, setCopyStatus] = useState("");
  const [copyError, setCopyError] = useState("");
  const copyRecorded = useRef(false);

  useEffect(() => {
    if (copyStatus !== "已复制") return;
    const timer = window.setTimeout(() => setCopyStatus(""), 2000);
    return () => window.clearTimeout(timer);
  }, [copyStatus]);

  async function copyAnswer() {
    setCopyError("");
    setCopyStatus("复制中…");
    try {
      await navigator.clipboard.writeText(content);
    } catch {
      setCopyStatus("");
      setCopyError("无法访问剪贴板，请手动复制答复。");
      return;
    }
    setCopyStatus("已复制");
    if (copyRecorded.current) return;
    copyRecorded.current = true;
    try {
      await recordSignal(interactionId, revision, "copy");
    } catch (caught) {
      copyRecorded.current = false;
      if (!(caught instanceof LoginRequired)) setCopyError("答复已复制，复制记录未能保存。");
    }
  }

  async function submitFeedback(disposition: Disposition) {
    if (saving || recorded || (disposition === "edited" && !reasons.length)) return;
    setSaving(true);
    setFeedbackError("");
    try {
      await hotline<{ id: string }>("/interactions/" + encodeURIComponent(interactionId) + "/feedback", {
        method: "POST",
        body: JSON.stringify({ revision, source: "operator", disposition, causes: disposition === "edited" ? reasons : [] }),
      });
      setRecorded(disposition === "edited" ? "已提交纠错 · " + reasons.map((key) => feedbackReasons[key]).join("、")
        : disposition === "accepted" ? "已赞" : "已踩");
    } catch (caught) {
      if (caught instanceof RequestError && caught.status === 409) {
        setRecorded(caught.message);
      } else if (!(caught instanceof LoginRequired)) {
        setFeedbackError(caught instanceof Error ? caught.message : "反馈提交失败，请重试。");
      }
    } finally {
      setSaving(false);
    }
  }

  return <div className={styles.answerActions}>
    <div className={styles.actionRow} role="group" aria-label="答复操作">
      <button type="button" disabled={copyStatus === "复制中…"} onClick={() => void copyAnswer()}>
        <Icon name={copyStatus === "已复制" ? "check" : "copy"} size={15} />{copyStatus || "复制答复"}
      </button>
      {onFollowup && <button type="button" onClick={onFollowup}><Icon name="chat" size={15} />追问依据</button>}
      <span className={styles.divider} aria-hidden="true" />
      {recorded ? <span role="status" className={styles.recorded}>{recorded}</span> : <>
        <button type="button" disabled={saving} onClick={() => void submitFeedback("accepted")}><Thumb />赞</button>
        <button type="button" disabled={saving} onClick={() => void submitFeedback("rejected")}><Thumb down />踩</button>
        <button type="button" disabled={saving} aria-expanded={correcting} onClick={() => setCorrecting(!correcting)}>
          <Icon name="review" size={15} />纠错
        </button>
        {saving && <span role="status">提交中…</span>}
      </>}
    </div>
    {correcting && !recorded && <fieldset className={styles.correction} disabled={saving}>
      <legend>选择纠错原因（可多选）</legend>
      <div className={styles.reasons}>
        {(Object.keys(feedbackReasons) as FeedbackReason[]).map((key) => <label key={key}>
          <input type="checkbox" checked={reasons.includes(key)} onChange={(event) => {
            const checked = event.target.checked;
            setReasons((current) => checked ? [...current, key] : current.filter((item) => item !== key));
          }} />
          {feedbackReasons[key]}
        </label>)}
      </div>
      <button type="button" className={styles.evidenceButton} disabled={!reasons.length || saving}
        onClick={() => void submitFeedback("edited")}>提交纠错</button>
    </fieldset>}
    {copyError && <p className={styles.actionError} role="alert">{copyError}</p>}
    {feedbackError && <p className={styles.actionError} role="alert">{feedbackError}</p>}
  </div>;
}

export default function HotlineQAPage() {
  const [assignments, setAssignments] = useState<Assignment[]>([]);
  const [assignmentId, setAssignmentId] = useState("");
  const [loading, setLoading] = useState(true);
  const [reload, setReload] = useState(0);
  const [sessionId, setSessionId] = useState<string>();
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const pending = useRef<AbortController | null>(null);
  const sending = useRef(false);
  const messageSequence = useRef(0);
  const evidenceRequests = useRef(new Set<string>());
  const questionInput = useRef<HTMLTextAreaElement>(null);
  const end = useRef<HTMLDivElement>(null);
  const selectedAssignment = assignments.find((item) => item.id === assignmentId);

  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    setLoading(true);
    hotline<Assignment[]>("/assignments", { signal: controller.signal }).then((rows) => {
      if (!active) return;
      setAssignments(rows);
      const preferred = rows.find((row) => row.id === "wuhu-policy")
        ?? rows.find(isWuhuAssignment) ?? rows[0];
      setAssignmentId(preferred?.id ?? "");
      setError("");
    }).catch((caught: unknown) => {
      if (active && !(caught instanceof LoginRequired)) {
        setError(caught instanceof Error ? caught.message : "授权事项加载失败，请重试。");
      }
    }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; controller.abort(); };
  }, [reload]);

  useEffect(() => {
    if (messages.length) end.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages.length, busy]);

  useEffect(() => () => { pending.current?.abort(); }, []);

  function newConversation() {
    if (sending.current) return;
    setSessionId(undefined);
    setMessages([]);
    setInput("");
    setError("");
  }

  async function send(text: string, keepDraft = false) {
    if (!text || !assignmentId || sending.current || loading) return;
    sending.current = true;
    setBusy(true);
    setError("");
    if (!keepDraft) setInput("");
    const previousAnswer = messages[messages.length - 1];
    const userMessageId = String(++messageSequence.current);
    setMessages((previous) => [...previous, { id: userMessageId, role: "user", content: text }]);
    const controller = new AbortController();
    pending.current = controller;
    try {
      const result = await hotline<Interaction>("/interactions", {
        method: "POST", signal: controller.signal,
        body: JSON.stringify({ assignment_id: assignmentId, text, session_id: sessionId }),
      });
      if (!result?.id || typeof result.result?.message !== "string") throw new Error("答复格式异常，请稍后重试。");
      if (sessionId && previousAnswer?.interactionId && previousAnswer.revision && policyFollowup.test(text.normalize("NFKC"))) {
        void recordSignal(previousAnswer.interactionId, previousAnswer.revision, "followup").catch((caught: unknown) => {
          if (!(caught instanceof LoginRequired)) setMessages((current) => current.map((item) => item.id === previousAnswer.id
            ? { ...item, followupError: "追问已发送，追问记录未能保存。" } : item));
        });
      }
      if (result.session_id) setSessionId(result.session_id);
      const assistantMessageId = String(++messageSequence.current);
      setMessages((previous) => [...previous, {
        id: assistantMessageId, role: "assistant", content: result.result.message,
        action: result.result.action, citations: result.result.citations ?? [], interactionId: result.id, revision: result.revision,
      }]);
    } catch (caught) {
      if (!(caught instanceof LoginRequired) && !controller.signal.aborted) {
        setError(caught instanceof Error ? caught.message : "本次请求未完成，请稍后重试。");
        setMessages((previous) => previous.filter((message) => message.id !== userMessageId));
        if (!keepDraft) setInput(text);
      }
    } finally {
      sending.current = false;
      pending.current = null;
      setBusy(false);
    }
  }

  async function toggleEvidence(message: Message) {
    if (!message.interactionId || evidenceRequests.current.has(message.id)) return;
    if (message.evidenceOpen) {
      setMessages((previous) => previous.map((item) => item.id === message.id ? { ...item, evidenceOpen: false } : item));
      return;
    }
    evidenceRequests.current.add(message.id);
    setMessages((previous) => previous.map((item) => item.id === message.id
      ? { ...item, evidenceOpen: true, evidenceLoading: true, evidence: undefined, evidenceError: "" } : item));
    try {
      const result = await hotline<{ citations: Evidence[] }>("/interactions/" + encodeURIComponent(message.interactionId) + "/evidence");
      setMessages((previous) => previous.map((item) => item.id === message.id ? { ...item, evidence: result.citations } : item));
    } catch (caught) {
      if (!(caught instanceof LoginRequired)) setMessages((previous) => previous.map((item) => item.id === message.id
        ? { ...item, evidenceError: caught instanceof Error ? caught.message : "依据核验暂不可用，请稍后重试。" } : item));
    } finally {
      evidenceRequests.current.delete(message.id);
      setMessages((previous) => previous.map((item) => item.id === message.id ? { ...item, evidenceLoading: false } : item));
    }
  }

  return <main className={styles.page}>
    <header className={styles.header}>
      <div className={styles.brand}>
        <img src="/hotline.svg" width="36" height="36" alt="" />
        <h1>12345 热线政策助手</h1>
      </div>
      <div className={styles.headerActions}>
        <Link href="/hotline" className={styles.desk}><Icon name="grid" size={16} />坐席工作台</Link>
        <button className={styles.logout} onClick={() => { pending.current?.abort(); returnToLogin(); }}><Icon name="logout" size={16} />退出登录</button>
      </div>
    </header>

    <div className={styles.workspace}>
      <div className={styles.scope}>
        <label>咨询范围
          <select value={assignmentId} disabled={loading || busy || !assignments.length} onChange={(event) => {
            newConversation(); setAssignmentId(event.target.value);
          }}>
            {!assignments.length && <option value="">{loading ? "正在加载…" : "暂无授权事项"}</option>}
            {assignments.map((assignment) => <option key={assignment.id} value={assignment.id}>{assignmentLabel(assignment)}</option>)}
          </select>
        </label>
        {selectedAssignment?.scope && !isWuhuAssignment(selectedAssignment) &&
          <span className={styles.scopeDetail}>地域 {hotlineLabel(selectedAssignment.scope.region_code)}</span>}
        <button className={styles.secondary} disabled={busy} onClick={newConversation}>
          <Icon name="plus" size={16} />新会话
        </button>
      </div>
      <section className={styles.history} aria-label="政策问答记录" aria-live="polite" aria-busy={busy}>
        {!messages.length && <div className={styles.empty}>
          <div className={styles.emblem}><img src="/hotline.svg" width="58" height="58" alt="" /></div>
          <h2>{loading ? "正在加载您的咨询范围" : !assignments.length ? error ? "咨询范围暂不可用" : "当前账号暂无政策问答授权" : "今天想咨询什么政策？"}</h2>
          <p>{loading ? "稍候即可输入问题。" : !assignments.length ? "请联系管理员配置受理事项，或切换账号。" : "输入来电问题或选择示例，答复后可追问并核对原文。"}</p>
          {!loading && assignmentId && <div className={styles.examples}>
            {examples.map(({ icon, title, question }) => (
              <button type="button" key={title} onClick={() => {
                setInput(question);
                questionInput.current?.focus();
              }}>
                <strong><Icon name={icon} size={18} />{title}<Icon name="arrow" size={15} /></strong>
                {question}
              </button>
            ))}
          </div>}
          {!loading && !assignments.length && <button className={styles.secondary} onClick={() => setReload((value) => value + 1)}>重新加载</button>}
        </div>}
        {messages.map((message) => <article key={message.id} className={styles.message + (message.role === "user" ? " " + styles.user : "")}>
          <div className={styles.messageLabel}>{message.role === "user" ? "您" : "政策助手"}
            {message.role === "assistant" && message.action !== "answer" && <span>请由坐席核实</span>}
          </div>
          <div className={styles.bubble}>{message.content}</div>
          {!!message.citations?.length && <div className={styles.citations}>
            <button aria-expanded={!!message.evidenceOpen} className={styles.evidenceButton} disabled={message.evidenceLoading} onClick={() => void toggleEvidence(message)}>
              <Icon name="file" size={15} />{message.evidenceLoading ? "正在核验依据…" : (message.evidenceOpen ? "收起" : "核验") + " " + message.citations.length + " 条政策依据"}
            </button>
            {message.evidenceOpen && <div className={styles.evidenceList}>
              {message.evidenceError && <p className={styles.error} role="alert">{message.evidenceError}</p>}
              {!message.evidenceLoading && !message.evidenceError && !message.evidence?.length && <p>当前未取得可展示的依据，请由坐席核实。</p>}
              {message.evidence?.map((evidence) => <section className={styles.evidence} key={evidence.reference.clause_id}>
                <div className={styles.evidenceHeading}><strong>{evidence.locator || evidence.reference.clause_id}</strong>
                  <span>{evidence.status === "verified" ? "已核验" : evidence.status === "superseded" ? "已被替代" : "需重新核实"}</span>
                </div>
                <small>版本 {evidence.reference.version_id}</small>
                {evidence.status === "verified" && evidence.text && <p>{evidence.text}</p>}
                {evidence.status === "verified" && evidence.source && <SourceLink source={evidence.source} />}
              </section>)}
            </div>}
          </div>}
          {message.interactionId && !!message.revision && <AnswerActions
            interactionId={message.interactionId} revision={message.revision} content={message.content}
            onFollowup={sessionId && !busy && message === messages[messages.length - 1]
              ? () => void send("刚才的依据是什么？", true) : undefined} />}
          {message.followupError && <p className={styles.actionError} role="alert">{message.followupError}</p>}
        </article>)}
        {busy && <p className={styles.thinking} role="status">正在检索并核验政策依据…</p>}
        <div ref={end} />
      </section>
      <footer className={styles.composer}>
        {error && <p className={styles.error} role="alert">{error}</p>}
        <form onSubmit={(event) => { event.preventDefault(); void send(input.trim()); }}>
          <label className={styles.inputLabel} htmlFor="policy-question">咨询问题</label>
          <textarea ref={questionInput} id="policy-question" rows={3} value={input} maxLength={2000}
            disabled={busy || loading || !assignmentId} placeholder="请输入咨询问题、政策名称或文号…"
            onChange={(event) => setInput(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault();
                event.currentTarget.form?.requestSubmit();
              }
            }} />
          <div className={styles.composerBottom}>
            <span><span className={styles.shortcuts}>Enter 发送，Shift + Enter 换行　·　</span>{input.length} / 2000</span>
            <button className={styles.send} disabled={busy || loading || !assignmentId || !input.trim()}><Icon name="send" size={17} />{busy ? "处理中" : "发送"}</button>
          </div>
        </form>
        <p className={styles.note}>答复供坐席参考，请以现行政策原文为准。</p>
      </footer>
    </div>
  </main>;
}
