import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "12345 热线政策助手 · 政策知识问答",
  description: "面向 12345 政务服务便民热线的政策知识问答 Agent，支持坐席多轮咨询、条款核验、政策管理与工单草拟。",
  icons: { icon: "/hotline.svg" },
};

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="zh-CN">
      <body>{children}</body>
    </html>
  );
}
