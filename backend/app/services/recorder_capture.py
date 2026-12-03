"""注入页面的录制采集脚本（`add_init_script` 用）。

注入式而非轮询 DOM：动作要带"用户点的是哪个元素"，点击/输入事件是唯一可靠来源。注入脚本只汇报事实
（做了什么、候选定位器有哪些）；候选是否唯一、采用哪一个由 bridge 用 Playwright 引擎验证
（页面的 querySelectorAll 与 Playwright 选择器引擎语义不同）。

采集口径（与 `recorder_script` 动作词表对齐）：
- 同元素连续 input 合并成一次 fill（失焦/500ms 空闲/下次点击/录制结束时 flush）；
- Enter/Tab/Escape → press（textarea 里 Enter 是换行）；select → select_option（先 value 再 label）；
- checkbox/radio → set_checked；单击延后 220ms 上报（双击时撤掉，否则记成 click+click+dblclick）；
- 滚轮 → scroll（无定位器，value="dx,dy" 像素）：连续滚动在 300ms 空闲内累加合并成一步，
  下次点击/按键/失焦/录制结束时 flush（没人想在步骤里看到几十条「滚动」）；
- iframe 内操作与 input[type=file] 无对应动作，照实上报 warning、不静默丢。

脚本在每个 frame 执行；非顶层 frame 只报一次 warning 后不再采集（frame 内选择器离开 frame 无意义）。
"""
from __future__ import annotations

# 采集口径一变就要改这个版本号：它会随会话日志与 ready 事件一起报出来，
# 出问题时能直接分辨「是页面脚本旧了」还是「是 bridge 旧了」。
SCRIPT_VERSION = "2"

