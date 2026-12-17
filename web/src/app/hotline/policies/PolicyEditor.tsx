"use client";

import { useState, type FormEvent } from "react";
import Icon from "@/components/Icon";
import {
  policyRequest, previewPolicy, PolicyRequestError,
  type PolicyAssignment, type PolicyLevel, type PolicyManifest, type PolicyPreview,
} from "@/lib/gov12345-policy";
import styles from "./policies.module.css";

const LEVELS = { national: "国家", province: "省", city: "市", county: "区县", street: "街道" };
type Clause = { locator: string; text: string };

function initialFields() {
  return {
    id: "policy-" + crypto.randomUUID(),
    title: "", kind: "" as PolicyManifest["policy"]["kind"] | "",
    issuingAuthority: "", documentNumber: "", interpretationAuthority: "", interpretedPolicy: "",
    jurisdiction: "",
    level: "" as PolicyLevel | "",
    sourceUrl: "", publishedOn: "", effectiveFrom: "", effectiveTo: "",
    version: 1, versionId: "", supersedes: "",
  };
}

export default function PolicyEditor({ assignment, onSubmitted, onError, onBusyChange, onDirtyChange }: {
  assignment: PolicyAssignment;
  onSubmitted: (versionId: string) => void;
  onError: (error: unknown) => void;
  onBusyChange: (busy: boolean) => void;
  onDirtyChange: (dirty: boolean) => void;
}) {
  const [preview, setPreview] = useState<PolicyPreview | null>(null);
  const [fields, setFields] = useState(initialFields);
  const [clauses, setClauses] = useState<Clause[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const versionId = fields.versionId.trim() || fields.id.trim() + "-v" + fields.version;

  function update<K extends keyof typeof fields>(key: K, value: typeof fields[K]) {
    setFields((previous) => ({ ...previous, [key]: value }));
  }

  async function upload(file: File) {
    setBusy(true);
    onBusyChange(true);
    setError("");
    try {
      const extracted = await previewPolicy(file, assignment.id);
      const replacingSource = preview !== null && preview.source_sha256 !== extracted.source_sha256;
      if (replacingSource && !window.confirm("新文件与当前原文不同，替换会清空未提交的政策信息和条款。确定继续吗？")) return;
      setPreview(extracted);
      onDirtyChange(true);
      if (!preview || replacingSource) setClauses(extracted.clauses);
      const suggested = extracted.suggested_metadata ?? {};
      const allowedLevel = suggested.level && assignment.allowed_levels.includes(suggested.level) ? suggested.level : "";
      setFields((previous) => {
        const retained = replacingSource ? initialFields() : previous;
        return {
          ...retained,
          title: retained.title || suggested.title || extracted.title,
          issuingAuthority: retained.issuingAuthority || suggested.issuing_authority || "",
          documentNumber: retained.documentNumber || suggested.document_number || "",
          sourceUrl: retained.sourceUrl || suggested.source_url || "",
          publishedOn: retained.publishedOn || suggested.published_on || "",
          effectiveFrom: retained.effectiveFrom || suggested.effective_from || "",
          kind: retained.kind || suggested.kind || "",
          level: retained.level || allowedLevel,
          jurisdiction: retained.jurisdiction || suggested.jurisdiction_code || "",
        };
      });
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "文件解析失败，请重试。");
      if (caught instanceof PolicyRequestError && caught.status === 401) onError(caught);
    } finally {
      setBusy(false);
      onBusyChange(false);
    }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!preview || busy) return;
    setError("");
    try {
      const source = new URL(fields.sourceUrl);
      if (source.protocol !== "https:" || source.username || source.password) {
        throw new Error("请填写不含账号密码的官方 HTTPS 来源链接。");
      }
      if (!fields.id.trim() || /[\s*/]/.test(fields.id.trim())) {
        throw new Error("政策标识不能为空，且不能包含空格、斜杠或星号。");
      }
      if (!versionId || /[\s*/]/.test(versionId)) throw new Error("版本标识不能为空，且不能包含空格、斜杠或星号。");
      if (fields.version > 1 && !fields.supersedes.trim()) throw new Error("新版本需要填写已发布的前版标识。");
      if (fields.effectiveTo && fields.effectiveTo <= fields.effectiveFrom) {
        throw new Error("失效日期必须晚于生效日期。");
      }
      if (!fields.kind || !fields.level || !assignment.allowed_levels.includes(fields.level)) {
        throw new Error("请核对文件类型并选择当前授权范围内的政策层级。");
      }
      if (!clauses.length || clauses.length > 300) throw new Error("请保留 1 至 300 个条款。");
      const locators = new Set<string>();
      for (const clause of clauses) {
        if (!clause.locator.trim() || locators.has(clause.locator.trim())) {
          throw new Error("每条须填写独立的条款定位，例如条号、章节或页码。");
        }
        locators.add(clause.locator.trim());
        if (!clause.text.trim() || clause.text.length > 8000 || !preview.source_text.includes(clause.text)) {
          throw new Error("条款须逐字存在于解析原文，每条最多 8000 字。请保留原文的标点和换行。");
        }
      }
      const manifest: PolicyManifest = {
        assignment_id: assignment.id,
        policy: {
          id: fields.id.trim(), title: fields.title.trim(), kind: fields.kind,
          issuing_authority: fields.issuingAuthority.trim(), document_number: fields.documentNumber.trim() || null,
          interpretation_authority: fields.interpretationAuthority.trim() || null,
          interpreted_policy_id: fields.interpretedPolicy.trim() || null,
          jurisdiction_code: fields.jurisdiction.trim(), level: fields.level,
          applicable_region_codes: [assignment.scope.region_code], business_line: assignment.scope.business_line,
          department_id: assignment.scope.department_id, matter_codes: [assignment.matter_code],
          data_classes: ["public_policy"],
        },
        version: {
          id: versionId, policy_id: fields.id.trim(), version: fields.version,
          source_url: source.href, source_sha256: preview.source_sha256,
          published_on: fields.publishedOn, effective_from: fields.effectiveFrom,
          effective_to: fields.effectiveTo || null,
          supersedes_version_id: fields.version > 1 ? fields.supersedes.trim() : null,
          review_status: "draft", status: "draft",
        },
        source_text: preview.source_text,
        clauses: clauses.map((clause, index) => ({
          id: versionId + "-clause-" + (index + 1), policy_version_id: versionId,
          locator: clause.locator.trim(), text: clause.text,
        })),
      };
      setBusy(true);
      onBusyChange(true);
      const result = await policyRequest<{ version_id: string }>("/intake", {
        method: "POST", body: JSON.stringify(manifest),
      });
      onSubmitted(result.version_id);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "提交失败，请重试。");
      if (caught instanceof PolicyRequestError && caught.status === 401) onError(caught);
    } finally {
      setBusy(false);
      onBusyChange(false);
    }
  }

  return <section className={styles.panel} aria-labelledby="new-policy-heading">
    <h2 id="new-policy-heading">上传政策原文</h2>
    <p className={styles.description}>选择文件后，请核对官方来源、适用范围和条款，再提交审核。</p>
    <label className={styles.upload}>
      <input className={styles.fileInput} type="file" disabled={busy}
        aria-labelledby="policy-file-label" aria-describedby="policy-file-hint"
        accept=".txt,.pdf,.docx,.md,.markdown,.html,.htm"
        onChange={(event) => {
          const file = event.target.files?.[0];
          event.target.value = "";
          if (file) void upload(file);
        }} />
      <span className={styles.uploadIcon}><Icon name={preview ? "file" : "upload"} size={25} /></span>
      <span>
        <strong id="policy-file-label">{busy ? "正在处理…" : preview ? "更换文件" : "选择政策文件"}</strong>
        <small id="policy-file-hint">{preview ? preview.filename : "支持 PDF、DOCX、TXT、Markdown 和 HTML，单个文件不超过 5 MiB。扫描件请先核对文字识别结果。"}</small>
        {preview?.suggested_metadata?.matched_source_id && <small>匹配资料档案 {preview.suggested_metadata.matched_source_id}</small>}
      </span>
    </label>
    {error && <p className={styles.error} role="alert">{error}</p>}
    {preview && <form onSubmit={(event) => void submit(event)}>
      <fieldset disabled={busy}>
        <section className={styles.section}>
          <h3>政策信息</h3>
          <p className={styles.description}>再次上传同一文件时，系统只补全空白项。更换原文后，系统会重新填写能识别的字段。请核对来源、日期及适用范围。</p>
          <div className={styles.grid}>
            <label className={styles.field + " " + styles.wide}>政策标题
              <input required value={fields.title} onChange={(event) => update("title", event.target.value)} />
            </label>
            <label className={styles.field}>发布机关
              <input required value={fields.issuingAuthority} onChange={(event) => update("issuingAuthority", event.target.value)} />
            </label>
            <label className={styles.field}>文号
              <input value={fields.documentNumber} onChange={(event) => update("documentNumber", event.target.value)} />
            </label>
            <label className={styles.field}>文件类型
              <select required value={fields.kind} onChange={(event) => update("kind", event.target.value as typeof fields.kind)}>
                <option value="">请选择文件类型</option>
                <option value="policy">政策文件</option><option value="regulation">法规规章</option>
                <option value="law">法律</option><option value="interpretation">政策解读</option>
              </select>
            </label>
            <label className={styles.field}>政策层级
              <select required value={fields.level} onChange={(event) => update("level", event.target.value as typeof fields.level)}>
                <option value="">请选择政策层级</option>
                {assignment.allowed_levels.map((level) => <option key={level} value={level}>{LEVELS[level]}</option>)}
              </select>
            </label>
            <label className={styles.field + " " + styles.wide}>官方来源链接
              <input required type="url" value={fields.sourceUrl} placeholder="https://"
                onChange={(event) => update("sourceUrl", event.target.value)} />
            </label>
            <label className={styles.field}>发布日期
              <input required type="date" value={fields.publishedOn} onChange={(event) => update("publishedOn", event.target.value)} />
            </label>
            <label className={styles.field}>生效日期
              <input required type="date" value={fields.effectiveFrom} onChange={(event) => update("effectiveFrom", event.target.value)} />
            </label>
            <label className={styles.field}>失效日期（选填）
              <input type="date" min={fields.effectiveFrom || undefined} value={fields.effectiveTo}
                onChange={(event) => update("effectiveTo", event.target.value)} />
            </label>
            <label className={styles.field}>发布辖区
              <input required value={fields.jurisdiction} onChange={(event) => update("jurisdiction", event.target.value)} />
            </label>
            {fields.kind === "interpretation" && <>
              <label className={styles.field}>解释机关
                <input value={fields.interpretationAuthority} onChange={(event) => update("interpretationAuthority", event.target.value)} />
              </label>
              <label className={styles.field}>被解释的政策标识
                <input value={fields.interpretedPolicy} onChange={(event) => update("interpretedPolicy", event.target.value)} />
              </label>
            </>}
          </div>
        </section>
        <section className={styles.section}>
          <h3>版本信息</h3>
          <div className={styles.grid}>
            <label className={styles.field}>政策标识
              <input required value={fields.id} onChange={(event) => update("id", event.target.value)} />
              <small>新政策的标识已自动生成。更新已有政策时请填写原标识。</small>
            </label>
            <label className={styles.field}>版本号
              <input required type="number" min={1} step={1} value={fields.version}
                onChange={(event) => update("version", Number(event.target.value))} />
            </label>
            <label className={styles.field + " " + styles.wide}>本次版本标识
              <input required value={versionId} onChange={(event) => update("versionId", event.target.value)} />
              <small>该标识用于定位本次提交。被驳回后重新提交时，请更换标识。</small>
            </label>
            {fields.version > 1 && <label className={styles.field + " " + styles.wide}>替代的前版标识
              <input required value={fields.supersedes} onChange={(event) => update("supersedes", event.target.value)} />
              <small>必须直接替代该政策当前已发布的版本。</small>
            </label>}
          </div>
        </section>
        <section className={styles.section}>
          <details className={styles.sourceDetails}>
            <summary>查看解析原文 · {preview.source_text.length.toLocaleString()} 字</summary>
            <pre className={styles.source}>{preview.source_text}</pre>
            <p className={styles.hash}>文本校验值 SHA-256 {preview.source_sha256}</p>
          </details>
        </section>
        <section className={styles.section}>
          <div className={styles.sectionHead}><h3>核对条款 · {clauses.length} 条</h3>
            <button type="button" className={styles.secondary} disabled={clauses.length >= 300}
              onClick={() => setClauses((previous) => [...previous, { locator: "", text: "" }])}>添加条款</button>
          </div>
          <p className={styles.description}>正文请从解析原文逐字选取，每条最多 8000 字。</p>
          <div className={styles.clauses}>{clauses.map((clause, index) => <div className={styles.clause} key={index}>
            <div className={styles.clauseTop}>
              <label className={styles.field}>条款定位
                <input required aria-label={"第 " + (index + 1) + " 条定位"} value={clause.locator}
                  onChange={(event) => setClauses((previous) => previous.map((item, at) => at === index
                    ? { ...item, locator: event.target.value } : item))} />
              </label>
              <button type="button" onClick={() => setClauses((previous) => previous.filter((_, at) => at !== index))}>移除</button>
            </div>
            <label className={styles.field}>条款原文
              <textarea required maxLength={8000} aria-label={"第 " + (index + 1) + " 条原文"} value={clause.text}
                onChange={(event) => setClauses((previous) => previous.map((item, at) => at === index
                  ? { ...item, text: event.target.value } : item))} />
            </label>
          </div>)}</div>
        </section>
        <div className={styles.actions}>
          <button className={styles.button} type="submit" disabled={!clauses.length}>{busy ? "正在提交…" : "提交独立审核"}</button>
          <span className={styles.description}>通过审核并发布后，政策进入坐席知识库。</span>
        </div>
      </fieldset>
    </form>}
  </section>;
}
