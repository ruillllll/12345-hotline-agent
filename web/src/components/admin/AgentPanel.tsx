"use client";

import { useEffect, useState } from "react";
import { agents as fetchAgents, type AgentInfo } from "@/lib/api";
import styles from "./admin.module.css";
import { phaseBadgeClass, phaseLabel } from "./labels";

export default function AgentPanel({ data }: { data: import("@/lib/api").Dashboard }) {
  const [rows, setRows] = useState<AgentInfo[]>([]);
  const [err, setErr] = useState("");

  useEffect(() => {
    fetchAgents().then(setRows).catch((e) => setErr(String(e instanceof Error ? e.message : e)));
  }, []);

  return (
    <div>
      <h2 className={styles.title}>
        部门问答 Agent
        <span className={styles.muted}>（意图识别 → 政策检索 → 答复生成 → 依据核验）</span>
      </h2>
      <div className={styles.muted} style={{ marginBottom: 16 }}>
        按部门查看问答模型、政策文档、审核正确率和高频咨询。
      </div>
      {err && <div className={styles.error} style={{ marginBottom: 12 }}>{err}</div>}

      <div className={styles.grid2}>
        {rows.map((a) => {
          const acc = Math.round((a.review_stats?.accuracy ?? 0) * 100);
          return (
            <div key={a._id} className={styles.card}>
              <div className={styles.rowBetween}>
                <h3>{a.name}</h3>
                <span className={styles.badge + " " + phaseBadgeClass(a.loop_phase)}>{phaseLabel(a.loop_phase)}</span>
              </div>
              <div className={styles.muted} style={{ marginBottom: 10 }}>
                {a.name_en} · {a._id}
              </div>

              <div className={styles.row} style={{ marginBottom: 10, gap: 5 }}>
                {["Orchestrator", "Intent", "Retrieval", "Answer", "Verifier"].map((name) => (
                  <span key={name} className={styles.badge + " " + styles.badgeBlue} style={{ fontSize: 10 }}>
                    {name}
                  </span>
                ))}
              </div>

              <table className={styles.table}>
                <tbody>
                  <tr>
                    <th>模型</th>
                    <td className={styles.mono}>{a.model}</td>
                  </tr>
                  <tr>
                    <th>Temperature</th>
                    <td>{a.temperature}</td>
                  </tr>
                  <tr>
                    <th>副本数</th>
                    <td>{a.replicas}</td>
                  </tr>
                  <tr>
                    <th>已入库文档</th>
                    <td>{a.doc_count}</td>
                  </tr>
                  <tr>
                    <th>部门 Skill</th>
                    <td>{a.skill_count}</td>
                  </tr>
                  <tr>
                    <th>Hook</th>
                    <td>{a.hook_count}</td>
                  </tr>
                  <tr>
                    <th>审核正确率</th>
                    <td>{acc}%（{a.review_stats?.total ?? 0} 样本）</td>
                  </tr>
                </tbody>
              </table>

              {a.hot_queries?.length > 0 && (
                <div style={{ marginTop: 10 }}>
                  <div className={styles.muted} style={{ marginBottom: 4 }}>
                    高频咨询（部门记忆）
                  </div>
                  {a.hot_queries.map((h, i) => (
                    <span key={i} className={styles.badge + " " + styles.badgeGray} style={{ margin: "0 4px 4px 0" }}>
                      {h.q} ×{h.n}
                    </span>
                  ))}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
