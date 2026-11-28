# 腰形孔整体中心标注专项验收

2026-11-26。交付状态为 `REVIEW_REQUIRED`，等待人工审图。

- L1 定向测试 19 项通过，包括默认平板规则、可选的混合中心路径和既有工程图工具契约。没有重跑历史复杂钣金样件。
- L2/L3 在独立 stdio MCP 中调用已有 `solidworks_generate_drawing`。走发现、Schema 描述与调用链。正式客户端和运行进程未参与。
- L4 在 SolidWorks 2025 上识别 2 横槽和 2 竖槽。原样件工程图重开后 16 条原生尺寸均可回读，其中 6 条使用实际中心符号的方向臂。圆孔混合距离使用同一零件的派生副本补验，保留了原始样件。派生图重开确认混合尺寸各有一个真实圆边和一个原生方向臂，数值正确。本次混合真机验证覆盖横向和竖向。
- 最终样件 PDF 单页 A3 GB，16 条尺寸文字全部关联，机器检查未检出尺寸文字碰撞、越框或尺寸文字侵入开口。已查看实际渲染。打印及制图质量等待人工审核。
- 正式入口源代码为 `scripts/sw_drawing_package.py`、`scripts/sw_drawing_flat_existing.py`、`scripts/sw_drawing_flat_layout.py` 及现有 DrawingSpec。采用显式 `slotCenterDimensions: true`。回滚时可停用该选项，或逐项撤销本轮增量并保留上轮未提交改动。原件和出图源副本 SHA-256 一致。未暂存、提交或推送。

## 接手指令

从 `D:\Projects\SolidWorks-MCP` 接手。先完整阅读 `AGENTS.md`、`docs/AI_WORKFLOW.md`，再读取状态、变更记录和工程图 Skill。核对分支 `feature/stage5-93-tools`、HEAD `4a9d693ee7e4534020669afd373bdb29d5a3099d`、上游基线 `500c26a64f36498f305079582e447c87417a7dca` 及工作区。上轮完成腰形孔整体中心原生关联、保存重开和定向 L1–L4 检查。按人工审图结果处理图面。跨版本、已展开钣金启用新选项仍需定向真机验证。源模型、正式客户端配置和历史成果按项目规则保护，源文件与交付材料保留在本机独立验证目录。
