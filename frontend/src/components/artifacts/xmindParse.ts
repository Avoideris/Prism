// XMind 产物解析。.xmind 本质是 ZIP：
//   - XMind 2021+（Zen/新版）：content.json，sheets[].rootTopic 树（title + children.attached）
//   - XMind 8（老版）：content.xml，<sheet><topic> 树（children/topics[@type=attached]）
// XML 用 @xmldom/xmldom：浏览器与 Node 同一套代码，且不解析外部实体（无 XXE 面）。
// 只读解析，不执行任何内容。
import { unzipSync, strFromU8 } from "fflate";
import { DOMParser as XmlDOMParser } from "@xmldom/xmldom";

export interface XmindNode {
  title: string;
  children: XmindNode[];
}

export interface XmindSheet {
  title: string;
  root: XmindNode;
}

export interface XmindDoc {
  format: "xmind-2021" | "xmind-8";
  sheets: XmindSheet[];
}

export function isXmindFile(filename: string): boolean {
  return /\.xmind$/i.test(filename);
}

export function parseXmind(data: ArrayBuffer | Uint8Array): XmindDoc {
  const bytes =
    data instanceof Uint8Array ? data : new Uint8Array(data instanceof ArrayBuffer ? data : (data as never));
  let files: Record<string, Uint8Array>;
  try {
    files = unzipSync(bytes);
  } catch {
    throw new Error("不是有效的 XMind 文件（无法按 ZIP 解开）");
  }
  if (files["content.json"]) {
    return { format: "xmind-2021", sheets: parseContentJson(strFromU8(files["content.json"])) };
  }
  if (files["content.xml"]) {
    return { format: "xmind-8", sheets: parseContentXml(strFromU8(files["content.xml"])) };
  }
  throw new Error("XMind 包里没有 content.json / content.xml，无法解析");
}

function parseContentJson(text: string): XmindSheet[] {
  let raw: unknown;
  try {
    raw = JSON.parse(text);
  } catch {
    throw new Error("content.json 不是合法 JSON");
  }
  const sheets = Array.isArray(raw) ? raw : [];
  return sheets.map((s) => {
    const sheet = s as { title?: unknown; rootTopic?: unknown };
    return {
      title: typeof sheet.title === "string" ? sheet.title : "",
      root: fromJsonTopic(sheet.rootTopic),
    };
  });
}

function fromJsonTopic(t: unknown): XmindNode {
  const topic = (t ?? {}) as { title?: unknown; children?: { attached?: unknown[] } };
  const attached = Array.isArray(topic.children?.attached) ? topic.children!.attached! : [];
  return {
    title: typeof topic.title === "string" ? topic.title : "",
    children: attached.map(fromJsonTopic),
  };
}

function parseXmlOrThrow(text: string) {
  try {
    return new XmlDOMParser().parseFromString(text, "text/xml");
  } catch {
    throw new Error("XMind 的 content.xml 解析失败（文件可能已损坏），请下载查看。");
  }
}

function parseContentXml(text: string): XmindSheet[] {
  const doc = parseXmlOrThrow(text);
  const sheetEls = Array.from(doc.getElementsByTagName("sheet"));
  if (sheetEls.length === 0) throw new Error("content.xml 里没有 <sheet>，无法解析");
  return sheetEls.map((sheetEl) => {
    const titleEl = Array.from(sheetEl.childNodes).find(
      (n) => n.nodeType === 1 && n.nodeName === "title",
    ) as Element | undefined;
    const rootTopicEl = Array.from(sheetEl.childNodes).find(
      (n) => n.nodeType === 1 && n.nodeName === "topic",
    ) as Element | undefined;
    return {
      title: titleEl ? (titleEl.textContent ?? "").trim() : "",
      root: rootTopicEl ? fromXmlTopic(rootTopicEl) : { title: "", children: [] },
    };
  });
}

function fromXmlTopic(el: Element): XmindNode {
  let title = "";
  for (const n of Array.from(el.childNodes)) {
    if (n.nodeType === 1 && n.nodeName === "title") {
      title = (n.textContent ?? "").trim();
      break;
    }
  }
  const children: XmindNode[] = [];
  for (const n of Array.from(el.childNodes)) {
    if (n.nodeType !== 1 || n.nodeName !== "children") continue;
    for (const topics of Array.from(n.childNodes)) {
      if (topics.nodeType !== 1 || topics.nodeName !== "topics") continue;
      // detached（游离主题）不进预览树
      if ((topics as Element).getAttribute("type") !== "attached") continue;
      for (const t of Array.from(topics.childNodes)) {
        if (t.nodeType === 1 && t.nodeName === "topic") children.push(fromXmlTopic(t as Element));
      }
    }
  }
  return { title, children };
}
