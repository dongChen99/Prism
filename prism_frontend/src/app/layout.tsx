import { APP_NAME } from "@/lib/brand";
import type { Metadata, Viewport } from "next";
import type { ReactNode } from "react";
import "./globals.css";
import MSWComponent from "@/components/msw-component";
import QueryProvider from "@/components/query-provider";
import { AppShell } from "@/components/layout/app-shell";
import { ThemeProvider } from "@/components/theme-provider";
import { Toaster } from "@/components/ui/toaster";
import { PublishOtpDialog } from "@/components/publish/publish-otp-dialog";

export const metadata: Metadata = {
  title: APP_NAME,
  applicationName: APP_NAME,
  description: `${APP_NAME}，集中管理多平台账号、发布任务和作品数据。`,
  appleWebApp: {
    capable: true,
    statusBarStyle: "black-translucent",
    title: APP_NAME,
  },
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  maximumScale: 1,
  userScalable: false,
  viewportFit: "cover",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: ReactNode;
}>) {
  return (
    <html lang="zh-CN" suppressHydrationWarning>
      <head>
        <meta name="darkreader-lock" />
        <meta name="referrer" content="no-referrer"/>
        <meta name="mobile-web-app-capable" content="yes" />
        <meta name="apple-mobile-web-app-capable" content="yes" />
        <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />
        <meta name="format-detection" content="telephone=no" />
      </head>
      <body className="antialiased">
        <ThemeProvider attribute="class" defaultTheme="dark">
          <MSWComponent />
          <QueryProvider>
            <AppShell>{children}</AppShell>
            <PublishOtpDialog />
            <Toaster />
          </QueryProvider>
        </ThemeProvider>
      </body>
    </html>
  );
}
