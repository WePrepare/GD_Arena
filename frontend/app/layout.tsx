import type { Metadata } from "next";  // page metadata type

import { AuthProvider } from "@/lib/auth-context";
import { Sidebar } from "./sidebar";
import "./globals.css";
import "./immersive.css";
import "./refresh.css";
import "./refresh2.css";
import "./refresh3.css";
import "./figma.css";
import "./gdset.css";
import "./observability.css";  // tracing dashboard
import "./theme.css";  // dark theme, loaded last so its tokens win

/** Page title and description for every route. */
export const metadata: Metadata = {
  title: "GD Platform",
  description: "Group Discussion platform with agentic AI evaluation — local development",
  icons: { icon: "/favicon.png" },
};

/** App shell: auth provider, sidebar and the page content area. */
/** Runs before first paint so the saved theme never flashes the wrong colours. */
const THEME_SCRIPT = `try{var t=localStorage.getItem("gd-theme");if(t==="dark"||t==="light")document.documentElement.dataset.theme=t}catch(e){}`;

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_SCRIPT }} />
      </head>
      <body>
        <AuthProvider>
          <div className="app">
            <Sidebar />
            <main className="shell">{children}</main>
          </div>
        </AuthProvider>
      </body>
    </html>
  );
}
