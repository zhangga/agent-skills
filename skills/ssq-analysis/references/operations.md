# 执行与数据约定

从本技能的 `SKILL.md` 所在目录解析 `scripts/ssq.py`；安装入口可以是指向仓库源码的目录链接。默认数据目录为 `<用户主目录>/Documents/Codex/ssq-analysis-data`，也可通过 `SSQ_DATA_DIR` 或 `--data-dir` 指定。不要依赖某个日期聊天目录中的临时脚本。

```powershell
python <skill-dir>/scripts/ssq.py init
python <skill-dir>/scripts/ssq.py refresh
python <skill-dir>/scripts/ssq.py review
python <skill-dir>/scripts/ssq.py plan --from-date 2026-11-03
```

`plan` 只列常规日程，不确认休市。所有写入请求先保存成UTF-8 JSON文件，再以路径传给CLI，避免Shell转义改变原话。

## 数据来源

- 中国福彩网：https://www.cwl.gov.cn/ygkj/wqkjgg/ssq/
- 上海福彩历史：https://www.swlc.net.cn/lottery/ssq.html?view=previous&limit=100
- 四川福彩最近10期：https://www.scflcp.com.cn/ssq
- 规则参考：https://www.scflcp.com.cn/yxgz/823145252.jhtml

脚本从上海福彩公开HTML表格按期号翻页。解析失败、返回空表或分页不前进时会失败，不把错误页当零期开奖。如果源版式变了，先查看真实页面，再局部修复解析器；可从已核实的官方来源整理CSV并导入，但不能伪造成功刷新时间。

```powershell
python <skill-dir>/scripts/ssq.py import-csv <verified.csv> --source-url https://www.swlc.net.cn/lottery/ssq.html?view=previous
```

CSV列：`issue,date,red1,red2,red3,red4,red5,red6,blue`。导入不等于实时刷新。日期不能在未来，同期冲突会拒绝写入；发现官方更正时保留原记录，先核实并记录更正依据，再实现有审计记录的更正流程，不能删库重算。

## 生成预测

以下期号和日期仅是格式示例，运行时换成核实后的目标期：

```json
{
  "issue": "2026126",
  "target_date": "2026-11-03",
  "issue_status": "derived_from_latest_official",
  "calendar_checked": true,
  "calendar_source": "https://www.swlc.net.cn/lottery/ssq.html?view=previous&limit=100",
  "calendar_note": "写明实际核对过的常规安排、最新期号和休市公告结论",
  "origin": "new_forecast"
}
```

```powershell
python <skill-dir>/scripts/ssq.py forecast --request <forecast-request.json>
```

展示 `forecast.predictions[forecast.strategy_id]` 的6红1蓝。其他预测只作比较，不当作追加购买建议。`existing=true` 表示同一期已保存，沿用原预测。记录包含数据截止期、时间、方法、数据hash与各方法预测。休市导致历史与目标开奖间隔超过7天时，请求另需 `verified_gap_reason`，写明官方依据。

## 购买与中奖反馈

用户明确说买了已给出的号码、1注2元、没中时：

```json
{
  "issue": "2026126",
  "purchase_status": "bought",
  "use_forecast_numbers": true,
  "copies": 1,
  "spent_yuan": "2.00",
  "prize_yuan": "0.00",
  "message": "用户此次反馈的原文"
}
```

实际买了别的号码则用 `tickets`：

```json
{
  "issue": "2026126",
  "purchase_status": "bought",
  "tickets": [{"red": [4,5,14,22,24,30], "blue": 4, "copies": 1}],
  "spent_yuan": "2.00",
  "prize_yuan": null,
  "message": "实际购买反馈原文"
}
```

```powershell
python <skill-dir>/scripts/ssq.py feedback --request <feedback.json>
python <skill-dir>/scripts/ssq.py review
```

只知道奖金时可以只提交 `issue,prize_yuan,message`，脚本保留此前购买信息。不知道份数时留 `null`，不默认1份；不能由“中了”推断奖金数。`purchase_status` 可取 `unknown,bought,not_bought`。

后续反馈追加快照，不用UPDATE或DELETE抹去原话。`review.financials` 只统计购买已确认且花费和奖金都已报告的期数，单独列缺失信息的已买期。

## 购买与中奖周报

```powershell
python <skill-dir>/scripts/ssq.py weekly-report --save
python <skill-dir>/scripts/ssq.py weekly-report --week-start 2026-11-02 --save
```

不指定日期时统计上一个完整的北京时间自然周（周一至周日）；`--week-start` 必须是过去或本周的周一。省略 `--save` 只返回 JSON。当前周尚未结束时，报告标明阶段统计。定时周报默认每周一09:00；运行前先尝试 `refresh`，失败时保留账本并继续出报告，向用户说明本次取数失败，标明缓存截止期和待核对项。

