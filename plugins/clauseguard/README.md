# ClauseGuard

**补丁审过以后又改了一行，旧批准就不能再用。** ClauseGuard 会指出变化在哪里。配置交接保护后，openJiuwen 会在调用人工待办工具前重新核对当前版本，避免把过期的补丁交给开发者。

ClauseGuard checks code, requirements, patches and test evidence against a stored approval. Its openJiuwen Rail stops protected handoffs before execution if the approval no longer applies.

## 在本地体验一次受保护的交接

使用 Python 3.11–3.13，解压插件 ZIP 并进入含 `manifest.json` 的 `clauseguard` 目录。运行示例无需模型服务或密钥。

```sh
python -m pip install ".[openjiuwen]"
python examples/guarded_handoff.py
```

示例用 `DeepAgent.load_plugin` 加载插件，把一次代码审查交给示例中的人工待办队列。它连续使用同一编号 `R1`，每次都从宿主重新读取证据。每行输出里的 `executions` 表示本次交接工具实际执行了几次。

| 同一编号下的证据 | 交接工具执行次数 | 处理结果 |
| --- | ---: | --- |
| 批准时的版本 | 1 | 收到 `queued=true`，等待人工确认。 |
| 审查后又改了补丁 | 0 | `changed_sections` 指向 `changes`，需要重新审查。 |
| 缺失最终回归记录 | 0 | `fields` 指出缺少的字段，补齐后再核对。 |

示例在内存中保存教学数据和待办，不写回仓库。可直接查看[完整交接示例](examples/guarded_handoff.py)。

## 给自己的交接工具加上保护

```text
用户要求交接 → Skill 说明核对步骤与结果含义
             → Tool 可先检查批准，指出变化或缺失的证据
             → Rail 在交接工具执行前，按会话和审查编号重新取证
                 ├─ 批准有效：调用宿主的交接工具，等待人工确认
                 └─ 其余情况：停止本次交接，返回原因
```

Skill 是智能体按需读取的操作说明，Tool 提供只读核对，Rail 是 openJiuwen 在工具调用前执行的检查。**保护只作用于宿主明确登记的工具。** 例如，你已有一个只接收 `review_id` 的 `request_handoff` 工具，可以按以下方式接入。

```python
# agent 是已启用技能发现（SkillUseRail）的 DeepAgent。
# store 由宿主提供，负责按会话鉴权并读取指定记录。
async def lookup(session, review_id):
    record = await store.read_for_session(session.get_session_id(), review_id)
    if record is None:
        return None
    return record.current_report, record.stored_approval

plugin = await agent.load_plugin(plugin_dir)
rail = agent.find_rail_by_name("EvidenceApprovalRail")
rail.protect("request_handoff", lookup)
```

先登记保护，再向智能体开放交接工具。通过 openJiuwen 的工具调度器调用，参数只传 `{"review_id": "R1"}`。读取失败、当前会话无权读取、参数夹带批准内容或证据不匹配时，Rail 会阻止创建待办并返回 `blocked=true`。如果 SDK 无法登记结束请求，Rail 会主动中止这次工具调用。

宿主应让编号指向确定的交接对象。交接工具只创建待确认项，真正写回前由宿主再次核对文件版本并取得人工确认。卸载时先撤下交接工具，再执行 `await agent.unload_extension(plugin)`。直接调用工具的 `invoke` 会绕过 SDK 调度钩子。

## 单独使用 Python 核心或只读工具

只需要在自己的程序中核对批准时，执行 `python -m pip install .` 和 `python examples/standalone.py`。Python 核心没有运行时依赖。安装可选依赖后，`python examples/openjiuwen_agent.py` 可演示 `Runner` 调用只读工具。

openJiuwen 依赖范围为 `>=0.1.19.post2,<0.2`。JiuwenSwarm 本地直装时，将完整 `clauseguard` 目录放入 `~/.jiuwenswarm/agent/workspace/plugins/plugin_packages/local/`。宿主仍需按上节登记需要保护的工具。

## 审查通过时保存依据，采纳前核对版本

接入插件的程序（宿主）负责收集当前证据、认证独立审查人并保存批准。仅在独立审查刚完成且证据仍匹配时调用 `bind_approval`；之后保存返回的绑定对象，使用前调用 `check_approval`。

```python
from clauseguard_evidence import bind_approval, check_approval

# report 是宿主采集的完整证据；review 是独立审查人刚作出的决定。
approval = bind_approval(report, review)
approval_store.save(approval)  # 替换为项目自己的受信存储

# 后续使用批准时，重新收集当前证据，读取原绑定。
result = check_approval(current_report, approval_store.load())
if result["valid"]:
    show_for_human_adoption(current_report)
else:
    # 暂停采纳，按原因补证、重新审查或修正输入。
    print(result["status"], *result["reasons"])
```

上面的存储和界面函数由调用项目提供。可直接运行的完整输入和调用代码位于 [独立示例](examples/standalone.py)。`bind_approval` 返回 `evidence-bound-review/1` 对象，包含审查决定、分区摘要和整体证据标识；该对象可直接保存为 JSON。

批准身份和存储完整性由宿主保证。摘要用于版本一致性检查，认证批准人需要宿主权限控制或签名。**不要让待审代码、模型或工具调用参数替代宿主持有的批准与证据；不要用当前快照给历史批准重新绑定。**

## 输入证据与判定含义

