# 联合抽样约束语言的编译与可兑现任务单

fixtures/program.txt 是一份源码样例，fixtures/inputs.json 是对应的合成业务输入。manifest.json 记录交接时的原始字节指纹。

## 对接约定

group 生成局部候选域；require 与 limit 为强制约束，prefer 是按数字从小到大的优先目标。duplicates 需要同一候选的多份独立实物在不同实验室，不代表两个独立供应方。scoops 是可取的份额，站点窗口以班次槽号描述。dispatch 是已接受、已实际收到或暂未知的现场承诺，updates 为相应的动作反馈。

## 检查输入

使用 Python 3.11 或更新版本，仅需标准库。运行 `python3 -m unittest -v` 核验实际目录及资料。运行 `python3 fixture_tool.py inspect` 查看源文件行数和输入项，`python3 fixture_tool.py show` 可原样显示源码。--fixtures 参数接受另一份同结构的交接目录。数字、字符、缩进及换行均保留为交接时记录的内容。

片段形参在引用处绑定，站点 :: 组名用于显式区分本地候选组。depot_catalogs 记录各站提交的组。
