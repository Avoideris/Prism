"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  fetchRecordingFrame,
  sendRecordingInput,
  type RecordingInputEvent,
} from "@/lib/hooks";

/** 取帧节奏：约 8 拍/秒。后端在没有更新的帧时回 204（零字节），所以「帧没变」这一拍
 *  只是一次请求头的往返。再快也不会更流畅——录制进程那边 CDP 出帧本身就是节流的。 */
const FRAME_MS = 120;

/** 鼠标移动的合并窗口：约 30 次/秒。点击、按键、文字**不攒**，立刻发（见 `push`）。 */
const INPUT_FLUSH_MS = 33;
/** 单批上限，必须 ≤ 后端 `_MAX_EVENTS`(64)：攒过头整批会被 400 拒掉，那批就白丢了。 */
const INPUT_BATCH_MAX = 64;
/** 连击判定窗口与容差。落在窗口内、位置几乎不变的连点算双击/三击。 */
const MULTI_CLICK_MS = 400;
const MULTI_CLICK_SLOP = 4;

/** 解码一帧。`createImageBitmap` 直接给出一张能画进 canvas 的位图；老 Safari 没有它，
 *  回落 `<img>` + objectURL —— 那条路画完必须 revoke，否则每帧漏一个 blob。 */
async function decode(blob: Blob): Promise<ImageBitmap | HTMLImageElement> {
  if (typeof createImageBitmap === "function") return await createImageBitmap(blob);
  const url = URL.createObjectURL(blob);
  try {
    const image = new Image();
    await new Promise<void>((resolve, reject) => {
      image.onload = () => resolve();
      image.onerror = () => reject(new Error("画面解码失败"));
      image.src = url;
    });
    return image;
  } finally {
    URL.revokeObjectURL(url);
  }
}

function release(frame: ImageBitmap | HTMLImageElement) {
  if (frame instanceof ImageBitmap) frame.close();
}

/** 交给**本机浏览器**处理的键：刷新、控制台、元素检查、打印、保存。
 *  其余一律 `preventDefault`，否则空格会滚动整页、Tab 会把焦点跳出录制区、Ctrl+P 会弹
 *  打印框——用户以为自己在操作远端页面，实际动的是本机。 */
function isBrowserReserved(event: React.KeyboardEvent): boolean {
  if (event.key === "F5" || event.key === "F11" || event.key === "F12") return true;
  if (!event.ctrlKey && !event.metaKey) return false;
  const key = event.key.toLowerCase();
  if (key === "r" || key === "p" || key === "s") return true;
  return event.shiftKey && (key === "i" || key === "j" || key === "c");
}

function modsOf(event: {
  altKey: boolean;
  ctrlKey: boolean;
  metaKey: boolean;
  shiftKey: boolean;
}): string[] {
  const mods: string[] = [];
  if (event.altKey) mods.push("alt");
  if (event.ctrlKey) mods.push("ctrl");
  if (event.metaKey) mods.push("meta");
  if (event.shiftKey) mods.push("shift");
  return mods;
}

function buttonOf(button: number): "left" | "middle" | "right" {
  if (button === 1) return "middle";
  if (button === 2) return "right";
  return "left";
}

/** CDP 的按键事件里，这几个键**必须**带 text 才会在页面里产生效果（回车不换行、Tab 不跳格）。 */
function textFor(event: React.KeyboardEvent): string | undefined {
  if (event.key.length === 1) return event.key;
  if (event.key === "Enter") return "\r";
  if (event.key === "Tab") return "\t";
  return undefined;
}

/** 录制画面：取帧回显 + 指针/键盘/IME 输入转发。
 *
 *  画面是**静态图**（CDP 的 screencast 帧），里面有画面、没有指针，所以指针由本组件自己画：
 *  一个跟着鼠标走的合成指针覆盖在 canvas 上。这也是它必须是 DOM 覆盖层、而不能像别的
 *  远程桌面那样画进 canvas 的原因——canvas 只在**新帧到达**时重画，而帧在页面没变化时
 *  根本不会来（后端回 204），画进 canvas 的指针会卡在上一帧的位置不动。
 */
