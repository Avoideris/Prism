import type { Metadata, Viewport } from "next";
import { Inter } from "next/font/google";
import localFont from "next/font/local";
import { SCHEMES, DEFAULT_SCHEME } from "@/lib/themes";
import "./globals.css";

/* Inter，挂为 CSS 变量供 Tailwind fontFamily 引用 */
const inter = Inter({
  subsets: ["latin"],
  variable: "--font-inter",
  display: "swap",
});

/* Fustat Bold：门面页（/login）的大标题与品牌字标用，经 --font-fustat 引用。
   next/font/google 没有它（Next 14.2 的字体清单早于 Fustat 发布），所以本地化：
   woff2 躺在 src/app/fonts/ 随仓库发布（latin 子集，Google Fonts OFL 字体）。
   只覆盖拉丁字形，中文标题按 font-family 顺序落回系统字体，属预期。 */
const fustat = localFont({
  src: "./fonts/Fustat-Bold.woff2",
  weight: "700",
  variable: "--font-fustat",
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
    apple: [
      { url: "/apple-touch-icon.png", type: "image/png", sizes: "180x180" },
    ],
  },
};

export const viewport: Viewport = {
  /* 取自默认配色 frost 的 background token（210 30% 99% / 215 28% 12%） */
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#fafbfd" },
    { media: "(prefers-color-scheme: dark)", color: "#161a24" },
  ],
};

/* 防首屏闪色：hydration 前据 localStorage 注入 .dark 类 + 选中色相的 CSS 变量 + 材质属性。
   token 表由构建期从 themes.ts 序列化注入，运行时单一数据源。
   材质解析优先级与 resolveMaterial 一致：持久值 → 色板的 defaultMaterial → solid。 */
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
    <html lang="zh-CN" className={`${inter.variable} ${fustat.variable}`} suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: themeScript }} />
      </head>
      <body>{children}</body>
    </html>
  );
}
