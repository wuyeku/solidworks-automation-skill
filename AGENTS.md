# SolidWorks MCP 长期项目规则

本文件保存仓库级长期规则。用户在当前任务中的明确指令优先于本文件。

## AI 工作协议

`docs/AI_WORKFLOW.md` 是本项目跨聊天、跨 AI、跨电脑的统一工作协议。

任何 AI 在新任务开始前必须完整阅读该文件。`AGENTS.md` 只负责执行约束和入口引用，具体接手、开发、测试分级、审查、收尾、交接和跨电脑流程以 `docs/AI_WORKFLOW.md` 为准。

正式阶段进度以 `PROJECT_STATUS.md` 为准，变更历史以 `CHANGELOG.md` 为准，能力等级和限制以 `docs/CAPABILITY_MATRIX.md` 与 `capabilities.yaml` 为准。

工程图各能力的验证范围见[工程图能力与验证边界](docs/CAPABILITY_MATRIX.md#工程图能力与验证边界)。记录定向样件验证时应注明样件、SolidWorks 版本、执行入口和证据路径。自动检查、人工图面反馈及正式审图分别记录。

工程图阶段提交须分别记录正式 MCP、独立 MCP、内部执行核心和本机专项脚本的证据范围。客户图号、参考图、模型、实际参数和原始证据留存本机。专项复现资料先在本机归档并核验，仓库只保存脱敏流程和接入状态。参考图驱动、视图辅助基准及参数分段遵循现有工程图子 Skill。

自动出图默认应用七层标准。用户明确要求保留模板分层时设 `DrawingSpec.layerStandard=template`。已有图纸、模板和标准化 CAD 导出使用 `solidworks_drawing_layers`，配置位于 `config/drawing_layer_standard.json` 和 `config/drawing_layer_standard.map`。标准 DWG 走经过验证的可选转换路径，工具及验收边界见工程图子 Skill。

七层清理先迁移实体和已知文档引用，再用原生 `DeleteLayer` 删除经回读无引用的层。检查范围包括图纸格式内的实体。原生边线、折弯线及尺寸关联必须保留，迁移或删除失败时须记录对应实体和回读结果。

LAYER-004 正式验收须同时核对实际执行 PID、`layer_standard.cleanup` 和工程图保存重开后的命名图层。回包中的七层标准名单只说明配置目标，不能用作清理成功的证据。

标准 CAD 导出当前限单页。标准 DXF 直接使用统一映射。标准 DWG 需要可选转换环境，目标 CAD 的实际字体显示须人工确认。

LAYER-003 的正式 MCP 调用、默认七层、模板分层保留和标准 DXF 已在定向样件验证。验收时分别记录驻留执行函数指纹与磁盘文件 SHA-256，优先同已有工具回包中的运行时指纹按同口径比较。详情见[正式验收记录](docs/VALIDATION/2026-12-16-drawing-layer-export.md#layer-003-正式验收)。

## 项目定位

本项目是基于作者的 `solidworks-automation-skill` 建立的个人长期维护分支，目标是把 SolidWorks 零件、装配、工程图、BOM、检查、钣金、焊件和文件交付能力稳定接入 MCP。

当前正式 MCP 配置已切换到 D 盘源码和 D 盘独立虚拟环境。D 盘仓库是唯一开发源码，C 盘 Skill 保留为回滚方案。

## 目录边界

- 本仓库根目录保存源码、测试、文档和项目级 Skill。
- `mcp-server/` 是 MCP 入口、工具注册、策略和文档目标绑定。
- `scripts/` 是 SolidWorks COM 与开放格式执行核心。
- `subskills/` 保存已有领域工作流。
- `docs/MIGRATION_TO_D.md` 保存正式切换和回滚步骤。
- `tests/` 同时包含 pytest 单元测试和需要真机执行的验收脚本。
- 本机验证模型、BMP、PDF、SLDPRT、SLDASM、SLDDRW 和大型报告保存在 `D:\Projects\SolidWorks-MCP-Data`，不提交到公开 Git。
- Codex Router、API Key、代理和 MCP 客户端配置均位于本仓库之外，不得随项目迁移。

## 当前运行关系

- 当前正式 MCP 配置指向 `D:\Projects\SolidWorks-MCP\.venv\Scripts\python.exe` 和 `D:\Projects\SolidWorks-MCP\mcp-server\server.py`。
- 当前开发源码位于 `D:\Projects\SolidWorks-MCP`。
- 不得在无明确授权时修改 MCP 客户端配置，不得重启或终止当前正式 MCP。
- 正式部署验收应记录同一 MCP 调用返回的执行模块路径和驻留代码指纹，并与 D 盘源码核对。连接级重载授权仅覆盖本项目连接，Router、全局配置和其他服务另行授权。
- D 盘仓库当前分支为 `feature/stage5-93-tools`。

## 工具与能力口径

- 当前源码静态注册 94 个业务工具。正式连接的实际加载状态以该连接的验收证据为准。
- 默认发现模式另外注册 3 个入口，即 `sw_search_tools`、`sw_describe_tool`、`sw_call_tool`。
- “已注册”“Schema 可读”“离线测试通过”“SolidWorks 真机通过”和“交付验收通过”是不同证据等级，报告时必须分开。
- 不得仅凭工具返回 `success: true` 宣称几何正确。
- 新增或修改工具后必须检查工具注册、输入 Schema、副作用策略、目标文档绑定和错误路径。

## 开发前检查

每次开始工作依次执行：

1. 完整阅读 `docs/AI_WORKFLOW.md`。
2. 读取 `PROJECT_STATUS.md`、`CHANGELOG.md`、`docs/ARCHITECTURE.md` 和任务相关 Skill。
3. 检查当前分支、HEAD、暂存区、工作区和远端。
4. 确认没有覆盖用户未提交修改。
5. 确认测试文件和测试模型位于独立目录。
6. 确认不会修改 Router、API Key、代理或正式 MCP 配置。

## 开发规则

- 优先修复作者已有源码，重复开发前先搜索现有函数和子技能。
- 不修改与当前问题无关的文件。
- 更新已有函数时保持已有工具的向后兼容。
- 所有 SolidWorks COM 写操作必须串行执行。
- 经用户允许直连 COM 的非标静态建模，按 [SolidWorks Automation Skill 的静态方案装配工作流](references/assembly.md#静态方案装配工作流) 在独立目录执行，并在验收记录注明入口。
- 活动文档操作必须能定位真实 SolidWorks 实例和文档。只读工具允许显式 `document_target`，未提供时保持原有活动文档行为。服务端审批模式下的写操作必须绑定已保存文档路径和进程 ID。
- 用户模型默认只读。需要修改时使用明确命名的副本。
- 禁止使用伪造返回、硬编码测量值或删除校验绕过失败。

## Git 安全规则

- 当前不允许 commit、push、rebase、reset、clean 或修改远端，除非用户在当前任务中明确授权。
- `upstream` 是作者仓库，push URL 必须保持 `DISABLED`。
- `origin` 是个人 Fork，不得未经授权修改其地址或推送内容。
- 不重新初始化已有仓库。
- 不覆盖或丢弃未提交修改。
- 不把作者的更新直接覆盖个人分支。
- 上游同步前要求工作区可追踪且已有完整备份。
- 上游同步使用独立 `sync/upstream-YYYYMMDD` 分支，先审查差异，再合并且不自动提交。
- 冲突必须逐文件分析，禁止整仓选择 ours 或 theirs。
- 默认不向作者仓库推送。向个人 `origin` 推送必须由用户另行授权。

## 上游同步流程

1. 确认 `upstream` 地址正确且 push URL 为 `DISABLED`。
2. 从个人稳定分支建立同步分支。
3. 获取作者更新，列出新增提交和变更文件。
4. 检查对本地 MCP、工程图、BOM、孔特征和文档目标绑定的影响。
5. 在同步分支合并，不直接改写公开历史。
6. 运行完整离线测试和必要的 SolidWorks 2025 定向真机测试。
7. 用户确认后再创建提交或合并到稳定分支。

## 测试规则

离线测试默认命令：

```powershell
$env:SW_AUTO_INSTALL_DEPENDENCIES='off'
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

真机测试要求：

- 使用本机 SolidWorks 2025。
- 先确认只有一个目标 SolidWorks 实例。
- 使用独立测试文件和输出目录。
- MCP 链路验收通过真实 MCP 发现、Schema 描述和调用执行。用户授权的独立 Python/COM 建模按实际证据记录 CAD 真机结果，MCP 链路列为未验证。
- 回读特征树、几何、属性、保存文件和导出文件。
- 检查 PDF、STEP、DXF、DWG 等文件能够实际打开或解析。
- 将离线通过、真机通过和人工目视复核分别记录。
- 工程图只有在人工完成视图表达、尺寸充分性、尺寸链、标注位置、文字可读性和制造可用性审核后才能宣布 `PASS`。自动化审查通过、PDF 可导出或 SLDDRW 可重开均不能单独构成工程图交付通过。

## 敏感信息

以下内容不得进入 Git 或公开文档：

- API Key、Token、密码和私钥。
- `.codex/config.toml`、代理配置和 Router 密钥。
- MCP 审批账本和会话日志。
- 企业图纸、客户资料和未经授权的生产模型。
- 本机临时输出、大型 BMP、PDF、SLDPRT、SLDASM 和 SLDDRW。

## 任务结束

每次任务结束前：

1. 检查 `git status` 和关键文件哈希。
2. 运行与修改范围匹配的测试。
3. 更新 `PROJECT_STATUS.md`。
4. 在 `CHANGELOG.md` 记录修改日期、范围、测试、提交和推送状态。
5. 把验收证据保存到本地验证目录，并在 `docs/VALIDATION/` 保存可公开的摘要。
6. 明确列出未验证内容、失败项和回滚方法。
7. 按 `docs/AI_WORKFLOW.md` 生成下一聊天可直接使用的交接指令。