**归账口径：**

- 按该期官方开奖日期归周；结果未公布时使用已保存预测的目标日期。没有这两种日期的反馈列在 `unassigned_feedback`，不猜期号对应日期。跨周补报奖金、纠错仍属于原开奖周，重跑该周生成修订版。
- `financials.known_spent_yuan` 和 `known_prize_yuan` 分别汇总已确认购买、且已报告对应金额的记录；两项覆盖的期数可能不同，不能直接相减作净额。
- `complete_issues`、`complete_spent_yuan`、`complete_prize_yuan` 和 `net_yuan` 仅统计花费与奖金都已报告的已买期；没有符合条件的记录时金额为 `null`，不是0。缺失花费、奖金、实际号码分别列出。
- `reported_winning_issues` 指用户报告奖金大于0的已买期数，不是中奖注数；实际号码命中和主预测命中单独展示。尚未确认购买的预测不计入购买与收支。
- 累计统计截至报告周日的开奖期，使用生成时最新反馈；不包含报告周之后的期数，也不代表截至历史周日已经知道的结果。

`--save` 在持久数据目录的 `reports/weekly/` 中保存同名 Markdown 和 JSON，文件名包含周起始日与内容摘要。用户原话留在反馈账本，不复制进周报。

**存档与去重：**

- `content_sha256` 按统计周期、实际号码、购买状态、份数、金额、命中、缺失项和累计结果计算。生成时间、刷新时间/来源、全库最新开奖期、反馈更新时间、开奖来源校验信息不参与比较。重复报告相同金额、仅刷新数据或新增报告周以后的开奖，都沿用原快照、路径与生成时间。
- 购买/奖金/实际票纠错、本周开奖结果补齐或累计收支变化时生成修订版，保留旧报告；新自然周有独立报告，即使仍无购买记录。
- 返回 `artifacts.markdown`、`artifacts.json`、`existing`、`content_sha256` 和 `data_status`。`report` 是已保存的历史快照，`data_status.checked_at/last_refresh/refresh_stale/latest_draw` 是本次执行的取数状态；说明当前数据截止期或刷新失败时使用后者及实际刷新结果。
- 兼容旧版包含刷新信息的文件名：同周已有相同实际内容时直接复用最早快照，不重命名或覆盖旧文件。`existing` 表示匹配到已有文件，不代表已发送给用户。

生成后展示本周购买期数、已报告支出/奖金、完整期净额、关键待补充项和 Markdown 链接。没有购买反馈时明确“暂无已确认购买记录”，避免将空账本说成没有购买或亏损为0。读取其他周报版本时以内容及生成时间识别最新版本，不用文件名的摘要排序。

自动运行每个新统计周首次报告；重复触发时，若同一周同一内容已在目标聊天展示且没有新的故障或待处理问题，安静结束。用户主动查询仍返回原报告链接。周报与预测提醒默认发到同一个双色球聊天，复用共享账本。

## 方法版本

```json
{
  "action": "register",
  "id": "hot75-v1",
  "kind": "hot",
  "window": 75,
  "rationale": "说明为什么提出这个候选，而非事后挑最好结果",
  "evaluation_plan": "预先写明未来观察期、比较对象、指标和停止规则"
}
```

`kind` 支持 `hot,cold,overdue`；`window` 10—365；并列优先小号。注册只影响后续生成的纸面预测，不重写已发记录。新机制超出这些种类时可修改脚本实现，但要创建新版本并验证无未来数据泄漏。

晋升请求：

```json
{
  "action": "promote",
  "strategy_id": "hot75-v1",
  "effective_issue": "2027001",
  "reason": "明确的变更理由",
  "evidence": "同批前瞻结果、分段稳定性、多重比较与限制"
}
```

```powershell
python <skill-dir>/scripts/ssq.py strategy --request <strategy.json>
```

无60期共同前瞻记录时拒绝常规晋升。`explicit_user_override:true` 仅用于用户确实明确要求立即更改，不能为绕过证据不足而自行填写。生效期必须晚于所有已开奖和已发预测。

## 故障与持久化

SQLite事务防止部分写入；历史表禁止覆盖/删除。来源冲突、无足够历史、已到开奖时间、日历未核实、刷新超24小时，都返回错误并保留原数据。不要关闭检查来凑号码。

备份用SQLite backup接口或在连接关闭后复制数据库。技能更新不覆盖或分发用户数据库。测试统一使用 `--data-dir <isolated-work-dir>`，不让模拟结果进入真实账本。
