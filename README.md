# 联合抽样约束语言的编译与可兑现任务单

`fixtures/program.txt` 是一份源码样例，`fixtures/inputs.json` 是对应的合成业务输入。`manifest.json` 记录交接时的原始字节指纹。

## 对接约定

group 生成局部候选域；require 与 limit 为强制约束，prefer 是按数字从小到大的优先目标。duplicates 需要同一候选的多份独立实物在不同实验室，不代表两个独立供应方。scoops 是可取的份额，站点窗口以班次槽号描述。dispatch 是已接受、已实际收到或暂未知的现场承诺，updates 为相应的动作反馈。

## 检查输入

使用 Python 3.11 或更新版本，仅需标准库。运行 `python3 -m unittest -v` 核验实际目录及资料。运行 `python3 fixture_tool.py inspect` 查看源文件行数和输入项，`python3 fixture_tool.py show` 可原样显示源码。--fixtures 参数接受另一份同结构的交接目录。数字、字符、缩进及换行均保留为交接时记录的内容。

片段形参在引用处绑定，站点 :: 组名用于显式区分本地候选组。depot_catalogs 记录各站提交的组。

## 编译与生成任务单

```bash
python3 run_tests.py                           # 全部测试（样本检查 + 编译器）
python3 -m unittest -v                         # 只跑样本检查
python3 -m unittest discover -s tests -v       # 只跑编译器测试
python3 -m sampling compile fixtures           # 人读报告
python3 -m sampling compile fixtures --json -  # 机器读 JSON
python3 -m sampling compile fixtures --out out/            # 发布到新目录
python3 -m sampling compile fixtures --explain D2::rain    # 解释某组
```

`--out` 写出的内容：

| 文件 | 作用 |
| --- | --- |
| `report.txt` / `report.json` | 状态、错误、失败原因、独立成单的组、替代安排、发布交待、复核记录 |
| `feedback.json` | 本轮的现场反馈（如果传入） |
| `accepted_tasks.json` | 本轮真正交给采样员的新任务（`--next-round`） |
| `next_inputs.json` | 并入反馈后的下一轮输入（`--next-round`） |

## 语言

每行一条语句，`#` 或 `//` 起注释。组内 `::` 之前是站名，引用该站 `depot_catalogs` 里的局部候选。

```text
group rain = lot where risk == "high"
require rain cover 2 distinct supplier
require rain disjoint by route_day
require rain duplicates 2 distinct laboratory
require rain separate other_group          # 两组不得共用实物
require rain reuse other_group             # 明确允许共用同一份
limit field-team total 5 scoop             # 全局负担上限
limit field-team rain total 3 scoop        # 组级负担上限
prefer 1 rain cover coastal                # 可选目标，数字越小越优先
prefer 2 keep previous assignment
fragment duplicate_check(G) { require G duplicates 2 distinct laboratory }
use duplicate_check(D1::rain)
```

### 语义要点

- **片段形参只在本片段这次调用中绑定**：`use duplicate_check(D1::rain)` 里的 `G` 始终是 `D1::rain`，不会因为全局恰好也有 `rain` 而漂移。片段内的裸名若不是形参，按未定义组报错并指出片段定义行。
- **名称作用域、重复成员、单位分开处理**：重复的组成员按一次计并给出提示；`limit ... lab` 用在组级约束里会作为单位混用报错，全局按实验室数计量则合法。
- **同一规则内部的冲突**与**仅这批候选下的资源不足**分开报告：
  - `rule-inconsistent` 等属于计划本身矛盾（换候选也不会消失）；
  - `shortages` 由最小不可满足核心给出，列出同时牵制的原计划要求、对应行/片段/引用，以及每种实际短缺。
- **互不牵涉的组仍可成单**：失败核心之外的组会单独求解并列出任务数。
- **可选目标不压过更高优先级**：`prefer` 按数字做词典序优化，`prefer 1` 的达成值不会为了 `prefer 2` 而降低。
- **份样与现场状态**：`received`/`accepted` 的承诺占用份样与负担；`accepted`（正在送达）不能被当作自由资源；`uncertain` 的候选不进入新任务单。`seal_refused` 只释放被拒收的那一份，补样也不会再送回同一实验室。
- **下一轮**：`--feedback` 传入实际接下的任务与反馈，`--next-round` 生成 `next_inputs.json` 与 `accepted_tasks.json`。已完成的取样凭据不会被回退，第二轮输入不会把同一动作重复计入。
