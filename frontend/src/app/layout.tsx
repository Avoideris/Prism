import type { Metadata, Viewport } from "next";
import { Inter } from "next/font/google";
import { SCHEMES, DEFAULT_SCHEME } from "@/lib/themes";
import "./globals.css";

/* Inter，挂为 CSS 变量供 Tailwind fontFamily 引用 */
const inter = Inter({
  subsets: ["latin"],
  variable: "--font-inter",
  display: "swap",
});

export const metadata: Metadata = {
  title: "API 自动化测试平台",
  description: "统一 API 测试与管理平台",
};

export const viewport: Viewport = {
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#fcfdfe" },
    { media: "(prefers-color-scheme: dark)", color: "#131722" },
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
    <html lang="zh-CN" className={inter.variable} suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: themeScript }} />
      </head>
      <body>{children}</body>
    </html>
  );
}