INIT_SCRIPT = r"""
(function () {
  if (window.__prismRecorderInstalled) return;
  window.__prismRecorderInstalled = true;

  var FILL_IDLE_MS = 500;
  var CLICK_GRACE_MS = 220;
  var SCROLL_IDLE_MS = 300;
  var TEXT_MAX = 4096;
  var warned = {};

  function send(payload) {
    // 管道断了（后端已经在收尾）时不再抛：页面脚本不该把自己的异常丢给被测页面
    try { window.__prism_report(payload); } catch (e) { /* ignore */ }
  }

  function warnOnce(key, message) {
    if (warned[key]) return;
    warned[key] = true;
    send({ kind: "warning", message: message });
  }

  if (window.top !== window.self) {
    // 非顶层 frame：选择器在 frame 外无意义，统一报一次就停
    warnOnce("iframe", "iframe 内的操作暂无对应步骤动作（frame_locator 不支持）");
    return;
  }

  var IMPLICIT_ROLES = {
    BUTTON: "button", A: "link", SELECT: "combobox", TEXTAREA: "textbox",
    SUMMARY: "button", OPTION: "option", H1: "heading", H2: "heading", H3: "heading",
    IMG: "img", TABLE: "table", FORM: "form", LABEL: "label"
  };
  var INPUT_ROLES = {
    button: "button", submit: "button", reset: "button", image: "button",
    checkbox: "checkbox", radio: "radio", range: "slider", number: "spinbutton",
    search: "searchbox", email: "textbox", tel: "textbox", url: "textbox",
    text: "textbox", password: "textbox"
  };

  function attrSelector(name, value) {
    return "[" + name + "=\"" + String(value).replace(/\\/g, "\\\\").replace(/"/g, "\\\"") + "\"]";
  }

  function tagOf(el) { return el.tagName ? el.tagName.toLowerCase() : ""; }

  function roleOf(el) {
    var explicit = el.getAttribute && el.getAttribute("role");
    if (explicit && explicit.trim()) return explicit.trim().split(/\s+/)[0];
    var tag = el.tagName;
    if (tag === "INPUT") {
      var type = (el.getAttribute("type") || "text").toLowerCase();
      return INPUT_ROLES[type] || "textbox";
    }
    return IMPLICIT_ROLES[tag] || "";
  }

  function visibleText(el) {
    var text = el.innerText != null ? el.innerText : (el.textContent || "");
    return String(text).replace(/\s+/g, " ").trim();
  }

  function accessibleName(el) {
    var aria = el.getAttribute && el.getAttribute("aria-label");
    if (aria && aria.trim()) return aria.trim();
    var role = roleOf(el);
    if (role === "textbox" || role === "searchbox" || role === "spinbutton") {
      var ph = el.getAttribute("placeholder");
      if (ph && ph.trim()) return ph.trim();
    }
    if (role === "button" || role === "link") {
      var text = visibleText(el);
      if (text) return text;
      var value = el.getAttribute("value");
      if (value && value.trim()) return value.trim();
    }
    return "";
  }

  function uniqueId(el) {
    var id = el.getAttribute && el.getAttribute("id");
    if (!id || /\s/.test(id)) return "";
    try {
      if (document.querySelectorAll(attrSelector("id", id)).length === 1) return id;
    } catch (e) { /* 选择器不合法就放弃 #id 候选 */ }
    return "";
  }

  function cssPath(el) {
    var parts = [];
    var node = el;
    while (node && node.nodeType === 1 && parts.length < 6) {
      var id = uniqueId(node);
      if (id) { parts.unshift("#" + id); break; }
      var tag = tagOf(node);
      var parent = node.parentElement;
      if (parent) {
        var same = [];
        for (var i = 0; i < parent.children.length; i++) {
          if (parent.children[i].tagName === node.tagName) same.push(parent.children[i]);
        }
        if (same.length > 1) tag += ":nth-of-type(" + (same.indexOf(node) + 1) + ")";
      }
      parts.unshift(tag);
      node = parent;
      if (!node || node === document.body) break;
    }
    return parts.join(" > ");
  }

  function candidatesFor(el) {
    if (!el || el.nodeType !== 1) return [];
    var list = [];
    var testid = el.getAttribute && (el.getAttribute("data-testid") || el.getAttribute("data-test"));
    if (testid && testid.trim()) list.push({ kind: "testid", value: testid.trim() });
    var id = uniqueId(el);
    if (id) list.push({ kind: "id", value: id });
    var name = el.getAttribute && el.getAttribute("name");
    if (name && name.trim()) list.push({ kind: "name", value: name.trim() });
    var role = roleOf(el);
    if (role) {
      var acc = accessibleName(el);
      if (acc) list.push({ kind: "role", role: role, name: acc.slice(0, 128) });
      else list.push({ kind: "role", role: role });
    }
    var label = "";
    if (el.labels && el.labels.length) label = visibleText(el.labels[0]);
    if (!label && el.getAttribute) label = (el.getAttribute("aria-label") || "").trim();
    if (label) list.push({ kind: "label", value: label.slice(0, 128) });
    var placeholder = el.getAttribute && el.getAttribute("placeholder");
    if (placeholder && placeholder.trim()) list.push({ kind: "placeholder", value: placeholder.trim() });
    var text = visibleText(el);
    if (text && text.length <= 64) list.push({ kind: "text", value: text, exact: true });
    var path = cssPath(el);
    if (path) list.push({ kind: "css", value: path });
    return list;
  }

  function readValue(el) {
    if (el.isContentEditable) return visibleText(el);
    if (el.value == null) return "";
    return String(el.value).slice(0, TEXT_MAX);
  }

  function isTextEntry(el) {
    if (!el || el.nodeType !== 1) return false;
    if (el.isContentEditable) return true;
    var tag = el.tagName;
    if (tag === "TEXTAREA") return true;
    if (tag !== "INPUT") return false;
    var type = (el.getAttribute("type") || "text").toLowerCase();
    return ["text", "search", "email", "tel", "url", "password", "number"].indexOf(type) >= 0;
  }

  var pendingFill = null;
  var fillTimer = null;
  var pendingClick = null;
  var clickTimer = null;
  var pendingScroll = null;
  var scrollTimer = null;

  function settleFill() {
    if (fillTimer) { clearTimeout(fillTimer); fillTimer = null; }
    if (!pendingFill) return;
    var fill = pendingFill;
    pendingFill = null;
    send({ kind: "action", action: "fill", candidates: fill.candidates, value: fill.value });
  }

  function settleClick() {
    if (clickTimer) { clearTimeout(clickTimer); clickTimer = null; }
    if (!pendingClick) return;
    var click = pendingClick;
    pendingClick = null;
    send({ kind: "action", action: "click", candidates: click.candidates });
  }

  function settleScroll() {
    if (scrollTimer) { clearTimeout(scrollTimer); scrollTimer = null; }
    if (!pendingScroll) return;
    var scroll = pendingScroll;
    pendingScroll = null;
    // 无定位器：整页滚轮，累加后的像素 delta 作为 value（"dx,dy"）
    send({ kind: "action", action: "scroll", value: scroll.dx + "," + scroll.dy });
  }

  function isFileInput(el) {
    return el && el.tagName === "INPUT" && (el.getAttribute("type") || "").toLowerCase() === "file";
  }

  document.addEventListener("click", function (event) {
    if (isFileInput(event.target)) {
      // 上传的是一份本机文件，服务器端执行环境里没有它：没有对应步骤动作，如实报出来
      warnOnce("file", "文件上传（input[type=file]）暂无对应步骤动作");
      return;
    }
    settleFill();
    settleScroll();
    // 上一次待发的点击落在**另一个**元素上：它不可能是双击的前半，立刻落定，
    // 别再等 220ms —— 等下去会被这次的 pendingClick 顶掉，那一步就凭空消失了
    if (pendingClick && pendingClick.el !== event.target) settleClick();
    if (clickTimer) clearTimeout(clickTimer);
    pendingClick = { el: event.target, candidates: candidatesFor(event.target) };
    clickTimer = setTimeout(settleClick, CLICK_GRACE_MS);
  }, true);

  document.addEventListener("dblclick", function (event) {
    // 双击会先来两次 click：撤掉待发的单击，只报 dblclick
    if (pendingClick && pendingClick.el === event.target) {
      if (clickTimer) { clearTimeout(clickTimer); clickTimer = null; }
      pendingClick = null;
    } else {
      settleClick();
    }
    settleFill();
    send({ kind: "action", action: "dblclick", candidates: candidatesFor(event.target) });
  }, true);

  document.addEventListener("input", function (event) {
    if (!isTextEntry(event.target)) return;
    pendingFill = {
      candidates: candidatesFor(event.target),
      value: readValue(event.target)
    };
    if (fillTimer) clearTimeout(fillTimer);
    fillTimer = setTimeout(settleFill, FILL_IDLE_MS);
  }, true);

  document.addEventListener("change", function (event) {
    var el = event.target;
    if (!el || el.nodeType !== 1) return;
    var tag = el.tagName;
    var type = (el.getAttribute("type") || "").toLowerCase();
    if (tag === "INPUT" && (type === "checkbox" || type === "radio")) {
      settleFill();
      send({
        kind: "action", action: "set_checked",
        candidates: candidatesFor(el), value: el.checked ? "true" : "false"
      });
      return;
    }
    if (tag === "SELECT") {
      settleFill();
      var option = el.selectedOptions && el.selectedOptions.length ? el.selectedOptions[0] : null;
      var label = option ? visibleText(option) : "";
      if (!label) label = String(el.value || "");
      send({ kind: "action", action: "select_option", candidates: candidatesFor(el), value: label });
    }
  }, true);

  document.addEventListener("focusout", settleFill, true);

  // 滚轮：累加 delta，300ms 空闲内合并成一步（下次点击/按键/失焦/录制结束时落定）。
  // 用的是 DOM wheel 事件 —— bridge 转发的 CDP mouseWheel 会在页面里触发真实 wheel。
  document.addEventListener("wheel", function (event) {
    settleFill();
    settleClick();
    if (!pendingScroll) pendingScroll = { dx: 0, dy: 0 };
    pendingScroll.dx += Math.round(event.deltaX || 0);
    pendingScroll.dy += Math.round(event.deltaY || 0);
    if (scrollTimer) clearTimeout(scrollTimer);
    scrollTimer = setTimeout(settleScroll, SCROLL_IDLE_MS);
  }, true);

  document.addEventListener("submit", function () {
    // 提交意味着这次输入结束了：先落定，免得最后一次输入卡在 500ms 空闲里
    settleFill();
  }, true);

  document.addEventListener("keydown", function (event) {
    if (event.key !== "Enter" && event.key !== "Tab" && event.key !== "Escape") return;
    var el = event.target;
    if (event.key === "Enter" && el && el.tagName === "TEXTAREA") return; // 换行不算按键动作
    settleFill();
    settleClick();
    settleScroll();
    send({ kind: "action", action: "press", candidates: candidatesFor(el), value: event.key });
  }, true);

  // bridge 在收尾前主动调用：把还没到 500ms 空闲的最后一次输入落定
  window.__prismFlush = function () {
    settleClick();
    settleFill();
    settleScroll();
  };
})();
"""
