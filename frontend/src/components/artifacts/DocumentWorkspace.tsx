"use client";

import { useEffect, useRef, useState } from "react";
import { ArrowLeft, Loader2, PencilLine } from "lucide-react";
import { Button } from "@/components/ui";
import { docxPreviewSrcDoc } from "@/components/artifacts/renderers";
import { getSkillArtifact, getSkillArtifactVersions, type SkillArtifactDetail, type SkillArtifactVersion } from "@/lib/hooks";

interface Heading { id: string; text: string; level: number }
function markdownSections(content: string) {
  const sections: { heading: Heading; body: string[] }[] = [];
  content.split("\n").forEach((line) => {
    const match = /^(#{1,6})\s+(.+)$/.exec(line);
    if (match) sections.push({ heading: { id: `section-${sections.length}`, text: match[2].trim(), level: match[1].length }, body: [] });
    else if (sections.length) sections[sections.length - 1].body.push(line);
  });
  return sections;
}

export function DocumentWorkspace({ detail, onClose, onContinue }: {
  detail: SkillArtifactDetail;
  onClose: () => void;
  onContinue: (artifactId: number) => void;
}) {
  const iframeRef = useRef<HTMLIFrameElement>(null);
  const sectionRefs = useRef<Record<string, HTMLElement | null>>({});
  const [headings, setHeadings] = useState<Heading[]>([]);
  const [activeDetail, setActiveDetail] = useState(detail);
  const [versions, setVersions] = useState<SkillArtifactVersion[]>([]);
  const [loadingVersion, setLoadingVersion] = useState(false);
  const sections = markdownSections(activeDetail.content ?? "");
  const preamble = activeDetail.content?.split(/^#{1,6}\s+.+$/m, 1)[0]?.trim();

  useEffect(() => { setActiveDetail(detail); }, [detail]);
  useEffect(() => {
    let cancelled = false;
    getSkillArtifactVersions(detail.id).then((items) => { if (!cancelled) setVersions(items); }).catch(() => setVersions([]));
    return () => { cancelled = true; };
  }, [detail.id]);
  useEffect(() => {
    if (activeDetail.content !== undefined) { setHeadings(markdownSections(activeDetail.content).map((s) => s.heading)); return; }
    if (!activeDetail.content_html) { setHeadings([]); return; }
    const parsed = new DOMParser().parseFromString(activeDetail.content_html, "text/html");
    setHeadings(Array.from(parsed.querySelectorAll("h1,h2,h3,h4,h5,h6")).map((h, i) => ({
      id: `section-${i}`, text: h.textContent?.trim() || `章节 ${i + 1}`, level: Number(h.tagName.slice(1)),
    })));
  }, [activeDetail.content, activeDetail.content_html]);

  function jumpTo(heading: Heading) {
    if (activeDetail.content !== undefined) sectionRefs.current[heading.id]?.scrollIntoView({ behavior: "smooth", block: "start" });
    else {
      const doc = iframeRef.current?.contentDocument;
      const node = doc?.getElementById(heading.id);
      node?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }

  function onDocumentLoad() {
    const nodes = iframeRef.current?.contentDocument?.querySelectorAll("h1,h2,h3,h4,h5,h6");
    nodes?.forEach((node, i) => { node.id = `section-${i}`; });
  }

  return (
    <div role="dialog" aria-modal="true" aria-label={`文档工作区：${activeDetail.filename}`} className="fixed inset-0 z-50 flex flex-col bg-background text-foreground">
      <header className="flex h-14 shrink-0 items-center justify-between border-b border-border px-5">
        <div className="flex min-w-0 items-center gap-3"><Button variant="ghost" aria-label="返回产物列表" onClick={onClose}><ArrowLeft className="h-4 w-4" /></Button><div className="min-w-0"><h1 className="truncate font-semibold">{activeDetail.filename}</h1><p className="text-caption text-muted-foreground">文档预览工作区</p></div></div>
        <div className="flex items-center gap-3">{versions.length > 1 && <label className="flex items-center gap-2 text-caption text-muted-foreground">版本<select aria-label="选择产物版本" value={activeDetail.id} disabled={loadingVersion} onChange={async (event) => { const id = Number(event.target.value); setLoadingVersion(true); try { setActiveDetail(await getSkillArtifact(id)); } finally { setLoadingVersion(false); } }} className="h-9 rounded-md border border-input bg-background px-2 text-small text-foreground">{versions.map((version) => <option key={version.id} value={version.id}>v{version.version_no}{version.id === detail.id ? "（当前）" : ""}</option>)}</select></label>}
        <Button onClick={() => onContinue(activeDetail.id)}><PencilLine className="h-4 w-4" />继续修改</Button></div>
      </header>
      <div className="flex min-h-0 flex-1">
        <aside className="w-64 shrink-0 overflow-y-auto border-r border-border p-4" aria-label="章节导航">
          <h2 className="mb-3 text-small font-semibold">章节</h2>
          {headings.length ? <nav className="space-y-1">{headings.map((h) => <button key={h.id} type="button" onClick={() => jumpTo(h)} className="block w-full truncate rounded px-2 py-1.5 text-left text-small text-muted-foreground hover:bg-muted hover:text-foreground" style={{ paddingLeft: `${8 + (h.level - 1) * 12}px` }}>{h.text}</button>)}</nav> : <p className="text-caption text-muted-foreground">{detail.content !== undefined || detail.content_html ? "此文档没有可识别的章节标题。" : "此文件类型暂不提供章节目录。"}</p>}
        </aside>
        <main className="min-w-0 flex-1 overflow-auto p-6">
          {activeDetail.content !== undefined ? <article className="mx-auto max-w-4xl space-y-4">{preamble && <pre className="whitespace-pre-wrap break-words font-sans text-body leading-7">{preamble}</pre>}{sections.map(({ heading, body }) => <section key={heading.id} id={heading.id} ref={(el) => { sectionRefs.current[heading.id] = el; }} className="scroll-mt-4"><h2 className="mb-2 text-xl font-semibold">{heading.text}</h2><pre className="whitespace-pre-wrap break-words font-sans text-body leading-7">{body.join("\n").trim()}</pre></section>)}{activeDetail.truncated && <p role="status" className="rounded border border-border p-3 text-small text-muted-foreground">预览内容已截断；继续修改会附上完整源文件。</p>}</article>
          : activeDetail.content_html ? <iframe ref={iframeRef} title={`${activeDetail.filename} 文档预览`} sandbox="allow-same-origin" srcDoc={docxPreviewSrcDoc(activeDetail.content_html)} onLoad={onDocumentLoad} className="mx-auto h-full min-h-[70vh] w-full max-w-5xl border-0 bg-white" />
           : activeDetail.kind === "pdf" && activeDetail.preview_url ? <embed title={`${activeDetail.filename} PDF 预览`} src={activeDetail.preview_url} type="application/pdf" className="h-full min-h-[70vh] w-full" />
           : activeDetail.kind === "image" && activeDetail.preview_url ? <img src={activeDetail.preview_url} alt={activeDetail.filename} className="mx-auto max-h-full max-w-full object-contain" />
          : <div className="flex h-full items-center justify-center text-small text-muted-foreground"><Loader2 className="mr-2 h-4 w-4" />该类型暂不支持工作区内预览，可继续修改或下载原文件。</div>}
        </main>
      </div>
    </div>
  );
}
