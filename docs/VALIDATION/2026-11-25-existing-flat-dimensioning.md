# 已展开钣金单页关联标注验收

日期 2026-11-25。保存展开状态的实物工作资料通过专项 L3/L4 检查。交付状态为 `REVIEW_REQUIRED`，等待人工制图及版次审核。

- 使用本地开发源码独立启动 stdio MCP，经 `sw_search_tools`、`sw_describe_tool` 和 `sw_call_tool` 调用原 `solidworks_generate_drawing`。正式客户端配置与运行进程保持原样。
- SolidWorks 2025 保存重开证实只读副本引用同一活动展开配置。确认仅一页 A1 GB 原生标题栏和一个 1:4 正投影视图。61 个原生尺寸回读均有关联，69 处开口均有规格与两方向定位路径。展开范围、分组依据和对照企业资料只保存在独立本机目录。
- 用通用 PDF 避让函数经 COM 移动一处局部短尺寸后重新保存、重开并导出。最终 PDF 61 个尺寸文字框全部匹配，无检测到的文字框碰撞、越框或标题栏侵入。另看全幅及密集区域渲染。该检查仅覆盖本次样件及文字框，线条交会、实际打印和工艺基准由人工审图确认。
- AutoCAD 2025 读取当轮 DWG 快照的独立副本，留存出库原生尺寸逐项对照和开口差异。来源及依赖副本哈希核对一致。定向离线测试 18 项通过，未运行无关测试、未暂存、提交或推送。
- 入口 `scripts/sw_drawing_package.py`。已展开分支由 `scripts/sw_drawing_flat_existing.py` 执行，尺寸选择及坐标排版在 `scripts/sw_drawing_flat_layout.py`。成形与展开、普通零件和装配体仍可沿用历史路径。回滚应按本轮差异撤销新分支、规划/执行器以及新增测试和文档，保留先前工作区改动。

## 接手

从 `D:\Projects\SolidWorks-MCP` 接手，先读取 `AGENTS.md`、`docs/AI_WORKFLOW.md`、`PROJECT_STATUS.md`、`CHANGELOG.md` 和工程图 Skill。核对分支 `feature/stage5-93-tools`、HEAD `4a9d693ee7e4534020669afd373bdb29d5a3099d`、上游基线 `500c26a64f36498f305079582e447c87417a7dca` 及工作区。现有单页展开模式已做定向 L1/L3/L4 验证。先根据人工审图结论处理尺寸、版次和打印布局，再按授权做跨样件定向验证。交付路径及比对证据留在本机验证目录，禁止覆盖原资料和历史出图，Git 写操作需另获授权。