export function RecorderScreen({
  recordingId,
  live,
  onLost,
  fit = false,
}: {
  recordingId: string;
  /** 浏览器是否还活着（status 为 starting/ready）。false 时停掉取帧与输入转发。 */
  live: boolean;
  /** 会话没了（后端重启、已被停掉）时回调一次：上层就此收工并提示重开。 */
  onLost: (message: string) => void;
  /** 铺满模式：画布按 16:9 等比放大填满父容器（四周留黑边），用于全屏录制页。
   *  关（默认）时画布按原生像素显示、超出就滚动。 */
  fit?: boolean;
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  /** 承载键盘与 IME 的那一层。**必须可编辑**：没有 contenteditable 就不会有组字事件，
   *  中日韩输入法根本进不来（本地内容始终被清空，字只往远端走）。 */
  const surfaceRef = useRef<HTMLDivElement>(null);
  /** 合成指针的位置（相对画面容器的百分数）：本地鼠标指针被隐藏，只显示它。 */
  const [cursor, setCursor] = useState<{ left: number; top: number } | null>(null);

  // 回调与 live 都放 ref：效果只该因 recordingId 变化而重启，不该因为上层重渲染就断一次
  // 取帧循环（断一次就丢一拍的画面）。
  const lostRef = useRef(onLost);
  const liveRef = useRef(live);
  useEffect(() => {
    lostRef.current = onLost;
    liveRef.current = live;
  }, [onLost, live]);

  const draw = useCallback(async (blob: Blob) => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const frame = await decode(blob);
    const ctx = canvas.getContext("2d");
    if (!ctx) {
      release(frame);
      return;
    }
    // 画布的位图尺寸就是帧的原生像素（等于录制视口）：指针换算直接用
    // `canvas.width / rect.width`，不必管容器留白——留白在画布**外面**，指针永远在画布上。
    if (canvas.width !== frame.width) canvas.width = frame.width;
    if (canvas.height !== frame.height) canvas.height = frame.height;
    ctx.drawImage(frame, 0, 0);
    release(frame);
  }, []);

  useEffect(() => {
    if (!live) return;
    let alive = true;
    let timer: number | undefined;
    let since = 0;
    const tick = async () => {
      try {
        const frame = await fetchRecordingFrame(recordingId, since);
        if (!alive) return;
        if (frame) {
          since = frame.seq;
          await draw(frame.blob);
        }
      } catch (e) {
        if (!alive) return;
        // 取帧失败只有一种成因：会话没了（后端重启过、已被停掉）。说清就收工，
        // 继续按 8 拍/秒去敲一个必然失败的请求只会把日志刷满。
        lostRef.current(e instanceof Error ? e.message : "画面取不回来");
        return;
      }
      if (alive) timer = window.setTimeout(tick, FRAME_MS);
    };
    void tick();
    return () => {
      alive = false;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [live, recordingId, draw]);

  const queueRef = useRef<RecordingInputEvent[]>([]);
  const flushTimerRef = useRef<number | null>(null);

  const flush = useCallback(() => {
    if (flushTimerRef.current !== null) {
      window.clearTimeout(flushTimerRef.current);
      flushTimerRef.current = null;
    }
    const events = queueRef.current;
    if (!events.length) return;
    queueRef.current = [];
    // 失败不重试、也不弹错：输入是**实时信号**，补发一批过期坐标只会把点击打到别的元素上。
    // 真会话没了的话，取帧那一侧会先说清（见上面的 onLost）。
    void sendRecordingInput(recordingId, events).catch(() => {});
  }, [recordingId]);

  /** 入队一个事件。`immediate` 的用于点击/按键/文字：攒到最后一起发会让远端慢半拍，
   *  而「点了没反应」是这条路上最容易被误判成「功能坏了」的体验。 */
  const push = useCallback(
    (event: RecordingInputEvent, immediate = false) => {
      if (!liveRef.current) return;
      queueRef.current.push(event);
      if (immediate || queueRef.current.length >= INPUT_BATCH_MAX) {
        flush();
        return;
      }
      if (flushTimerRef.current === null) {
        flushTimerRef.current = window.setTimeout(flush, INPUT_FLUSH_MS);
      }
    },
    [flush],
  );

  // 卸载（停止录制、关弹窗）时把手上这批送出去：最后半拍的移动丢了无所谓，最后一下点击不能丢。
  useEffect(() => () => flush(), [flush]);

  /** 客户端坐标 → 录制视口坐标。**点哪打哪的唯一出处**：画面被 CSS 缩放过，
   *  直接发 CSS 坐标会让远端点的位置整体偏移（缩小到 60% 时差得尤其明显）。 */
  const pointOf = useCallback((clientX: number, clientY: number) => {
    const canvas = canvasRef.current;
    if (!canvas) return null;
    const rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    return {
      x: Math.round(((clientX - rect.left) / rect.width) * canvas.width),
      y: Math.round(((clientY - rect.top) / rect.height) * canvas.height),
    };
  }, []);

  const trackCursor = useCallback((clientX: number, clientY: number) => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    setCursor({
      left: ((clientX - rect.left) / rect.width) * 100,
      top: ((clientY - rect.top) / rect.height) * 100,
    });
  }, []);

  const lastClickRef = useRef<{ at: number; x: number; y: number; count: number } | null>(null);
  const downCountRef = useRef(1);

  const handlePointerDown = (event: React.PointerEvent<HTMLDivElement>) => {
    const point = pointOf(event.clientX, event.clientY);
    if (!point) return;
    // 指针捕获：把指针拖到画面外再松手时，pointerup 依然回到这一层——否则远端会一直按着
    // 左键，之后的点击全变成拖拽（用户只会觉得「点不动了」，看不出是本机跑掉了 up）
    event.currentTarget.setPointerCapture(event.pointerId);
    // 点画面就该能敲键盘：焦点给到承载键盘的那一层
    surfaceRef.current?.focus({ preventScroll: true });
    trackCursor(event.clientX, event.clientY);
    // 双击在 CDP 里是用 clickCount 表达的，不是「连发两次 down」——发成两次单击，
    // 远端的 dblclick 永远不触发（用户遇到的是「双击没反应」，看不出是转发层的错）。
    const now = performance.now();
    const last = lastClickRef.current;
    const count =
      last &&
      now - last.at < MULTI_CLICK_MS &&
      Math.abs(last.x - point.x) < MULTI_CLICK_SLOP &&
      Math.abs(last.y - point.y) < MULTI_CLICK_SLOP
        ? Math.min(last.count + 1, 3)
        : 1;
    lastClickRef.current = { at: now, x: point.x, y: point.y, count };
    downCountRef.current = count;
    push(
      {
        type: "mouse",
        action: "down",
        ...point,
        button: buttonOf(event.button),
        clickCount: count,
        mods: modsOf(event),
      },
      true,
    );
  };

  const handlePointerUp = (event: React.PointerEvent<HTMLDivElement>) => {
    const point = pointOf(event.clientX, event.clientY);
    if (!point) return;
    push(
      {
        type: "mouse",
        action: "up",
        ...point,
        button: buttonOf(event.button),
        clickCount: downCountRef.current,
        mods: modsOf(event),
      },
      true,
    );
  };

  const handlePointerMove = (event: React.PointerEvent<HTMLDivElement>) => {
    const point = pointOf(event.clientX, event.clientY);
    if (!point) return;
    trackCursor(event.clientX, event.clientY);
    // 同一拍里只留最后一次位置：中间的移动对远端没有额外信息，却会让 CDP 白跑好几趟。
    const queue = queueRef.current;
    const last = queue[queue.length - 1];
    if (last && last.type === "mouse" && last.action === "move") queue.pop();
    push({ type: "mouse", action: "move", ...point, mods: modsOf(event) });
  };

  // 滚轮必须用**原生**监听器：React 的 onWheel 是 passive 的，里面 preventDefault 会被
  // 忽略，于是滚动会同时作用在远端页面和本机弹窗上（弹窗滚到底，画面里的页面纹丝不动）。
  useEffect(() => {
    const node = surfaceRef.current;
    if (!node || !live) return;
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      const point = pointOf(event.clientX, event.clientY);
      if (!point) return;
      // deltaMode=LINE 时 delta 是「行数」（Firefox 常见），换算成像素再发，否则滚一格只动 3px
      const factor = event.deltaMode === 1 ? 16 : 1;
      push({
        type: "mouse",
        action: "wheel",
        ...point,
        dx: Math.round(event.deltaX * factor),
        dy: Math.round(event.deltaY * factor),
        mods: modsOf(event),
      });
    };
    node.addEventListener("wheel", onWheel, { passive: false });
    return () => node.removeEventListener("wheel", onWheel);
  }, [live, pointOf, push]);

  const clearSurface = useCallback(() => {
    const node = surfaceRef.current;
    if (node && node.textContent) node.textContent = "";
  }, []);

  const handleKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    // 组字过程中的按键（229）交给输入法，拦下来会把它弄坏
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (isBrowserReserved(event)) return;
    event.preventDefault();
    push(
      {
        type: "key",
        action: "down",
        key: event.key,
        code: event.code,
        // keyCode 已废弃但仍是唯一能给出 Windows 虚拟键码的途径，而 CDP 只认它
        vk: event.keyCode,
        mods: modsOf(event),
        text: textFor(event),
      },
      true,
    );
  };

  const handleKeyUp = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (isBrowserReserved(event)) return;
    event.preventDefault();
    push(
      {
        type: "key",
        action: "up",
        key: event.key,
        code: event.code,
        vk: event.keyCode,
        mods: modsOf(event),
      },
      true,
    );
  };

  const handleCompositionEnd = (event: React.CompositionEvent<HTMLDivElement>) => {
    const text = event.data;
    // 组字结果先本地产生再发走：清掉本地那份，字只往远端去（远端用 insertText 插入）
    clearSurface();
    if (text) push({ type: "text", text }, true);
  };

  // 两种版式共用同一块「画布 + 覆盖输入层 + 合成指针 + 关闭遮罩」，只有外框不同：
  //  · fit=false：画布按原生像素 1:1，超出就滚动（弹窗/窄栏用）。
  //  · fit=true ：外层 flex 居中铺黑底，内框按 16:9 等比放大填满父容器、四周留黑边；
  //    画布与覆盖层都 inset-0 贴合内框，指针换算用的 canvas rect 恰好等于内框，点哪打哪不偏。
  const inner = (
    <>
      <canvas
        ref={canvasRef}
        className={fit ? "absolute inset-0 h-full w-full cursor-none" : "block cursor-none"}
      />
      {/* 键盘、指针与 IME 的落点。这一层覆盖整块画面，所以指针事件在这里而不是 canvas 上
          （canvas 只负责显示画面）。**必须可编辑**：没有 contenteditable 就不会有组字事件，
          中日韩输入法根本进不来 —— 本地内容恒空（见 clearSurface），字只往远端走。 */}
      <div
        ref={surfaceRef}
        contentEditable
        suppressContentEditableWarning
        spellCheck={false}
        role="presentation"
        className="absolute inset-0 cursor-none outline-none"
        onPointerDown={handlePointerDown}
        onPointerUp={handlePointerUp}
        onPointerMove={handlePointerMove}
        onPointerLeave={() => setCursor(null)}
        onKeyDown={handleKeyDown}
        onKeyUp={handleKeyUp}
        onCompositionEnd={handleCompositionEnd}
        onInput={(event) => {
          // 组字过程中不要清：输入法正要读回自己的候选内容，清空会把它弄坏
          if (!(event.nativeEvent as InputEvent).isComposing) clearSurface();
        }}
      />
      {cursor ? (
        // 合成指针：画面里没有指针，而本机指针被 cursor-none 藏了，不画就等于「看不见自己点哪」
        <svg
          viewBox="0 0 12 18"
          aria-hidden
          className="pointer-events-none absolute h-4 w-3 -translate-x-[1px] -translate-y-[1px] drop-shadow-[0_1px_2px_rgba(0,0,0,0.5)]"
          style={{ left: `${cursor.left}%`, top: `${cursor.top}%` }}
        >
          <path d="M1 1 L1 15 L4.6 11.4 L7 17 L9.4 16 L7 10.6 L11.6 10.6 Z" fill="#fff" stroke="#111" strokeWidth="1" />
        </svg>
      ) : null}
      {!live ? (
        <div className="absolute inset-0 flex items-center justify-center bg-background/70 text-small text-muted-foreground">
          录制浏览器已关闭
        </div>
      ) : null}
    </>
  );

  if (fit) {
    return (
      <div className="flex h-full w-full items-center justify-center overflow-hidden bg-black">
        <div className="relative aspect-video max-h-full w-full max-w-full">{inner}</div>
      </div>
    );
  }

  return (
    <div className="relative max-h-[calc(100vh-11rem)] max-w-full overflow-auto rounded-md border border-border bg-muted/40">
      {/* 画布按录制视口的原生像素（1280×720）1:1 显示，不再被 CSS 拉伸/缩小 ——
          列宽不够时本容器自己出现滚动条，保证按钮/控件是「实际大小」、不会小到找不到。 */}
      {inner}
    </div>
  );
}
