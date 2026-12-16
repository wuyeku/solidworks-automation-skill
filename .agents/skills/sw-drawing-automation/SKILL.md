---
name: sw-drawing-automation
description: 规划和验收 SolidWorks 工程图、模板、标题栏、BOM、尺寸、属性关联和 PDF/DXF/DWG 输出。用于工程图自动生成、DrawingSpec、原生 BOM、气泡、制图审查和交付文件验证。
---

# SolidWorks 工程图自动化

## 入口

工程图执行细节以现有 `subskills/solidworks-engineering-drawing/SKILL.md` 为准。本 Skill 负责项目级路由和验收，不复制底层实现。

同时提供三维零件、参考图和出库图时，按[复杂钣金对照流程](../../../subskills/solidworks-engineering-drawing/SKILL.md#复杂钣金图的对照与尺寸分配)分配成形、展开和局部尺寸，并保留模型差异与定位证据。

已保存为展开状态且要求单页加工图时，选择 `sheetMetal.mode=existing_flat`，按[单页展开加工图流程](../../../subskills/solidworks-engineering-drawing/SKILL.md#已展开零件的单页加工图)核对原生孔距、边距和尺寸链。

用户要求标准化已有图纸、模板或导出 CAD 时，用 `sw_search_tools` 搜索「工程图 图层 标准化」，按 `sw_describe_tool` 返回的 Schema 调用 `solidworks_drawing_layers`。生成工程图默认七层，明确要求保留模板图层时用 `layerStandard=template`。见 [图层标准化工作流](../../../subskills/solidworks-engineering-drawing/SKILL.md#图层标准化)。

## 工作流

1. 确认源零件或装配体只读。
2. 读取图纸标准、图幅、投影法、模板和业务属性。
3. 建立 DrawingSpec。
4. 调用 `solidworks_generate_drawing` 或专项工程图工具。
5. 保存 `.SLDDRW` 后重新打开。
6. 按交付要求导出 PDF、DXF 和 DWG。
7. 运行 `solidworks_review_drawing`。
8. 检查视图、尺寸、BOM、气泡、标题栏、文字重叠和导出文件内容。

## 人工制图门禁

- `PASS` 只能在人工审阅最终 PDF 或打印图后给出。自动尺寸检查、文本包围盒检查、保存重开和文件哈希只证明机器证据。
- 零件图至少检查视图表达、总体与结构尺寸充分性、尺寸链、特征定位、中心线和中心标记、文字可读性及加工可执行性。
- 钣金展开图必须单独检查平板视图、折弯信息、局部放大用途、孔槽定位和尺寸阅读路径。坐标表覆盖完整不能替代视图表达与人工标注质量审核。
- 成形图与展开图的尺寸所有权必须清楚，禁止用重复尺寸填充图面，禁止以缩小字体或删除必要信息满足图幅。
- 审查未通过时保留原 PDF、SLDDRW 和失败证据，返回 `REVIEW_REQUIRED` 或 `FAIL`，不得改写为最终完成。
- FC702033-A 当前状态为 **暂停开发 / REVIEW_REQUIRED，人工制图质量未通过**。恢复时应先重新做人工视图与尺寸规划。

## 模板选择

- GB 工程图优先使用 SolidWorks 当前配置的默认 GB `.drwdot` 和原生标题栏。默认图幅容纳不足时，使用匹配的标准 GB 图幅与原生图纸格式。
- 保留原生标题栏的线框、字段与属性链接。按实际模板字段填写已确认的值，禁止简化或重绘标题栏。
- 通过真实模板尺寸、方向和投影验证选择结果，不能只根据文件名判断。
- 请求图幅与模板不一致时在创建文档前阻断，不静默切换到其他模板。

## 属性链

- 图号使用 `PartNumber`。
- 名称使用 `Description`。
- 材料使用 `Material`。
- 板厚使用 `Thickness`。
- 表面处理使用 `SurfaceTreatment`。
- 标题栏使用 `$PRPSHEET` 链接，不写死业务值。
- 写入标题栏前读取目标区域已有属性链接，兼容 `$PRPSHEET:"PartNumber"` 和 `$PRPSHEET:{PartNumber}`。
- 已有字段按语义跳过，只有显式手动覆盖才允许额外插入。
- 标题栏字段发生截断时返回人工复核状态，不能把截断后的文字当作交付成功。

## 图纸格式切换

- 必须切换图纸格式时，使用 `RemoveModifiedNotes=True` 清理旧模板注释。
- 切换前后快照普通用户注释和程序自有注释。
- 保存并重开后确认旧模板标题栏已清除、用户注释未丢失、实际模板和投影未变化。

## 验收边界

- 原生 BOM 必须是 SolidWorks BOM 表。
- 气泡必须与 BOM 项目号对应。
- 普通文字表不能冒充原生 BOM。
- 模板文字碰撞检查结果必须保留，不能只看顶层 `pass`。
- PDF 必须实际打开或解析，并核对标题栏和表格文字。
- DXF 优先与同一 `.SLDDRW` 的 SolidWorks 手动另存为结果做语义对照。实体、文字坐标、样式、图层、图框和标题栏必须一致，只有已记录的 GUID、时间戳等易变字段可以规范化后比较。
- DWG 必须在 AutoCAD 中只读重开，核对实体、文字、字体、图层、图框和标题栏，并比较读取前后哈希。
