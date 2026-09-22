import { navigation, type NavFallbackItem } from "@/config/navigation";

/**
 * 门面页（`/login`）上所有会被人当成事实读的文字与数字 —— 单一真相来源。
 *
 * 为什么单独立这一份而不写在 JSX 里：本仓在这个页面上栽过一次。第十四～二十三轮的
 * 品牌立方体六面刻着 pytest 用法，其中 `-n auto` / `conftest.py` / `fixture` 三条
 * 平台压根没有（并发是 `pytest_driver._run_parallel` 的 ThreadPoolExecutor，不是 xdist；
 * 执行链路里没有 conftest；fixture 只存在于录制脚本借用的 pytest-playwright 插件）。
 * 字刻在贴图上，看着都很像真的 —— 结论是「文案没有断言就一定会漂成假话」。
 *
 * 所以这里的数字**一个都不许手写**（唯一例外见 {@link BUILTIN_COUNT}，那条跨语言核对）：
 *   - {@link PAGE_COUNT}   从 `config/navigation` 的叶子路径数出来
 *   - {@link MODULE_COUNT} 从 `config/navigation` 的顶层节点数出来
 * 加一页界面上的数字自己跟着走，`content.test.ts` 再从另一头钉一遍。
 *
 * 文案的判据同上：只允许说执行链路里指得出出处的事。当前几句的出处 ——
 *   「用例在平台统一维护」  `design/apis|elements|cases|suites` 四页 + `models/testdesign.py`
 *   「执行时编译成 pytest 测试项」 `runner/test_atp_cases.py::pytest_generate_tests` 把每个
 *                            执行项编译成测试项，驱动是 `runner/pytest_driver.py`
 *   「通过 / 失败 / 跳过按原生语义记账」 `_marks` 把「未启用」编成 `pytest.mark.skip`、
 *                            「预期失败」编成 `pytest.mark.xfail(strict=False)`
 *   「报告归档为 Allure」    `pytest_driver.py` 装了 allure-pytest 时追加 `--alluredir`
 * 改文案前照着核一遍；核不出来的那句不许上墙 —— 那时它就不是事实，是广告词。
 */

/** 展平导航树，收集所有真实存在的叶子页路径。 */
function leafPaths(nodes: readonly NavFallbackItem[]): string[] {
  const out: string[] = [];
  for (const n of nodes) {
    if (n.children?.length) out.push(...leafPaths(n.children));
    else if (n.path) out.push(n.path);
  }
  return out;
}

export const PAGE_PATHS: readonly string[] = leafPaths(navigation);
export const PAGE_COUNT = PAGE_PATHS.length;
export const MODULE_COUNT = navigation.length;

/**
 * 内置函数条数。**唯一一个手写的数字**，因为注册表在后端 Python 里
 * （`backend/app/runner/builtins.py` 的 `REGISTRY`），而 `GET /design/builtins`
 * 挂着 `get_current_user_dep` —— 未登录的门面页取不到，只能在构建期钉。
 * `content.test.ts` 直接解析那个 .py 文件核对条数，改了注册表这里不同步就红。
 */
export const BUILTIN_COUNT = 18;

/**
 * 徽标条（hero 第一行，11.5px 蓝字带箭头）。参照稿那一格是"社会证明"，
 * 平台没有社会证明可写，就换成两个**数得出来的**事实。两个数都不是手写的。
 */
export const BADGE = `${PAGE_COUNT} 个功能页 · ${BUILTIN_COUNT} 个内置函数`;

/**
 * 标题。**一句话，让它自己在 `max-w-xs`（320px）里折行**——不再像上一版那样按设计稿
 * 手工断行。原因是这一版的字号只有 1.5rem/1.75rem 且容器固定 320px，断行位置随
 * `sm:` 断点变；手写数组会在其中一档留下孤字。
 */
export const HEADLINE = "用例在平台统一维护，执行时编译成 pytest 测试项。";

/** 副文案，13px 灰字。一句，同样自己折行。 */
export const SUBTEXT = "通过 / 失败 / 跳过按原生语义记账，报告归档为 Allure。";

/** 主行动按钮的文字。这页就是登录页，按钮唤起登录盒子而不是跳走。 */
export const CTA_LABEL = "登录平台";

/**
 * 底部技术栈条 —— 参照稿那个位置是「Trusted by …」的厂商 logo 墙。
 * 平台没有可列的客户名单，写厂商就是编社会证明（本文件存在的理由就是不许编）。
 * 换成平台**自己真的跑在上面**的技术栈，每条都能指到仓库里的出处：
 *   pytest   `runner/pytest_driver.py`（执行驱动）
 *   Allure   `pytest_driver.py` 追加 `--alluredir`（报告归档）
 *   FastAPI  `backend/app/main.py`（后端框架）
 *   Next.js  `frontend/`（本页就跑在它上面）
 *   MySQL    `docker-compose.yml` 的 mysql 服务 / DATABASE_URL
 */
export const STACK_HEADING = "平台自身的技术栈";
export const STACK: readonly string[] = ["pytest", "Allure", "FastAPI", "Next.js", "MySQL"];

/**
 * 登录盒子（模态卡）的标题与说明。
 *
 * 这两条不含技术断言，本来不受上面「必须指得出出处」那条约束；放这里只为守住
 * 「门面上的字一律出自本文件」——否则下一个人会顺手往 JSX 里再写一句，那条规矩就破了。
 * 说明里刻意不写"注册"：平台没有自助注册入口（`api/v1/auth.py` 只有 `POST /login`
 * 与 `GET /me` 两个路由），账号由管理员在用户管理里开通。
 */
export const FORM_TITLE = "登录平台";
export const FORM_HINT = "使用已开通的平台账号登录；首次访问请联系管理员。";

export interface NavEntry {
  title: string;
  /** 登录后要去的落点。未登录点它只是唤起表单并把这个路径记下来。 */
  path: string;
}

/**
 * 门面导航：四条，与参照稿的四条一一对应。
 *
 * `path` **从导航树现取**（顶层自己有 path 的用自己的，是组的用第一个子页），
 * 于是这四条指向的页一定真实存在，改菜单也不会让这里说谎。
 * `(main)` 的会话守卫跳回本页时**不带 `?next=`**（见那边的 `router.replace("/login")`），
 * 所以未登录点这四条不真的跳走——就地唤起表单、把落点记在组件 state 里，登录后再 push。
 */
function entry(title: string): NavEntry {
  const node = navigation.find((n) => n.title === title);
  // 取不到就落在 /dashboard 上；门禁那边会因为标题对不上而红，不会静默漂
  const path = node?.path ?? node?.children?.find((c) => c.path)?.path ?? "/dashboard";
  return { title, path };
}

export const NAV: readonly NavEntry[] = [
  entry("数据总览"),
  entry("测试设计"),
  entry("测试执行"),
  entry("AI 生态"),
];
