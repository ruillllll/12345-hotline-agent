import { readFile } from "node:fs/promises";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const demoUsernames = new Set(["hotline_operator", "policy_admin", "policy_reviewer"]);
const localHosts = new Set(["localhost:8080", "127.0.0.1:8080", "localhost:12345", "127.0.0.1:12345"]);

function localHost(request: Request): string | null {
  const host = request.headers.get("host");
  return host && localHosts.has(host) ? host : null;
}

function json(body: object, status = 200): Response {
  return Response.json(body, { status, headers: { "Cache-Control": "no-store" } });
}

export function GET(request: Request): Response {
  if (!localHost(request) || !process.env.WENSHU_LOCAL_DEMO_ACCOUNTS_FILE) {
    return json({ message: "本机演示账号未启用。" }, 404);
  }
  return json({ enabled: true });
}

export async function POST(request: Request): Promise<Response> {
  const host = localHost(request);
  const accountFile = process.env.WENSHU_LOCAL_DEMO_ACCOUNTS_FILE;
  if (!host || !accountFile) return json({ message: "本机演示账号未启用。" }, 404);
  if (request.headers.get("origin") !== "http://" + host) {
    return json({ message: "请在本机登录页面选择演示账号。" }, 403);
  }
  if (request.headers.get("content-type")?.split(";")[0].trim() !== "application/json") {
    return json({ message: "请求格式有误。" }, 415);
  }

  const body = await request.text();
  if (body.length > 256) return json({ message: "请求内容过长。" }, 413);
  let username: unknown;
  try {
    const input: unknown = JSON.parse(body);
    if (input && typeof input === "object" && "username" in input) username = input.username;
  } catch {
    return json({ message: "请求格式有误。" }, 400);
  }
  if (typeof username !== "string" || !demoUsernames.has(username)) {
    return json({ message: "演示账号不存在。" }, 404);
  }

  try {
    const credentials: Record<string, unknown> = JSON.parse(await readFile(accountFile, "utf8"));
    const password = credentials?.[username];
    if (typeof password === "string" && password) return json({ username, password });
  } catch {
    // 配置文件内容和路径只在服务端使用。
  }
  return json({ message: "本机演示账号暂不可用。" }, 503);
}

