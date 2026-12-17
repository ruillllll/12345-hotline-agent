import type { User } from "./api";

export function destinationForUser({ username, role }: Pick<User, "username" | "role">): string | null {
  if (username === "hotline_operator" && (role === "student" || role === "gov12345")) return "/hotline/qa";
  if (role !== "gov12345") return null;
  if (username === "policy_admin") return "/hotline/policies/upload";
  if (username === "policy_reviewer") return "/hotline/policies/review";
  return "/hotline";
}
