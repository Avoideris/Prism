import type { Metadata, Viewport } from "next";
import { Toaster } from "sonner";
import localFont from "next/font/local";
import { SCHEMES, DEFAULT_SCHEME } from "@/lib/themes";
import { SessionHydrator } from "@/lib/SessionHydrator";
import "./globals.css";

const inter = localFont({
  src: "./fonts/inter-latin.woff2",
  weight: "100 900",
  variable: "--font-inter",
  display: "swap",
});

export const metadata: Metadata = {
  title: "API 自动化测试平台",
  description: "统一 API 测试与管理平台",
  icons: {
    icon: [
      { url: "/favicon.ico", sizes: "any" },
      { url: "/icon.svg", type: "image/svg+xml" },
      { url: "/icon-512.png", type: "image/png", sizes: "512x512" },
    ],
    shortcut: "/favicon.ico",
    apple: [{ url: "/apple-touch-icon.png", type: "image/png", sizes: "180x180" }],
  },
};

export const viewport: Viewport = {
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#fafbfd" },
    { media: "(prefers-color-scheme: dark)", color: "#161a24" },
  ],
};

const themeScript = `(function(){try{
  var T=${JSON.stringify(SCHEMES)};
  var SC="${DEFAULT_SCHEME}";
  var m=localStorage.getItem('theme');
  var dark = m==='dark' || (!m && window.matchMedia('(prefers-color-scheme: dark)').matches);
  if(dark){document.documentElement.classList.add('dark');}
  var sc=localStorage.getItem('color-scheme');
  var ok=false; for(var i=0;i<T.length;i++){if(T[i].key===sc){ok=true;break;}}
  if(!ok){sc=SC;}
  document.documentElement.setAttribute('data-color-scheme',sc);
  var mode=dark?'dark':'light';
  var s=null; for(var j=0;j<T.length;j++){if(T[j].key===sc){s=T[j];break;}}
  if(s){var t=s.tokens[mode];for(var k in t){document.documentElement.style.setProperty('--'+k,t[k]);}}
  var mat=localStorage.getItem('material');
  if(mat!=='solid'&&mat!=='glass'){mat=(s&&s.defaultMaterial)||'solid';}
  document.documentElement.setAttribute('data-material',mat);
}catch(e){}})();`;

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="zh-CN" className={inter.variable} suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: themeScript }} />
      </head>
      <body>
        <SessionHydrator />
        {children}
        <Toaster richColors position="top-center" />
      </body>
    </html>
  );
}
