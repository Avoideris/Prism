import { describe, expect, it } from "vitest";
import { composeDebugUrl, hasPlaceholder } from "./debugUrl";

describe("接口调试的请求地址预览", () => {
  it("把环境 base_url 与路径拼起来，多余的斜杠去掉", () => {
    expect(composeDebugUrl("/users", "http://127.0.0.1:8000").url).toBe(
      "http://127.0.0.1:8000/users"
    );
    expect(composeDebugUrl("/users", "http://127.0.0.1:8000/").url).toBe(
      "http://127.0.0.1:8000/users"
    );
  });

  it("路径本身是完整 URL 时忽略环境前缀（与后端同口径）", () => {
    const { url, warning } = composeDebugUrl("https://api.example.com/v1/ping", "http://x");
    expect(url).toBe("https://api.example.com/v1/ping");
    expect(warning).toBe("");
  });

  it("路径不带前导斜杠时也补一个，不粘连", () => {
    // 旧写法是裸 `base + path`，这里会拼出 "http://h/api/v1users"
    expect(composeDebugUrl("users", "http://h/api/v1").url).toBe("http://h/api/v1/users");
  });

  it("环境 base_url 的子路径必须保住", () => {
    // 后端刻意不用 urljoin 就是为了这个：urljoin 会把 /api/v1 整段丢掉
    expect(composeDebugUrl("/users", "http://h/api/v1").url).toBe("http://h/api/v1/users");
  });

  it("非 http 的 scheme 也算完整地址（与后端 _SCHEME 同口径）", () => {
    // UI 用例拿本地 HTML 当起始页是真实用法，执行侧不给它拼 base_url，预览也不能拼
    expect(composeDebugUrl("file:///C:/x.html", "http://h").url).toBe("file:///C:/x.html");
  });

  it("host:port 与盘符不是 scheme，仍按相对路径拼", () => {
    // urlsplit 会把它们的 scheme 判成 localhost / c，那种判法会漏拼 base_url
    expect(composeDebugUrl("localhost:3088/api", "http://h").url).toBe("http://h/localhost:3088/api");
  });

  it("路径里带 :// 不算完整地址", () => {
    expect(composeDebugUrl("/redirect?to=http://x", "http://h").url).toBe(
      "http://h/redirect?to=http://x"
    );
  });


  it("追加 query：路径自带 ? 时用 & 续上，不许拼出第二个问号", () => {
    expect(composeDebugUrl("/s?page=1", "http://h", [{ key: "kw", value: "abc" }]).url).toBe(
      "http://h/s?page=1&kw=abc"
    );
    expect(composeDebugUrl("/s", "http://h", [{ key: "kw", value: "abc" }]).url).toBe(
      "http://h/s?kw=abc"
    );
  });

  it("空 key 的行不进 query（编辑器里那行空白占位行）", () => {
    const { url } = composeDebugUrl("/s", "http://h", [
      { key: "  ", value: "x" },
      { key: "", value: "" },
      { key: "ok", value: "1" },
      { key: "off", value: "1", enabled: false },
    ]);
    expect(url).toBe("http://h/s?ok=1");
  });

  it("空值的 key 保留（`?flag=` 与不传 flag 对被测系统不是一回事）", () => {
    expect(composeDebugUrl("/s", "http://h", [{ key: "flag" }]).url).toBe("http://h/s?flag=");
  });

  it("占位符原样保留：渲染只发生在后端，预览不许自己替换", () => {
    const { url } = composeDebugUrl("/user/${uid}", "http://h", [
      { key: "ts", value: "${$timestamp}" },
    ]);
    expect(url).toBe("http://h/user/${uid}?ts=${$timestamp}");
  });

  it("没选环境且路径不完整时给出可读提示（httpx 那句报错对着界面毫无指向性）", () => {
    const { warning } = composeDebugUrl("/users", "");
    expect(warning).toContain("完整地址");
    // 但仍然给出能看的部分，不留空白
    expect(composeDebugUrl("/users", "").url).toBe("/users");
  });

  it("路径为空时提示填路径", () => {
    expect(composeDebugUrl("", "http://h").warning).toBe("请填写接口路径");
    expect(composeDebugUrl("   ", "http://h").warning).toBe("请填写接口路径");
  });

  it("识别两种占位符写法，且普通文本不误报", () => {
    expect(hasPlaceholder("/u/${uid}")).toBe(true);
    expect(hasPlaceholder("a", "{{$timestamp}}")).toBe(true);
    expect(hasPlaceholder("/users/1", null, undefined)).toBe(false);
    expect(hasPlaceholder()).toBe(false);
  });
});
