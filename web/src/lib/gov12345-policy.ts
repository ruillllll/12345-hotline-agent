import { getToken } from "./api";

export type PolicyLevel = "national" | "province" | "city" | "county" | "street";
export type IntakeStatus = "in_review" | "approved" | "rejected" | "published";
export type PolicyAssignment = {
  id: string;
  scope: { region_code: string; business_line: string; department_id: string };
  matter_code: string;
  allowed_levels: PolicyLevel[];
  can_submit: boolean;
  can_review: boolean;
};
export type PolicyAccess = { assignments: PolicyAssignment[]; index_configured: boolean };
export type PolicyClause = {
  id: string;
  policy_version_id: string;
  locator: string;
  text: string;
  article_number?: string | null;
  page?: number | null;
};
export type PolicyManifest = {
  assignment_id: string;
  policy: {
    id: string;
    title: string;
    kind: "law" | "regulation" | "policy" | "interpretation";
    issuing_authority: string;
    jurisdiction_code: string;
    level: PolicyLevel;
    document_number?: string | null;
    interpretation_authority?: string | null;
    interpreted_policy_id?: string | null;
    applicable_region_codes: string[];
    business_line: string;
    department_id: string;
    matter_codes: string[];
    data_classes: string[];
  };
  version: {
    id: string;
    policy_id: string;
    version: number;
    source_url: string;
    source_sha256: string;
    published_on: string;
    effective_from: string;
    effective_to?: string | null;
    supersedes_version_id?: string | null;
    review_status: string;
    status: string;
  };
  source_text: string;
  clauses: PolicyClause[];
};
export type PolicyPreview = {
  filename: string;
  title: string;
  source_text: string;
  source_sha256: string;
  clauses: { locator: string; text: string }[];
  suggested_metadata?: {
    title?: string;
    issuing_authority?: string;
    document_number?: string;
    source_url?: string;
    published_on?: string;
    effective_from?: string;
    kind?: PolicyManifest["policy"]["kind"];
    level?: PolicyLevel;
    jurisdiction_code?: string;
    matched_source_id?: string;
  };
};
export type IntakeRow = {
  version_id: string;
  title: string;
  status: IntakeStatus;
  submitted_by: string;
  submitted_at: string;
};
export type IntakeDetail = {
  manifest: PolicyManifest;
  submitted_by: string;
  submitted_at: string;
  review: { decision: "approved" | "rejected"; reviewed_by: string; reviewed_at: string } | null;
};

export class PolicyRequestError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

const BASE = "/api/v1/gov12345/policies";

export async function policyRequest<T>(path: string, options: RequestInit = {}): Promise<T> {
  const token = getToken();
  if (!token) throw new PolicyRequestError(401, "请先登录。");
  const headers = new Headers(options.headers);
  headers.set("Authorization", "Bearer " + token);
  if (options.body && !(options.body instanceof FormData)) headers.set("Content-Type", "application/json");
  const response = await fetch(BASE + path, { ...options, headers, cache: "no-store" });
  const json: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = json && typeof json === "object" && "detail" in json ? json.detail : null;
    const message = typeof detail === "string" ? detail : "请求未完成，请检查字段或刷新后重试。";
    throw new PolicyRequestError(response.status, message);
  }
  return json as T;
}

export function previewPolicy(file: File, assignmentId: string): Promise<PolicyPreview> {
  const body = new FormData();
  body.set("assignment_id", assignmentId);
  body.set("file", file);
  return policyRequest("/preview", { method: "POST", body });
}
