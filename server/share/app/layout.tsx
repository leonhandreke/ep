import type { Metadata, Viewport } from "next";
import "@fontsource-variable/jost";
import "./globals.css";

export const metadata: Metadata = {
  title: "EP",
  description: "Music shared from EP",
  robots: { index: false, follow: false, nocache: true, googleBot: { index: false, follow: false } },
  referrer: "no-referrer",
};

export const viewport: Viewport = {
  themeColor: "#f2efe8",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
