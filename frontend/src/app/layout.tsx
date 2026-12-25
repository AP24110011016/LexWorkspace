import "./globals.css";
import type { Metadata } from "next";
import { ToastProvider } from "@/components/ui";

export const metadata: Metadata = { title: "LexWorkspace", description: "Secure collaborative legal document workspace" };

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <ToastProvider>{children}</ToastProvider>
      </body>
    </html>
  );
}