输入沿用 ClauseGuard 的审查事实结构，其他项目按以下字段提供对象即可，无需安装 ClauseGuard：

| 字段 | 宿主提供的内容 |
| --- | --- |
| `repository.baseline_sha256` | 非空源码清单，键为相对文件名，值为原始字节的 SHA-256；其他源码来源字段也参与绑定。 |
| `standard` | 依据名称 `name`、版本 `version`，以及实际 `requirements` 或 `review_requirements`；条款原文和文档摘要随对象参与绑定。 |
| `input_profile` | `source-review`、`html-form-labels` 或 `web-accessibility`。一般 Agent 项目采用 `source-review`。 |
| `clause_assessments` | 按条款记录的源码引用、判断和人工待补资料，可为空数组。 |
| `changes` | 实际完整修改清单；每项包含 `file`、`before_sha256`、`after_sha256` 和实际补丁等证据。新增文件的 before 为 null，删除文件的 after 为 null。无修改使用空数组。 |
| `findings` | 每项发现及 `remediation.disposition`；处置包含 `status`（addressed／retained／needs_decision）、理由 `reason`、关联文件摘要 `files` 和宿主计算的 `current`。无发现使用空数组。 |
| `commands` | 实际命令记录列表；未执行使用空数组，并与 `verification.agent_self_tests` 一致。 |
| `verification` | 宿主验证事实：`method`、`status`、`integrity_status`、`execution_requested`、`stale`、`original_tests_unchanged`、`agent_self_tests`、`final_regression`。 |
| `independent` | 宿主独立验证的 `before`、`after` 对象，保留原始详细结果；静态未执行时显式记录 `status: not_run`。 |

宿主必须通过完整性检查，保留原有测试，确保验收结果和回归记录都对应当前版本。

- **静态审查**：`verification.status` 与 `independent.after.status` 均为 `not_run`。如果单独配置了项目测试，`final_regression.status` 应为 `passed`；否则应为 `not_run`，且没有执行命令。
- **自动检查**：要求 `execution_requested=true`，独立验收与最终回归都通过。
- **补丁与发现**：标为 `addressed` 的问题必须关联实际改动，关联的文件版本要与补丁一致。未解决或待人工判断的问题可以保留。只有自动检查没有发现问题时，才允许单独新增 `test*.py` 作为测试证据。

回归通过时，`final_regression.command` 或 `project_command` 必须包含 `id`、`arguments`、`returncode`、`stdout`、`stderr`、`timed_out`、`truncated`、`cancelled`；命令参数必须是字符串列表，退出码应为 0，后三项为 false。对于通过的回归，宿主须在 `verification.final_regression.executor` 中明确写入 `"host"`。缺失时检查会指出该字段，请让宿主重新执行测试并保存真实记录。未要求运行测试的静态审查可保留 `not_run`。宿主负责确认确实执行了有意义的测试，并由当前源码和真实执行结果生成这些字段。

`review` 至少包含 `decision: approve`、非空 `summary` 和空 `issues`。如果审查记录携带工作台生成的 `snapshot_id`，插件会在保存批准和再次使用时核对该标识。

| `status` | `valid` | 含义与下一步 |
| --- | --- | --- |
| `valid` | true | 批准对应当前证据；宿主继续执行自己的权限与人工采纳流程。 |
| `changed` | false | `changed_sections` 指出变化分区，需要新的独立审查。 |
| `missing_evidence` | false | 缺少必要字段、批准或可用验证证据，先补齐原因中列出的资料。 |
| `not_approved` | false | 记录不是批准或存在审查问题，按审查意见处理。 |
| `invalid_input` | false | 输入类型、版本、摘要或相互约束错误，修正调用方。 |

**只在 `valid` 为 `true` 时继续。** `success` 表示插件能否完成检查。例如，补丁变化会返回 `success=true`、`valid=false` 和 `changed_sections=["changes"]`。如果项目测试缺少退出码，`fields` 会指向 `verification.final_regression.project_command.returncode`。

插件仅核对传入的 JSON。宿主应从实际文件重新采集摘要，并在写回前再次核对版本，避免覆盖后续改动。

## 直接注册只读工具

```python
from openjiuwen.core.runner import Runner
from clauseguard_evidence.tools.review_tool import EvidenceReviewTool

tool = EvidenceReviewTool()
Runner.resource_mgr.add_tool(tool)
agent.ability_manager.add(tool.card)
```

工具输入为 `{"report": current_report, "approval": stored_binding}`，调用结果与 Python API 相同。绑定只能由宿主生成，工具只暴露检查能力。完整调用链见 [Agent 示例](examples/openjiuwen_agent.py)。

## 文件与许可

```text
clauseguard/
├── manifest.json
├── pyproject.toml
├── README.md
├── LICENSE
├── skills/review-approval/SKILL.md
├── clauseguard_evidence/
│   ├── core.py
│   ├── tools/review_tool.py
│   └── rails/approval_rail.py
└── examples/
    ├── guarded_handoff.py
    ├── standalone.py
    └── openjiuwen_agent.py
```

本插件从 ClauseGuard 的证据绑定与批准条件提取，采用 Apache-2.0，许可原文见 [LICENSE](LICENSE)。openJiuwen SDK 为可选依赖，采用其自身的 Apache-2.0 许可；[官方插件规范](https://github.com/openJiuwen-ai/agent-plugin/blob/main/docs/plugin-spec.md)与[SDK](https://github.com/openJiuwen-ai/agent-core)提供接入依据。
