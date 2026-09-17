"""重新生成前端/后端解析口径比对夹具。

样本挑选原则：每个样本都要能**区分**一种可能的实现偏差。变异测试实测发现
原先 18 组里缺三种区分样本（表格行空内容、两横线分隔行、CJK 顿号有序列表），
导致对应的三处正则被改动时前端测试仍然全绿。
"""
import json
import pathlib
import sys

sys.path.insert(0, ".")
from app.services.skill_export import parse_blocks  # noqa: E402

SAMPLES = {
    "plain": "这是一段普通回复。\n\n第二段。",
    "heading": "# 一级\n### 三级 **粗体**\n####### 七个井号不算标题",
    "table_basic": "| 姓名 | 年龄 |\n|---|---|\n| 张三 | 30 |\n| 李四 | 4 |",
    "table_ragged": "| a | b | c |\n|---|---|---|\n| 1 |\n| 1 | 2 |",
    "table_escaped_pipe": "| 表达式 | 说明 |\n|---|---|\n| a \\| b | 或 |",
    "table_br": "| 步骤 | 说明 |\n|---|---|\n| 1 | 先做<br>再做<BR/>最后 |",
    "table_sep_variants": "| a |\n| :--- |\n| x |",
    "table_no_trailing_pipe": "| a | b\n| c | d",
    "table_inline_marks": "| `代码` | **粗** | *斜* |\n|---|---|---|\n| x | y | z |",
    # 表格行要求两竖线之间**至少一个字符**：`||` 不算表格行。
    # 放宽成 (.*) 会让它变成一张只有空单元格的表。
    "table_empty_cells": "| a |\n|---|\n||\n| b |",
    # 分隔行要求**三横线**起。放宽成两横线时 `|--|--|` 会从数据行变成分隔行，
    # 整张表少一行——这种偏差在真实回复里很容易碰上。
    "table_two_dash_sep": "| a | b |\n|--|--|\n| 1 | 2 |",
    # 单独一根竖线：两边都不算表格行。
    "table_single_pipe": "|\n| a |\n|---|\n| 1 |",
    "bullets": "- 第一\n* 第二\n+ 第三\n  - 缩进也算",
    # 顿号/点号/右括号三种有序列表分隔符，且分隔符后**必须**有空白。
    "ordered": "1. 一\n2、二\n3) 三",
    "ordered_cjk_space": "1. 一\n2、 二\n3) 三",
    "mixed": "## 标题\n\n正文一句。\n\n| 列1 | 列2 |\n|---|---|\n| a | b |\n\n- 要点\n\n收尾。",
    "empty_inline_code": "这里有 `` 空代码。",
    # <br> 必须先于行内标记替换。绝大多数输入两种顺序结果相同（`[^*]+` 本来就
    # 能跨换行匹配），唯一能区分的是「去掉行内标记后**拼出**一个 <br>」：
    # 先替换 <br> 时它还不存在，产物是字面量 <br>；顺序反了就会变成真换行。
    "br_synthesized_by_inline": "<``br>",
    # 反向：真正的 <br> 夹在行内标记中间，两种顺序同解，用来说明差异面很窄。
    "br_inside_bold": "**a<br>b**",
    "crlf": "# 标题\r\n\r\n| a |\r\n|---|\r\n| b |",
    "two_tables": "| a |\n|---|\n| 1 |\n\n中间文字\n\n| b |\n|---|\n| 2 |",
    "sep_only_table": "|---|---|",
    "blank": "",
    "spaces_only": "   \n\n  ",
}


def main() -> None:
    out = {}
    for key, md in SAMPLES.items():
        out[key] = {
            "md": md,
            "blocks": [
                {
                    "kind": b.kind,
                    **({"rows": b.text} if b.kind == "table" else {"text": b.text}),
                }
                for b in parse_blocks(md)
            ],
        }
    dst = pathlib.Path("../frontend/src/lib/__fixtures__/parse-blocks-parity.json")
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"写出 {len(out)} 组 -> {dst}")
    for key, val in out.items():
        print(f"  {key:<24} {[b['kind'] for b in val['blocks']]}")


if __name__ == "__main__":
    main()
