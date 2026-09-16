import { describe, expect, it } from "vitest";
import { DEFAULT_PAGE_SIZE, isPageEnvelope, toQueryString } from "./swr";

/**
 * 分页信封的判据（§1.12d）。
 *
 * 为什么这个判据值得单独测：`fetcher` 对 `{code, data}` 会解包、对裸对象原样返回，
 * 所以**旧形状**（`{code, message, data: [...]}`，即分页之前那 50 条的数组）
 * 会被解成一个数组，`data.items` 得到 `undefined`，页面渲染成空列表 ——
 * 看上去就是"库里没有数据"。`isPageEnvelope` 的唯一职责就是让这种错**响亮**。
 *
 * 这里全部用**真响应体**（从后端 `page_payload` 抄下来的形状），不是构造的理想对象：
 * 判据的失效方式通常是"现场形态与设想的差一个字段"，用构造对象测不出来。
 */

/** 后端 `core/pagination.page_payload` 的真实输出形状。 */
const realEnvelope = {
  items: [{ id: 3 }, { id: 2 }, { id: 1 }],
  total: 25,
  page: 2,
  page_size: 10,
  pages: 3,
};

describe("isPageEnvelope", () => {
  it("认得后端 page_payload 的真实形状", () => {
    expect(isPageEnvelope(realEnvelope)).toBe(true);
  });

  it("空结果是合法的分页信封（pages 为 0，不是 1）", () => {
    // 「共 0 条、第 0 页」是后端刻意区分的状态，不能因为 items 为空就判成"不是信封"
    expect(
      isPageEnvelope({ items: [], total: 0, page: 1, page_size: 20, pages: 0 })
    ).toBe(true);
  });

  it("旧形状（裸数组）判否 —— 这是分页之前所有列表端点的响应", () => {
    // `fetcher` 会把 `{code, data:[...]}` 解成数组，正是这个形状
    expect(isPageEnvelope([{ id: 1 }, { id: 2 }])).toBe(false);
  });

  it("`{code, message, data}` 包装体本身不是信封", () => {
    // fetcher 会把它解包，解包之后才是信封；包装体本身不该被判成信封，
    // 否则漏掉解包时会拿 `data.items` 去读一个不存在的字段
    expect(
      isPageEnvelope({ code: 200, message: "success", data: realEnvelope })
    ).toBe(false);
  });

  it("少任何一个字段都判否，而不是凑合能用", () => {
    for (const key of ["items", "total", "page", "page_size", "pages"] as const) {
      const broken: Record<string, unknown> = { ...realEnvelope };
      delete broken[key];
      expect(isPageEnvelope(broken), `缺 ${key} 时应判否`).toBe(false);
    }
  });

  it("字段名是下划线的 page_size，驼峰 pageSize 不算", () => {
    // 这是**线上契约**：与后端 `PageOut`、与 OpenAPI 文档逐字一致。
    // 判据放宽成"认 pageSize"会让前端悄悄容忍一个后端从没发过的字段名。
    const { page_size: _omit, ...camel } = realEnvelope;
    expect(isPageEnvelope({ ...camel, pageSize: 10 })).toBe(false);
  });

  it("类型不对也判否：total 是字符串时不能靠 `?? 0` 兜住", () => {
    // `"25" ?? 0` 是 `"25"`，页面会把它渲染成"共 25 条"看上去正常，
    // 而 `pages` 的算术会悄悄变成字符串拼接
    expect(isPageEnvelope({ ...realEnvelope, total: "25" })).toBe(false);
    expect(isPageEnvelope({ ...realEnvelope, items: null })).toBe(false);
  });

  it("null / 字符串 / undefined 一律判否", () => {
    for (const v of [null, undefined, "ok", 42, true]) {
      expect(isPageEnvelope(v)).toBe(false);
    }
  });
});

describe("DEFAULT_PAGE_SIZE", () => {
  it("是 20，与后端 core/pagination.DEFAULT_PAGE_SIZE 对齐", () => {
    // 前端必须有这个默认值（不发 page_size 就发不出第一次请求），
    // 但**真正生效的值以后端回显的 page_size 为准** —— 请求值超上限时后端会截断。
    // 后端那边的交叉校验在 tests/test_pagination.py 里（它解析本文件所在的 ui/index.tsx）。
    expect(DEFAULT_PAGE_SIZE).toBe(20);
  });
});

describe("toQueryString", () => {
  it("空值一律不出现（undefined / null / 空串 / 纯空白）", () => {
    // 这是"静默空结果"的源头：`?action=` 在 FastAPI 里是**空串而不是 None**，
    // 后端会拼出 `WHERE action = ''` —— 静默返回空列表，用户以为"没人做过这事"。
    // 后端 `_blank_to_none` 是另一道闸（别的客户端也会发空值），前端这道同样要有。
    expect(
      toQueryString({ a: undefined, b: null, c: "", d: "   ", keep: "x" })
    ).toBe("keep=x");
  });

  it("值会 trim —— 输入框带出来的空格是两个不同的筛选条件", () => {
    expect(toQueryString({ action: "  user.create  " })).toBe("action=user.create");
  });

  it("转义交给 URLSearchParams：路径里的 / 与 & 不能被手拼坏", () => {
    // 手拼的现场：`path=/api/v1/a&b` 会被后端切成两个参数，
    // 收到的 path 变成 `/api/v1/a` —— 请求成功了，筛的是别的东西。
    const qs = toQueryString({ path: "/api/v1/a&b", request_id: "req 1" });
    const sp = new URLSearchParams(qs);
    expect(sp.get("path")).toBe("/api/v1/a&b");
    expect(sp.get("request_id")).toBe("req 1");
    expect(sp.getAll("b")).toEqual([]); // 没有被切出一个叫 b 的参数
  });

  it("保持插入顺序（分页 key 的形态依赖它，改顺序会变成另一条缓存）", () => {
    expect(toQueryString({ page: 1, page_size: 20 })).toBe("page=1&page_size=20");
  });

  it("数字 0 是值，不是空", () => {
    // `0` 在 `if (!value)` 下会被当成空丢掉 —— 页码/数量类的参数一旦被吞，
    // 请求就退回后端默认值，而调用方以为自己传了。
    expect(toQueryString({ page: 0 })).toBe("page=0");
  });
});
